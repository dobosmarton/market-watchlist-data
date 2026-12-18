"""MCP server: Claude reads the watchlist marts, changes the watchlist, and refreshes on request.

The read tools are plain functions over a ``Store``. ``build_server`` wraps each one so that
every call opens its own read-only connection and closes it again, which leaves the database
file free for ``wl refresh`` in another process. Watchlist changes go through ``wl.live``.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import UTC, date, datetime  # date: a tool argument, needed at runtime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import duckdb
import httpx
from mcp.server import MCPServer
from mcp.server.apps import Apps
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from wl import live, trades_file
from wl.config import Company, Watchlist, load_watchlist
from wl.export import clean, valuation_rows
from wl.http import make_client
from wl.pipeline import Job, run_refresh
from wl.reconcile import BrokerHolding, BrokerRecords, BrokerTrade, Instrument, compare
from wl.sources import gleif, sec
from wl.sources.trades import NewTrade  # noqa: TC001  (the add_trade tool's argument)
from wl.store import Store
from wl.trades_file import TradesEditError
from wl.watchlist_file import WatchlistEditError

if TYPE_CHECKING:
    from collections.abc import Callable

    from wl.settings import Settings
    from wl.store import Row

_MILLION = 1e6
MAX_QUERY_ROWS = 500
MONEY_UNIT = "millions of ccy (shares in millions; EPS per share; margin in %)"

# the financials tool's figures of every fiscal year and of the latest (trailing) row
_FIGURES = (
    "revenue", "op_income", "net_income", "cfo", "capex", "fcf", "dna", "ebitda", "cash", "debt",
    "shares_diluted",
)  # fmt: skip
# figures of the fiscal years only: the latest (trailing) row has none of them
_YEAR_FIGURES = ("gross_profit", "interest_expense", "share_based_pay", "equity", "total_assets")
# money and share counts the financials tool returns in millions; ratios and EPS stay as they are
_IN_MILLIONS = (*_FIGURES, *_YEAR_FIGURES)
_YEAR_COLUMNS = ", ".join((*_FIGURES, *_YEAR_FIGURES, "op_margin_pct"))
_LATEST_COLUMNS = ", ".join((*_FIGURES, "op_margin_pct"))

TABLES = {
    "companies": "one row per watchlist company (grp is the group)",
    "raw_prices": "daily bars per company in the quote currency",
    "price_stats": "one row per company: latest close and 52-week range, quote currency",
    "fx_latest": "latest ECB rate per currency as units per 1 EUR",
    "fin_annual_long": "one row per company, fiscal year end and concept: the value chosen",
    "fin_annual": "one row per company and fiscal year, reporting currency, full units; "
    "ebitda adds back write_downs (impairments inside operating profit) and leaves out "
    "one_off_gains (typed in financials/<slug>.yaml); gross_profit is the filed line, else "
    "revenue less the cost of revenue; equity includes non-controlling interests; net_debt "
    "takes off cash and short-term investments",
    "fin_ttm": "one row per company: trailing twelve months where interim figures allow "
    "(basis 'ttm'), otherwise the latest fiscal year (basis 'annual'); ttm_figures lists the "
    "figures that are trailing, the rest are the fiscal year's; ttm_source filed (10-Qs) or "
    "yahoo (its quarters, see interim_ttm); reporting currency, full units",
    "interim_ttm": "one row per company and Yahoo line (tag): the sum of its four newest "
    "quarters, trusted only when Yahoo's fiscal year agrees with the filed one (gap_pct); "
    "problem says why a line is not used",
    "raw_statement_figures": "Yahoo's quarterly (months 3) and fiscal-year (months 12) "
    "revenue, operating income, net income and D&A, per line (tag); reporting currency",
    "estimates": "one row per company, measure (eps, revenue) and period (0q this quarter, "
    "+1q next, 0y this fiscal year, +1y next): analysts' consensus from Yahoo's newest "
    "snapshot (as_of): avg, low, high, analysts, year_ago and growth_pct against it, ccy; "
    "revision_pct against the newest snapshot a month or more older (revision_since), null "
    "across a period roll; raw_estimates keeps every day's snapshot. Not in the score",
    "surprises": "one row per company and reported quarter (period_end): eps_actual against "
    "the consensus eps_estimate, surprise_pct (+ above, - below, in %), results_date (the "
    "results day from calendar, null when unknown); from Yahoo. Not in the score",
    "short_interest": "one row per US-listed company: the newest settlement's shares_short, "
    "pct_float (% of the float), days_to_cover, and change_pct against the settlement before "
    "(prior_settlement); from Yahoo, twice a month; raw_short_interest keeps every "
    "settlement. Not in the score",
    "balance_sheet": "one row per company, date and basis (annual report or interim): cash, "
    "short-term investments and debt in the reporting currency, worked out once for fin_annual "
    "and fin_ttm; net debt takes off cash and short-term investments",
    "fin_gaps": "companies whose latest fiscal year misses concepts, or whose market cap is "
    "over 25% from the data source's (missing is a list)",
    "profile": "one row per company: what kind of company it is. screen: established with a "
    "profit (operating, else net) or positive free cash flow in most of its last three fiscal "
    "years, else emerging with revenue of EUR 50m in the latest, else pre_revenue; strategy "
    "is the watchlist's override (set_in_watchlist) or the screen, and the score's ruleset; "
    "bet: 'small bet' for an emerging or pre-revenue company, else 'position'; "
    "settled: a profit in each of its last three fiscal years; bank: its industry is valued "
    "on P/E, so its debt and cash flows are left alone; with the figures behind it and "
    "funding's burns_cash",
    "funding": "one row per company: burns_cash (an operating loss and cash going out of "
    "operations over the same period, filed figures only), cash_burn (capex less operating "
    "cash flow) over the trailing twelve months where filed interim figures give every flow, "
    "else the fiscal year (basis, period_end), cash and short-term investments of the newest "
    "balance sheet (balance_sheet_end) and runway_years, how many years of burn they cover",
    "dilution": "one row per company: how fast its share count grows, from the weighted "
    "average basic shares of each fiscal year on today's share basis: growth_1y_pct (the "
    "latest fiscal year against the one before), growth_3y_pct (a year, over three years), "
    "growth_pct the faster of the two; a year that began before the listing is no base",
    "quality": "one row per company with a fiscal year: roc_pct (operating profit over equity "
    "plus net debt) and roe_pct, each the median of up to five fiscal years (roc_years, "
    "roe_years); over the last three (cash_years): cash_conversion (operating cash flow over "
    "net income, null unless each year made a profit), cash_lags_profit (operating cash flow "
    "below net income in each of them) and fcf_after_sbc_margin_pct (free cash flow less "
    "share-based pay over revenue, null unless each year filed it)",
    "strength": "one row per company: net_debt, ebitda and net_debt_ebitda (valuation's, "
    "reporting currency), interest_cover (the latest fiscal year's operating profit over "
    "interest) and share_growth_3y_pct (dilution's growth_3y_pct)",
    "progress": "one row per company with two consecutive fiscal years: the latest "
    "(fiscal_year) against the one before (prior_year): revenue_growth_pct, gross_margin_pct "
    "and gross_margin_change_pts, incremental_margin (the change in operating profit per unit "
    "of revenue added, null unless revenue grew), fcf, prior_fcf and burn_change_pct (the "
    "change in cash burn, where the year before burned cash; below -100 it turned positive)",
    "valuation": "one row per company: ratios on fin_ttm; money in the reporting currency "
    "except price and market_cap_quote (quote currency) and market_cap_eur (EUR); full units; "
    "market cap counts market_cap_shares (weighted basic shares, or a newer cover page's "
    "count when larger), never the diluted count",
    "price_signals": "one row per company as of its latest close (quote currency): returns, "
    "50/200-day averages and their last crosses, 52-week range and drawdown, volatility, "
    "volume against usual, watchlist rank; *_bars_ago counts trading days",
    "fundamental_signals": "one row per company: latest fiscal year's revenue and net income "
    "growth, operating margin change (points), FCF margin, 3-year revenue CAGR; ttm_* compare "
    "the trailing twelve months to ttm_end with that fiscal year (null where not trailing); "
    "yoy_* compare the latest twelve months with the twelve months a year before (year_on_year,"
    " yoy_basis ttm, else annual: the two latest fiscal years), quarter_revenue_growth_pct the "
    "latest quarter with the same quarter a year before; yoy_burn is capex less operating "
    "cash flow",
    "year_on_year": "one row per company and flow (revenue, op_income, cfo, capex): value over "
    "the twelve months to period_end against prior_value over the twelve months to prior_end "
    "(basis ttm, from the company's own interim reports), else the latest fiscal year against "
    "the one before (basis annual); quarter_value against prior_quarter_value: the newest "
    "quarter past the fiscal year and the same quarter a year before; reporting currency",
    "interim_facts": "one row per company, concept and period from its own interim reports "
    "(10-Qs, or interim periods typed in financials/<slug>.yaml): flows year to date or for "
    "a quarter, balance sheet items at the period end; reporting currency",
    "signals": "one row per notable event or standing condition: category, kind, title, value, "
    "and held (we hold shares of the company); the `signals` tool reads it",
    "raw_filings": "filings and announcements of the last year per company; source sec (form, "
    "8-K items; no Form 4s), newsweb (Oslo) or nasdaq (Nasdaq Nordic), where form is the "
    "exchange's category; title, url",
    "insider_trades": "one row per insider transaction: SEC Form 4 lines and BaFin "
    "directors' dealings (source); person, role, trade_type (buy, sale, award, exercise ...), "
    "shares, price, value and value_eur, planned (10b5-1 plan, US only), derivative (options "
    "and units, not shares); an amended Form 4 replaces the original's lines",
    "calendar": "one row per dated event per company: kind results, ex_dividend, dividend, "
    "guidance or event; source research (our notes, confirmed when the company announced it) "
    "or yahoo (Yahoo Finance's estimates, dropped when our notes give the same kind within 45 "
    "days); past results rows are the days each company reported",
    "research": "one row per company with a research file: thesis, view (strengthened, "
    "weakened, mixed or open) and view_since, view_grounds (what the review that set the view "
    "rests on, in words), last review, open checks",
    "raw_reviews": "one row per research round and company: change (first review, "
    "strengthened, weakened, mixed, unchanged), the period reviewed, note, source_url; "
    "grounds_event, a named event a review that moved the view rests on",
    "raw_review_grounds": "the checks each review that moved the view cites as its grounds "
    "(check_id), keyed by the review's slug and date",
    "raw_checks": "what each thesis waits for: question, added (the day it was written), due, "
    "status (open, passed, partly, failed, dropped), result and the date judged",
    "valuation_history": "one row per company, month-end and metric (ev_ebitda, "
    "ev_ebitda_cycle on the average EBITDA of up to five years, pe, ev_sales): the multiple on "
    "the annual report that was out by then, back up to ten years; latest marks today's value",
    "own_valuation": "one row per company and metric: today's multiple (current), its "
    "percentile in the company's own monthly history (10 = cheaper than in nine months of "
    "ten), the history's low, median and high (10th, 50th, 90th percentile) and months covered",
    "raw_industries": "one row per narrow industry (industries/<key>.yaml): region, "
    "metric, cyclical, the long-term trend and the hype reading with summaries; "
    "raw_industry_members places watchlist companies, raw_peers lists the peers",
    "listing_multiples": "one row per listed share (watchlist companies and peers), basis and "
    "metric (ev_ebitda, pe, ev_sales, price_cash = market cap over cash less debt): every "
    "multiple worked out the same way at today's market "
    "cap and ECB rates, over a source's raw trailing twelve-month amounts (basis ttm; source "
    "says which) or a peer's typed annual report (basis reported, per industry)",
    "peer_multiples": "one row per industry peer: its multiple from its annual report "
    "(reported), on trailing twelve-month figures (ttm) and the one used (value) on the "
    "industry's basis (peer_data: reported once three peers have report figures, else ttm); "
    "market_cap_eur, change_52w_pct",
    "peer_valuation": "one row per watchlist company with an industry: its multiple against "
    "the peer median (basis peers) or the aggregated industry average (basis broad), "
    "relative_pct, peers_used; trusted false when its trailing multiple is more than 25% off "
    "its own report (ttm_gap_pct) and its peers are not yet on reported figures; on "
    "price_cash the company is valued on its own filed balance sheet, with no broad average",
    "raw_industry_benchmarks": "aggregated industry averages by region (Damodaran, NYU Stern, "
    "yearly): ev_ebitda, pe, ev_sales, firms",
    "score_weights": "the decision score's rulesets (established, emerging, pre_revenue: the "
    "company's strategy in profile): one row per ruleset and part with its weight; each "
    "ruleset's weights add up to 1",
    "rulesets": "one row per ruleset (as score_log holds them, older names too): bet, how its "
    "companies are held (position or small bet), and progress_from_checks, whether its "
    "progress part is the record of the research checks rather than graded from figures",
    "measured_parts": "the parts graded from a company's own filed figures (quality, strength, "
    "progress, dilution), one row per company, part and set of figures: score from -2 to +2 "
    "and reason; current marks the figures today's score reads, the other rows grade each "
    "fiscal year ending period_end (today's strength, on trailing debt, has no period_end)",
    "score_parts": "one row per company and part of the decision score (thesis, quality, "
    "history, peers, strength, progress, funding, dilution, long_term, hype; only the parts "
    "of the company's ruleset): score from -2 to +2, weight, reason, ruleset",
    "scores": "one row per company: the decision score (0-100), verdict (buy, hold, sell or "
    "null), gate, coverage_pct, parts, ruleset, action in words (a small bet's: start small, "
    "add on proof, stop), the main reasons, the company's buy_from (75 for an established "
    "company not settled, else 65) and sell_to",
    "score_fragility": "one row per logged day (as_of), company and part, from score_log and "
    "score_part_log: points (what the part adds to the score), score_without (the score had the "
    "part scored zero) and crosses (score and score_without lie on different sides of the "
    "company's buy_from or sell_to)",
    "peers_compared": "one row per industry and peer the peer median is taken over (a multiple "
    "on the industry's basis: not excluded, not at a loss)",
    "peer_sensitivity": "one row per company compared on its peers: peers, the median over them, "
    "and median_low and median_high, the lowest and highest median with any one peer left out "
    "(low_without and high_without name that peer), with the company's relative_pct against "
    "each",
    "verdict_changes": "one row per company and logged day (score_log) whose verdict differs "
    "from the day logged before (before_as_of, before_verdict, before_score), both with a "
    "verdict; moved_part and moved_points: the part that moved the score most, in score points",
    "raw_challenges": "bear-case reviews of a verdict that crossed a line, from the research "
    "files (challenges): date, the verdict challenged, outcome (stands, fragile, artefact) and "
    "note; a challenge never changes a score",
    "score_log": "the scores' history: one row per day a refresh logged them and company "
    "(score, verdict, gate, held, thresholds, ruleset: null before rulesets, when every "
    "company was established); never rewritten, kept when a company leaves; score_part_log "
    "has each part's score, weight and metric",
    "return_horizons": "the horizons, in months, over which the track record measures returns",
    "forward_returns": "one row per company, month-end and horizon (return_horizons): what "
    "followed, dividends included: return_pct (own currency), return_eur_pct, the peers' "
    "median return, the benchmark index (EUR) and the excess over each (percentage points)",
    "score_outcomes": "one row per logged company-month and horizon: the score, verdict, "
    "ruleset, bet (rulesets') and part scores then, due (when the outcome is known) and, once "
    "known, the returns and excess over peers and index",
    "track_record": "per horizon, bet (position or small bet), verdict and benchmark (peers or "
    "index): observations, months, average and median excess return, hit_pct (positions "
    "only), avg_return_pct (with equal stakes, the gain of all of them together) and "
    "worst_return_pct (the largest single loss), meaningful (12+ months)",
    "part_record": "per source (logged, or backtest: the own-history part and the parts graded "
    "from filed figures tried on the past, and part composite, the two together on today's "
    "weights), horizon, part, scale_version (points on different scales are measured apart) "
    "and benchmark: mean_ic (rank correlation of the part's score with the excess return), "
    "average excess where the part said +1 or more, between, -1 or less; meaningful",
    "history_backtest": "the own-history part tried on the past: per company and month-end, "
    "the percentile against earlier months only, the part score it gives, what followed",
    "measured_backtest": "the parts graded from filed figures (measured_parts) tried on the "
    "past: per company, part and month-end, the part score on the latest annual report out by "
    "then (period_end), what followed",
    "backtests": "every part tried on the past, per company, part, month-end and horizon: "
    "history (history_backtest), quality, strength, progress and dilution (measured_backtest) "
    "and composite, their weighted average on the weights of the company's ruleset today; "
    "part_score and the excess over peers and index that followed",
    "composite_backtest": "the backtested parts together: per company, month-end and horizon, "
    "the weighted average of the part scores tried that month (history_backtest, "
    "measured_backtest) on the weights of the company's ruleset today, the missing parts' "
    "weights shared among the rest (at least 2 parts), and the excess over peers and index "
    "that followed",
    "ruleset_of": "one row per company: the ruleset it is scored on (its strategy in profile, "
    "established without one) and progress_from_checks",
    "view_record": "per horizon, change (strengthened, weakened or mixed) and benchmark (peers "
    "or index): what followed the research reviews that moved our view, each from its "
    "month-end (one a company and month, the later): reviews, months, avg_excess_pct, hit_pct "
    "(strengthened that beat, weakened that lagged; none for mixed), meaningful (12+ months)",
    "positions": "one row per company we hold shares of (from our trades): shares, avg_cost, "
    "cost, price, value, gain and gain_pct in the trading currency (ccy); cost_eur, value_eur, "
    "gain_eur and gain_eur_pct in EUR (cost at each buy day's rate); weight_pct of all open "
    "positions; bet (profile's) and capital_pct, cost_eur as a share of the capital stated in "
    "trades.yaml (null without one); realised gains of sells so far",
    "size_limits": "one row: the size rule for small bets, as shares of the capital in "
    "trades.yaml (capital_eur) at cost: small_bet_limit_pct for one, small_bets_limit_pct for "
    "all together; and small_bets, small_bets_cost_eur and small_bets_pct, where they stand",
    "trades": "one row per trade of ours, oldest first by seq: side, shares, price, fee, the "
    "eur_rate of its day, and after it shares_after, cost_basis and cost_basis_eur (average "
    "cost, fees in); a sell has realised and realised_eur",
    "trials": "one row per version of a clinical trial a refresh stored (ClinicalTrials.gov, "
    "for companies with trials_sponsor in watchlist.yaml): phase, status, primary_completion "
    "(primary_completion_actual false: the sponsor's estimate), completion, results_posted, "
    "last_update (the day the registry posted the version) and the version before it "
    "(prior_*); latest marks where each trial stands now",
    "series_moves": "one row per industry and sector series its file names (a commodity "
    "future, or a fund standing in for a price: proxy in its name): the last daily close "
    "(Yahoo) and change_1m_pct, change_3m_pct and change_12m_pct over 21, 63 and 252 closes",
}
SignalCategory = Literal[
    "price",
    "fundamental",
    "insider",
    "filing",
    "calendar",
    "research",
    "position",
    "score",
    "estimates",
    "trial",
    "industry",
]

# MCP Apps views: one self-contained page, built from ui/ by `just ui`, drawn in hosts that
# render apps (Claude Desktop); other clients get the same results as text
UI_PAGE = Path(__file__).parent / "ui" / "index.html"
VIEWS = ("prices", "financials", "valuation", "chart")
_HTML_TAG = '<html lang="en">'
_NOT_BUILT = """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="color-scheme" content="light dark">
<p style="font: 14px system-ui, sans-serif">The chart views are not built: run
<code>just ui</code> in the watchlist-data folder, then restart the app.</p></html>
"""
_SPEC_ROOTS = ("mark", "layer", "concat", "hconcat", "vconcat", "facet", "repeat")

_INSTRUCTIONS = """\
A personal stock watchlist: prices, ECB FX rates, figures from annual reports (SEC, ESEF or
hand-entered), filings, exchange announcements, insider trades and results dates for a list of
companies, identified by slug.
Start with `companies` or `valuation`; for what changed or deserves attention, `signals`.
For the owner's own view of a company and what it waits for, `research` and `thesis`.
For which companies to consider buying, holding or selling, `scores`, and `score` for one
company's reasons; `industries` for the industry readings behind them; `track_record` for
how accurate the scores have been.
For what the owner holds and how it is doing, `positions`; `add_trade` records a buy or sell
the owner reports (`add_trades` several), `remove_trade` takes one back. Record trades only
when the owner says so. To check the trades or the list against a broker's records,
`reconcile`.
`financials` gives one company's history in millions of its reporting currency. For anything
else, call `describe` and then `query` with DuckDB SQL.
To add a company, find its identifiers with `lookup_company`, then call `add_company`;
`update_company` and `remove_company` change the list. Change the list only when asked.
Data is as fresh as the last refresh: check price_date and fin_period_end before calling it
current. Call `refresh` only when the user asks for fresh data.
Charts: `prices` draws a company's price chart, `financials` its revenue, margin and earnings,
`valuation` a ratio comparison across companies (in hosts that show apps, such as Claude
Desktop). Use them whenever they fit; `chart` is only for charts none of them draws."""

_READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
_REFRESH = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)
_LOOKUP = ToolAnnotations(read_only_hint=True, open_world_hint=True)
_EDIT = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
)
_REMOVE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False
)


# ---------------------------------------------------------------------- tool functions
def describe_tables(store: Store) -> dict[str, Row]:
    """Each table's grain and units, and its columns with their types."""
    rows = store.query(
        "SELECT table_name, column_name, data_type FROM information_schema.columns "
        "WHERE table_schema IN ('main', 'marts') AND list_contains(?, table_name) "
        "ORDER BY table_name, ordinal_position",
        [list(TABLES)],
    )
    described: dict[str, Row] = {}
    for name, note in TABLES.items():
        columns = {r["column_name"]: r["data_type"] for r in rows if r["table_name"] == name}
        described[name] = {"note": note, "columns": columns}
    return described


def list_companies(settings: Settings, group: str | None) -> list[Row]:
    """List the watchlist entries as they stand in ``watchlist.yaml``."""
    companies = _watchlist(settings).companies
    return [c.model_dump(exclude_none=True) for c in companies if group in (None, c.group)]


def _watchlist(settings: Settings) -> Watchlist:
    if not settings.watchlist_path.exists():
        msg = f"{settings.watchlist_path} not found; start from watchlist.example.yaml"
        raise ToolError(msg)
    return load_watchlist(settings.watchlist_path)


def lookup(settings: Settings, query: str) -> Row:
    """Candidates from the SEC ticker list and GLEIF for filling in a watchlist entry."""
    try:
        with make_client(settings) as client:
            sec_matches = sec.search_tickers(client, query)
            lei_matches = gleif.search_entities(client, query)
    except httpx.HTTPError as exc:
        msg = f"lookup failed: {exc}"
        raise ToolError(msg) from exc
    return {
        "sec": [match.model_dump() for match in sec_matches],
        "gleif": [match.model_dump() for match in lei_matches],
    }


def valuation_of(store: Store, slugs: list[str] | None) -> list[Row]:
    for slug in slugs or ():
        _check_slug(store, slug)
    return [row for row in valuation_rows(store) if slugs is None or row["slug"] in slugs]


def profile_of(store: Store, slug: str) -> Row:
    _check_slug(store, slug)
    (row,) = store.query("SELECT * FROM profile WHERE slug = ?", [slug])
    return _cleaned(row)


def financials_of(store: Store, slug: str, years: int) -> Row:
    _check_slug(store, slug)
    annual = store.query(
        f"SELECT fiscal_year, period_end, {_YEAR_COLUMNS}, eps_diluted, source_url "  # noqa: S608
        "FROM fin_annual WHERE slug = ? ORDER BY period_end DESC LIMIT ?",
        [slug, years],
    )
    latest = store.query(
        f"SELECT basis, period_end, ttm_source, ttm_figures, {_LATEST_COLUMNS} "  # noqa: S608
        "FROM fin_ttm WHERE slug = ?",
        [slug],
    )
    return {
        "slug": slug,
        "ccy": _reporting_ccy(store, slug),
        "unit": MONEY_UNIT,
        "years": [_in_millions(row) for row in reversed(annual)],
        "latest": _in_millions(latest[0]) if latest else None,
    }


def price_history(store: Store, slug: str, days: int) -> Row:
    _check_slug(store, slug)
    bars = store.query(
        "SELECT date, close, volume FROM raw_prices WHERE slug = ? "
        "AND date > (SELECT max(date) FROM raw_prices WHERE slug = ?) - ?::INTEGER "
        "ORDER BY date",
        [slug, slug, days],
    )
    (company,) = store.query("SELECT name, quote_ccy FROM companies WHERE slug = ?", [slug])
    return {
        "slug": slug,
        "name": company["name"],
        "ccy": company["quote_ccy"],
        "bars": [_cleaned(bar) for bar in bars],
    }


@dataclass(frozen=True, slots=True)
class SignalFilter:
    """Which signals to list: some companies, one category, and how far back and ahead."""

    slugs: list[str] | None = None
    category: SignalCategory | None = None
    days: int = 30  # events from this many days back
    ahead: int = 30  # to this many days on (calendar dates)
    held: bool | None = None  # only companies we hold shares of (True) or do not (False)


def signals_of(store: Store, wanted: SignalFilter, today: date) -> list[Row]:
    """List holdings first; within each group the events in the window, then what stands."""
    slugs, category, held = wanted.slugs, wanted.category, wanted.held
    for slug in slugs or ():
        _check_slug(store, slug)
    rows = store.query(
        "SELECT slug, name, date, category, kind, title, value, standing, url, source, held "
        "FROM signals WHERE (standing OR date > ?::DATE - ?::INTEGER) "
        "AND date <= ?::DATE + ?::INTEGER "
        "AND (?::VARCHAR IS NULL OR category = ?) "
        "AND (?::VARCHAR[] IS NULL OR list_contains(?, slug)) "
        "AND (?::BOOLEAN IS NULL OR held = ?) "
        "ORDER BY held DESC, standing, date DESC, slug, kind",
        [today, max(wanted.days, 1), today, max(wanted.ahead, 0), category, category, slugs, slugs,
         held, held],
    )  # fmt: skip
    return [_cleaned(row) for row in rows]


def positions_of(store: Store, today: date) -> Row:
    """List each open position with its gain, our view of it and what comes next."""
    rows = store.query(
        """
        SELECT p.*, r.view, r.view_since, r.open_checks,
               s.score, s.verdict, s.action,
               (SELECT min(date) FROM calendar AS c
                WHERE c.slug = p.slug AND c.kind = 'results' AND c.date >= ?) AS next_results
        FROM positions AS p
        LEFT JOIN research AS r USING (slug)
        LEFT JOIN scores AS s USING (slug)
        ORDER BY p.value_eur DESC NULLS LAST, p.slug
        """,
        [today],
    )
    (total,) = store.query(
        "SELECT count(*) AS positions, sum(cost_eur) AS cost_eur, sum(value_eur) AS value_eur, "
        "sum(gain_eur) AS gain_eur, sum(gain_eur) / nullif(sum(cost_eur), 0) * 100 "
        "AS gain_eur_pct, "
        # nothing sold is a realised gain of zero; a sell without a EUR rate leaves it unknown
        "(SELECT CASE WHEN count(*) FILTER (WHERE side = 'sell') = 0 THEN 0.0 "
        "ELSE sum(realised_eur) END FROM trades) AS realised_eur FROM positions"
    )
    (size,) = store.query("SELECT * FROM size_limits")
    return {
        "positions": [_cleaned(row) for row in rows],
        "total_eur": _cleaned(total),
        "size": _cleaned(size),
    }


def scores_of(store: Store) -> list[Row]:
    """Rank every company by its decision score, with its verdict and main reasons.

    Companies with a verdict come first: a score without one may rest on a single part.
    """
    rows = store.query(
        "SELECT slug, name, round(score, 1) AS score, verdict, action, gate, coverage_pct, "
        "parts, ruleset, held, view, reasons, as_of FROM scores "
        "ORDER BY verdict IS NULL, score DESC NULLS LAST, slug"
    )
    return [_cleaned(row) for row in rows]


def score_of(store: Store, slug: str) -> Row:
    """One company's score in full: every part, its own history and its peers."""
    _check_slug(store, slug)
    found = store.query("SELECT * FROM scores WHERE slug = ?", [slug])
    if not found:
        msg = f"no score for {slug}: it needs research notes (refresh research)"
        raise ToolError(msg)

    parts = store.query(
        "SELECT part, round(score, 2) AS score, weight, reason FROM score_parts WHERE slug = ? "
        "ORDER BY weight DESC, part",
        [slug],
    )
    history = store.query("SELECT * FROM own_valuation WHERE slug = ? ORDER BY metric", [slug])
    fragility = store.query(
        "SELECT as_of, part, part_score, weight, points, score_without, crosses "
        "FROM score_fragility WHERE slug = ? "
        "AND as_of = (SELECT max(as_of) FROM score_log WHERE slug = ?) "
        "ORDER BY abs(points) DESC, part",
        [slug, slug],
    )

    return {
        **_cleaned(found[0]),
        "parts": [_cleaned(row) for row in parts],
        "own_history": [_cleaned(row) for row in history],
        "fragility": [_cleaned(row) for row in fragility],
        "industry": _company_row(store, "peer_valuation", slug),
        "peer_sensitivity": _company_row(store, "peer_sensitivity", slug),
        "peers": _peers_of(store, slug),
        "funding": _company_row(store, "funding", slug),
        "dilution": _company_row(store, "dilution", slug),
        "quality": _company_row(store, "quality", slug),
        "strength": _company_row(store, "strength", slug),
        "progress": _company_row(store, "progress", slug),
    }


def _peers_of(store: Store, slug: str) -> list[Row]:
    """List the peers of a company's industry: those in the comparison first, cheapest first."""
    rows = store.query(
        """
        SELECT p.name, p.symbol, p.excluded, p.metric, p.peer_data, p.value, p.reported,
               p.ttm, p.rep_period_end, p.rep_source_url, p.market_cap_eur,
               p.change_52w_pct
        FROM peer_multiples AS p
        JOIN raw_industry_members AS m ON m.industry = p.industry
        WHERE m.slug = ? ORDER BY p.excluded IS NOT NULL, p.value NULLS LAST, p.name
        """,
        [slug],
    )
    return [_cleaned(row) for row in rows]


_TRACK_RECORD_CAVEATS = (
    "Fewer than 12 months of outcomes (meaningful false) is mostly noise: do not change the "
    "weights on it. Monthly observations over 6 months or more overlap, so neighbouring months "
    "are not independent. An outcome is known only once its horizon has passed, so the "
    "longest horizons have no logged outcomes for years; until then only the backtest reads "
    "them. The backtest tries the own-history part and the parts graded from filed figures "
    "(quality, strength, progress, dilution), and the composite of them on today's weights, "
    "on companies chosen today (survivors, and our selection), with today's industry, "
    "multiple and ruleset: read it as a direction, not proof, and never fit the thresholds or "
    "the weights to it. For small bets the hit rate says little: most lose and a few pay for "
    "the rest, so read the average return and the largest loss. The view record starts with "
    "the first research round, covers few reviews, and a review's month-end can fall weeks "
    "after the news it reacted to."
)


def track_record_of(store: Store) -> Row:
    """How the scores did: as logged, tried on the past, and after reviews that moved the view."""
    (log,) = store.query(
        """
        SELECT min(as_of) AS since, max(as_of) AS latest, count(DISTINCT as_of) AS days,
               count(DISTINCT last_day(as_of)) AS months
        FROM score_log
        """
    )
    (pending,) = store.query(
        "SELECT min(due) AS next_outcome_due FROM score_outcomes WHERE return_pct IS NULL"
    )
    verdicts = store.query("SELECT * FROM track_record ORDER BY horizon, bet, verdict, benchmark")
    parts = store.query(
        """
        SELECT * EXCLUDE (source) FROM part_record
        WHERE source = 'logged' ORDER BY horizon, part, scale_version, benchmark
        """
    )
    backtest = store.query(
        """
        SELECT * EXCLUDE (source) FROM part_record
        WHERE source = 'backtest' ORDER BY horizon, part, benchmark
        """
    )
    views = store.query("SELECT * FROM view_record ORDER BY horizon, change, benchmark")

    return {
        "logged": {
            **_cleaned(log),
            **_cleaned(pending),
            "verdicts": [_cleaned(row) for row in verdicts],
            "parts": [_cleaned(row) for row in parts],
        },
        "backtest": [_cleaned(row) for row in backtest],
        "views": [_cleaned(row) for row in views],
        "caveats": _TRACK_RECORD_CAVEATS,
    }


def industries_of(store: Store) -> list[Row]:
    """List each industry with its members, the two readings and their evidence."""
    rows = store.query(
        """
        SELECT i.* EXCLUDE (fetched_at),
               (SELECT list(slug ORDER BY slug) FROM raw_industry_members AS m
                WHERE m.industry = i.key) AS companies,
               (SELECT count(*) FROM raw_peers AS p
                WHERE p.industry = i.key AND p.excluded IS NULL) AS peers,
               (SELECT list({'kind': e.kind, 'claim': e.claim, 'date': e.date,
                             'source_url': e.source_url} ORDER BY e.kind, e.seq)
                FROM raw_industry_evidence AS e WHERE e.industry = i.key) AS evidence
        FROM raw_industries AS i ORDER BY i.key
        """
    )
    return [_cleaned(row) for row in rows]


def position_row(store: Store, slug: str) -> Row | None:
    """Return our open position in one company, or None when we hold none."""
    return _company_row(store, "positions", slug)


def trades_of(store: Store, slug: str | None) -> list[Row]:
    """List our trades, oldest first, each with the position and cost basis it leaves."""
    if slug is not None:
        _check_slug(store, slug)
    rows = store.query(
        "SELECT id, slug, name, date, side, shares, price, ccy, fee, eur_rate, note, "
        "shares_after, cost_basis, cost_basis_eur, realised, realised_eur FROM trades "
        "WHERE ?::VARCHAR IS NULL OR slug = ? ORDER BY seq",
        [slug, slug],
    )
    return [_cleaned(row) for row in rows]


def research_of(store: Store, slugs: list[str] | None, today: date) -> list[Row]:
    """Our view of each company, its open checks, and its last and next results days."""
    for slug in slugs or ():
        _check_slug(store, slug)
    rows = store.query(
        """
        SELECT r.slug, r.name, r.view, r.view_since, r.last_review, r.last_change, r.last_note,
               r.open_checks, r.next_check_due,
               (SELECT max(date) FROM calendar AS c
                WHERE c.slug = r.slug AND c.kind = 'results' AND c.date < ?) AS last_results,
               (SELECT min(date) FROM calendar AS c
                WHERE c.slug = r.slug AND c.kind = 'results' AND c.date >= ?) AS next_results
        FROM research AS r
        WHERE ?::VARCHAR[] IS NULL OR list_contains(?, r.slug)
        ORDER BY r.view, r.slug
        """,
        [today, today, slugs, slugs],
    )
    return [_cleaned(row) for row in rows]


def thesis_of(store: Store, slug: str, today: date) -> Row:
    """One company's thesis, its checks (open first), reviews (newest first) and dates ahead."""
    _check_slug(store, slug)
    found = store.query("SELECT * FROM research WHERE slug = ?", [slug])
    if not found:
        msg = f"no research notes for {slug}: add research/<slug>.yaml and run refresh research"
        raise ToolError(msg)
    (summary,) = found
    checks = store.query(
        "SELECT id, question, added, due, status, result, judged FROM raw_checks "
        "WHERE slug = ? ORDER BY status <> 'open', due NULLS LAST, id",
        [slug],
    )
    reviews = store.query(
        """
        SELECT date, change, period, note, source_url,
               CASE WHEN checks IS NOT NULL OR grounds_event IS NOT NULL
                   THEN {'checks': coalesce(checks, []::VARCHAR[]), 'event': grounds_event}
               END AS grounds
        FROM (
            SELECT r.*,
                   (SELECT list(g.check_id ORDER BY g.check_id) FROM raw_review_grounds AS g
                    WHERE g.slug = r.slug AND g.date = r.date) AS checks
            FROM raw_reviews AS r
            WHERE r.slug = ?
        )
        ORDER BY date DESC
        """,
        [slug],
    )
    upcoming = store.query(
        "SELECT date, kind, title, confirmed, source, url FROM calendar "
        "WHERE slug = ? AND date >= ? ORDER BY date, kind",
        [slug, today],
    )
    verdict = store.query("SELECT score, verdict, action FROM scores WHERE slug = ?", [slug])
    return {
        **_cleaned(summary),
        "score": _cleaned(verdict[0]) if verdict else None,
        "position": position_row(store, slug),
        "checks": [_cleaned(row) for row in checks],
        "reviews": [_cleaned(row) for row in reviews],
        "upcoming": [_cleaned(row) for row in upcoming],
    }


def reconciliation(settings: Settings, records: BrokerRecords) -> Row:
    """Compare a broker's records with trades.yaml and watchlist.yaml as they stand."""
    watchlist = _watchlist(settings)
    try:
        ours = trades_file.read(settings.trades_path)
    except TradesEditError as exc:
        msg = f"{settings.trades_path} does not load: {exc}"
        raise ToolError(msg) from exc
    result = compare(watchlist, ours, records)
    return result.model_dump(mode="json", exclude_none=True)


def gap_list(store: Store) -> list[Row]:
    return [_cleaned(row) for row in store.gaps(datetime.now(UTC).date())]


def run_query(store: Store, sql: str) -> Row:
    try:
        rows, truncated = store.select(sql, MAX_QUERY_ROWS)
    except (ValueError, duckdb.Error) as exc:
        raise ToolError(str(exc)) from exc
    return {"rows": [_cleaned(row) for row in rows], "truncated": truncated}


def chart_of(store: Store, sql: str, spec: dict[str, object], title: str | None) -> Row:
    """Run the query and put its rows into the spec, so a chart only ever shows queried data."""
    if not any(key in spec for key in _SPEC_ROOTS):
        msg = f"spec needs a Vega-Lite mark or composition ({', '.join(_SPEC_ROOTS)})"
        raise ToolError(msg)
    result = run_query(store, sql)
    drawn = {key: value for key, value in spec.items() if key not in {"data", "datasets"}}
    return {**result, "title": title, "spec": {**drawn, "data": {"values": result["rows"]}}}


def ui_html(view: str, page: Path = UI_PAGE) -> str:
    """Return the built page, told which view to draw, or a note to build it when it is missing."""
    if not page.exists():
        return _NOT_BUILT
    html = page.read_text(encoding="utf-8")
    if html.count(_HTML_TAG) != 1:
        msg = f"{page} must hold exactly one {_HTML_TAG}"
        raise ValueError(msg)
    return html.replace(_HTML_TAG, f'<html lang="en" data-view="{view}">')


def view_uri(view: str) -> str:
    return f"ui://watchlist/{view}"


def refresh_data(settings: Settings, job: Job | None) -> list[str]:
    if not settings.watchlist_path.exists():
        msg = f"{settings.watchlist_path} not found"
        raise ToolError(msg)
    jobs = None if job is None else [job]
    reports = run_refresh(settings, load_watchlist(settings.watchlist_path), jobs)
    return [line for report in reports for line in report.lines()]


def _check_slug(store: Store, slug: str) -> None:
    known = [row["slug"] for row in store.query("SELECT slug FROM companies ORDER BY slug")]
    if slug not in known:
        msg = f"unknown slug {slug!r}; known: {', '.join(map(str, known))}"
        raise ToolError(msg)


def _reporting_ccy(store: Store, slug: str) -> object:
    (row,) = store.query("SELECT reporting_ccy FROM companies WHERE slug = ?", [slug])
    return row["reporting_ccy"]


def _in_millions(row: Row) -> Row:
    return {
        key: clean(value / _MILLION if key in _IN_MILLIONS and isinstance(value, float) else value)
        for key, value in row.items()
    }


# marts with at most one row per company
type _CompanyTable = Literal[
    "peer_valuation", "peer_sensitivity", "funding", "dilution", "quality", "strength",
    "progress", "positions",
]  # fmt: skip


def _company_row(store: Store, table: _CompanyTable, slug: str) -> Row | None:
    """Return a company's row of a table with one row per company, or None without one."""
    query = f"SELECT * FROM {table} WHERE slug = ?"  # noqa: S608  (one of our table names)
    found = store.query(query, [slug])
    return _cleaned(found[0]) if found else None


def _cleaned(row: Row) -> Row:
    return {key: clean(value) for key, value in row.items()}


# ---------------------------------------------------------------------- server
def build_server(settings: Settings) -> MCPServer:  # noqa: C901, PLR0915  (a small wrapper per tool)
    # MCP reads the return annotations: a spelled-out dict comes back as the structured result
    # itself, anything else (lists, aliases) wrapped as {"result": ...}
    # tools run on worker threads; DuckDB allows one configuration per file and process
    lock = threading.RLock()  # re-entrant: a change reads its result back under the lock
    apps = Apps()
    for view in VIEWS:
        # no CSP domains: the page inlines its scripts and cannot fetch or load anything
        apps.add_html_resource(view_uri(view), ui_html(view), name=f"{view} view")

    def read[T](tool: Callable[[Store], T]) -> T:
        with lock:
            try:
                with Store.open(settings, read_only=True) as store:
                    return tool(store)
            except duckdb.CatalogException as exc:
                msg = f"the marts are missing ({exc}); run `just build`"
                raise ToolError(msg) from exc
            except duckdb.IOException as exc:
                if not settings.db_path.exists():
                    msg = "no data yet: run `just refresh`"
                    raise ToolError(msg) from exc
                msg = "database busy (is a refresh running?); try again shortly"
                raise ToolError(msg) from exc

    @apps.tool(resource_uri=view_uri("valuation"), annotations=_READ)
    def valuation(slugs: list[str] | None = None) -> list[dict[str, object]]:
        """Price, 52-week range, market cap and valuation ratios.

        Also draws them: a sortable table and one ratio as bars across the companies. Use it to
        compare or chart valuations.

        Market cap is in billions: mcap_bn in the quote currency, mcap_eur_bn in EUR (compare
        sizes with this one). Ratios use trailing twelve months where basis is 'ttm', else the
        last annual report (fin_period_end); ttm_source says whether the trailing figures come
        from filed 10-Qs or from Yahoo's quarters. A P/E or EV/EBITDA below zero (a loss, negative
        EBITDA) is not meaningful. nd_ebitda below zero means net cash; it is empty when
        EBITDA is not positive. debt_reported false means no borrowings were tagged and debt
        counts as zero.
        """
        return read(lambda store: valuation_of(store, slugs))

    @apps.tool(resource_uri=view_uri("financials"), annotations=_READ)
    def financials(slug: str, years: int = 10) -> dict[str, object]:
        """One company's annual figures, oldest first, in millions of its reporting currency.

        Also draws them: revenue bars with the operating margin, and net income against FCF,
        with a TTM bar. Use it to chart a company's revenue, margins or earnings.

        Each year also gives gross_profit (the filed line, else revenue less the cost of
        revenue), interest_expense, share_based_pay (the cash flow add-back), and equity
        (non-controlling interests included) and total_assets at the year end.

        `latest` holds the trailing-twelve-month figures (or the latest year) used by
        `valuation`: `ttm_figures` lists the ones that are trailing (the others are the
        fiscal year's), and `ttm_source` says whether they come from filed 10-Qs or from
        Yahoo's quarters (used only where Yahoo's fiscal year agrees with the filed one).
        source_url links each year's filing.
        """
        return read(lambda store: financials_of(store, slug, years))

    @apps.tool(resource_uri=view_uri("prices"), annotations=_READ)
    def prices(slug: str, days: int = 365) -> dict[str, object]:
        """Daily closes and volumes for the last `days` calendar days, in the quote currency.

        Also draws them as a price chart with 1M/3M/1Y range buttons. Use it to chart or show
        a company's price; the default year covers the range buttons (history is ~400 days).
        """
        days = max(1, min(days, settings.price_history_days))
        return read(lambda store: price_history(store, slug, days))

    @apps.tool(resource_uri=view_uri("chart"), annotations=_READ)
    def chart(sql: str, spec: dict[str, object], title: str | None = None) -> dict[str, object]:
        """Draw a custom chart: run one SELECT (as in `query`) and plot it with a Vega-Lite spec.

        Not for one company's price over time (use `prices`, with `days` for the period), its
        revenue, margins or earnings (use `financials`), or one ratio across companies (use
        `valuation`): those draw their own charts. Use it for anything else, such as a scatter
        of two ratios or several companies' prices together.
        `spec` is a Vega-Lite v6 spec without data: the query's rows become its data, so use
        the query's column names as fields. Take column names from `describe`; some differ from
        the `valuation` tool's keys (fcf_yield_pct, net_debt_ebitda, grp, market_cap_eur).
        Money in the marts is in full units of each company's reporting currency (market_cap_eur
        is in EUR), so compare ratios across companies, not amounts. Ratios have outliers
        (negative or very high P/E): filter them in the SQL so the rest stays readable. Draw
        lines straight, without `interpolate`: smoothing shows values that never happened.
        """
        return read(lambda store: chart_of(store, sql, spec, title))

    server = MCPServer("watchlist", instructions=_INSTRUCTIONS, extensions=[apps])

    @server.tool(annotations=_READ)
    def describe() -> dict[str, dict[str, object]]:
        """List the tables and views `query` can read, with grain, units and column types."""
        return read(describe_tables)

    def change[T](apply: Callable[[], T]) -> T:
        with lock:
            try:
                return apply()
            except (live.ChangeRefusedError, WatchlistEditError, TradesEditError) as exc:
                raise ToolError(str(exc)) from exc

    def changed(slug: str, result: live.Change) -> dict[str, object]:
        (valuation,) = read(lambda store: valuation_of(store, [slug]))
        profile = read(lambda store: profile_of(store, slug))
        return {
            "slug": slug,
            "report": result.report,
            "hints": result.hints,
            "valuation": valuation,
            "profile": profile,
        }

    @server.tool(annotations=_READ)
    def companies(group: str | None = None) -> list[dict[str, object]]:
        """List the watchlist entries (identifiers, listing, sources), optionally one group."""
        with lock:
            return list_companies(settings, group)

    @server.tool(annotations=_LOOKUP)
    def lookup_company(query: str) -> dict[str, object]:
        """Search the SEC ticker list (by ticker or name) and GLEIF (by legal name).

        Use it to fill in a new entry: SEC gives cik, ticker and fiscal_year_end_month; GLEIF
        gives the LEI, country and ISINs (bonds included: pick the share ISIN, usually the one
        with the company's country prefix). Choose prices: twelvedata for US listings, euronext
        for Euronext markets (mic XAMS, XBRU, XDUB, XLIS, XMSM, XMIL, XOSL, XPAR), else yahoo.
        Choose financials: sec with a cik, esef for EU/EEA filers with an LEI, manual for
        companies on neither (German issuers, for example). Ask the user when unsure.
        """
        return lookup(settings, query)

    @server.tool(annotations=_EDIT)
    def add_company(company: Company, force: bool = False) -> dict[str, object]:  # noqa: FBT001, FBT002
        """Add a company to the watchlist, fetch its prices and financials, and publish.

        Takes a minute or so. If its prices cannot be fetched the add is undone and the reason
        returned (usually a wrong ticker, yahoo symbol or isin); force=true keeps it anyway.
        Returns the refresh report, hints for anything still missing, its valuation row and its
        profile. Tell the user the profile's strategy and the figures behind it (profitable
        years, years of positive free cash flow, revenue in EUR, whether it burns cash). Where
        the figures misread the company (a turnaround, a single good year), offer to set
        `strategy` in its entry with `update_company`; set it only when the user agrees.
        For a company with clinical trials, `trials_sponsor` is its lead sponsor's name exactly
        as ClinicalTrials.gov gives it; `refresh` of trials then follows its studies.
        """
        return changed(
            company.slug, change(lambda: live.add_company(settings, company, force=force))
        )

    @server.tool(annotations=_EDIT)
    def update_company(company: Company, force: bool = False) -> dict[str, object]:  # noqa: FBT001, FBT002
        """Replace the entry with the same slug (e.g. add an LEI, switch the price source).

        Fetches the company's data again; the change is undone if its prices fail.
        Get the current entry from `companies` first and change only what needs changing.
        Returns the same as `add_company`.
        """
        return changed(
            company.slug, change(lambda: live.update_company(settings, company, force=force))
        )

    @server.tool(annotations=_REMOVE)
    def remove_company(slug: str) -> dict[str, object]:
        """Take a company off the watchlist and drop its stored prices and financials.

        Only call it when the user asks. watchlist.yaml.bak keeps the previous list.
        """
        change(lambda: live.remove_company(settings, slug))
        return {"removed": slug}

    @server.tool(annotations=_READ)
    def signals(
        slugs: list[str] | None = None,
        days: int = 30,
        category: SignalCategory | None = None,
        ahead: int = 30,
        held: bool | None = None,  # noqa: FBT001
    ) -> list[dict[str, object]]:
        """List what deserves attention: notable events and standing conditions per company.

        Start here for "what's new", "what changed" or "anything to watch?". Categories:
        price (200-day average crosses, golden/death crosses, new 52-week highs or lows,
        drawdowns of 20%+, monthly moves of 15%+, volume spikes; for US listings
        short_interest_high, 10%+ of the float sold short, and short_interest_jump, 25%+ more
        shares sold short than at the settlement before once 5%+ of the float, dated by the
        settlement), estimates (from Yahoo, never in the score: results_beat or results_miss
        for a quarter's EPS 5%+ above or below the consensus, dated by its results day;
        estimates_cut or estimates_raised, standing, when this fiscal year's revenue or EPS
        consensus moved 5%+ in a month with 3+ analysts), fundamental (revenue
        growth or decline and operating margin change in the latest fiscal year and over the
        latest twelve months, on limits by the kind of company and against the twelve months
        a year before where the company's interim reports allow, else against that fiscal
        year, dated by their last quarter; revenue_accelerating or revenue_slowing for the
        latest quarter against the same quarter a year before; turned_profitable and
        cash_flow_positive, burn_falling and burn_rising, leverage_high above 4 times EBITDA,
        cash_conversion_low, and dilution for a share count up 10% or more in the latest
        fiscal year), insider (US Form 4 and German BaFin trades: open-market buys, and sales
        per person and month from EUR 250k, value in EUR; insider_cluster for two or more
        insiders buying within 90 days of each other, value their EUR total; Oslo and Nasdaq
        Nordic insider notices, without amounts) and filing (SEC 8-Ks with their items, new
        reports, offerings (S-1, S-3, F-1, F-3, 424B prospectuses), 13D/13G 5%-holder
        schedules; Oslo
        and Nasdaq Nordic inside information, financial reports and major-shareholding
        notices), calendar (results days, ex-dividend and dividend dates; Yahoo's dates are
        estimates, and a past results row is the day the company reported) and research
        (from our notes: a review that strengthened, weakened or mixed a thesis, an open
        check falling due, and review_due, a standing row for a company that reported after
        its last review) and position (from our trades: holding_strengthened, holding_weakened
        or holding_mixed when a review moved the thesis of a company we held, holding_check_*
        when one of its checks failed or only partly passed, holding_down and holding_up for a
        holding 15% below or 30% above its cost, small_bet_over_limit for a small bet costing
        more than its share of the capital and small_bets_over_cap when all of them together
        do, see `positions`) and score (the decision score's verdict, buy
        or sell, or research for a company that would score buy once a research round forms
        our view, as a standing row; see `scores`; challenge_due, standing from the day a
        company's verdict last moved until a bear-case review in its research file answers
        it, and verdict_fragile while the latest such review found the verdict fragile or an
        artefact), trial (ClinicalTrials.gov, for a company with trials_sponsor: trial_status,
        trial_date_moved when a primary completion moved by more than 30 days,
        trial_results_posted, dated by the registry's update; a running trial's estimated
        primary completion is also a calendar event) and industry (series_move, standing, on
        every company of an industry whose named series, a commodity or freight price, moved
        15% or more in a month; see series_moves). url links the filing, announcement or
        source.
        held is true on every row of a company we hold shares of, and those rows come first;
        held=true lists only them ("anything I should act on?"), held=false the rest.
        Each row has a kind, a one-line title and the value behind it. standing true means a
        condition that holds as of the latest data and is always returned; false means an
        event on its date, returned from `days` days back to `ahead` days on (for "who
        reports in the next two weeks?", category calendar with ahead 14). Check the data's
        date before calling it current. The detail behind them: price_signals,
        fundamental_signals, year_on_year, insider_trades, raw_filings and calendar (via
        `query`); estimates, surprises and short_interest for the Yahoo rows.
        """
        today = datetime.now(UTC).date()
        wanted = SignalFilter(slugs, category, days, ahead, held)
        return read(lambda store: signals_of(store, wanted, today))

    @server.tool(annotations=_READ)
    def research(slugs: list[str] | None = None) -> list[dict[str, object]]:
        """Our own view of each company, from the research notes, with what it waits for.

        Start here for "what do I think of X?" or "where do my theses stand?". view is the
        latest review that strengthened, weakened or mixed the thesis (since view_since),
        carried through rounds that left it unchanged; open means no review has moved it yet.
        last_change and last_note are the latest round's verdict. open_checks counts what the
        thesis still waits for, next_check_due the first due date. last_results and
        next_results are results days from the calendar (estimates unless confirmed). These
        are research notes and screens, not investment advice. For one company in full:
        `thesis`.
        """
        today = datetime.now(UTC).date()
        return read(lambda store: research_of(store, slugs, today))

    @server.tool(annotations=_READ)
    def thesis(slug: str) -> dict[str, object]:
        """One company's thesis in full: the view, every check, the reviews and dates ahead.

        position is our holding, if we have one (see `positions`). view_grounds says what the
        view rests on: the checks the review that set it cites, how each turned out, and any
        event it names.
        checks come open first, by due date, each with the day it was added; a judged check
        has its result and the date it was judged. reviews come newest first, each with its
        change and the source behind it; one that moved the view has grounds: the ids of
        checks judged since the review before (written before they were judged), a named
        event, or both. upcoming lists the calendar from today on (results, dividends, other
        dates to watch).
        """
        today = datetime.now(UTC).date()
        return read(lambda store: thesis_of(store, slug, today))

    @server.tool(annotations=_READ)
    def scores() -> list[dict[str, object]]:
        """Rank every company by its decision score: consider buying, holding or selling.

        Start here for "what should I buy or sell?". score runs from 0 to 100 with 50
        neutral; verdict is buy from buy_from (65, or 75 for an established company without
        a profit in each of its last three fiscal years), sell up to 35, hold between. action
        says it in words, for a company the owner holds and for one they do not. It weighs
        graded parts, each a fair comparison: our thesis, how good the business is (quality)
        and how safe its balance sheet (strength) on fixed thresholds, today's multiple
        against the company's own history and against its industry's peers, the progress of
        a young company's figures, how long its cash lasts (funding), how fast its share
        count grows (dilution), the industry's long-term trend and its hype cycle (peak hype
        counts against). While quality is negative, history and peers count only against:
        cheap needs quality. ruleset is the company's strategy and says which parts and
        weights apply: established (thesis 30%, quality 20%, history 15%, peers 15%,
        strength 10%, long-term 5%, hype 5%), emerging (revenue but no lasting profit:
        thesis 30%, progress 20%, peers 15%, funding 15%, dilution 10%, long-term 5%, hype
        5%) or pre_revenue (thesis 30%, progress 20% from the record of its checks, funding
        20%, dilution 10%, peers 10%, long-term 5%, hype 5%); the weights are in the
        score_weights table. Emerging and pre-revenue
        companies are small bets, and action says so: start small, add on proof (a held one
        only after a check passed since the last buy, else it holds), stop. Buy needs a view
        our research has formed: an open or weakened thesis never scores it, and an open one
        that would says "research first" in action. coverage_pct says how much of the weight
        had data; a verdict needs the thesis and one valuation part (history or peers).
        Companies with a verdict are listed first, then those without, each by score.
        reasons are the two parts that move the score most. It is a screen on our research
        and filed figures, not a finished valuation; for the full picture of one company:
        `score`.
        """
        return read(scores_of)

    @server.tool(annotations=_READ)
    def score(slug: str) -> dict[str, object]:
        """One company's decision score in full: each part with its reason and the data.

        parts: those of its ruleset among thesis, quality, history, peers, strength, progress,
        funding, dilution, long_term and hype, each from -2 (against buying) to +2 (for) with
        its weight and reason.
        own_history: today's multiples against the company's monthly history (percentile 10 =
        cheaper than in nine months of ten). fragility: per part of the score as last logged
        (as_of, today's after a refresh), the points it adds and score_without, the score had
        it scored zero; crosses marks a part without which the score would fall on the other
        side of buy_from or sell_to. industry: its
        multiple against the peer median or the aggregated industry average.
        peer_sensitivity: for a company compared on its peers, the lowest and highest median
        with any one peer left out (and which peer), and its multiple against each. peers:
        each peer's multiple from its report and on trailing figures (excluded ones say why).
        funding: its cash burn and how many years its cash and short-term investments last
        (runway_years), as of balance_sheet_end.
        dilution: its share count's growth over the last year and a year over three years.
        quality: its return on capital (or equity), cash conversion and free cash flow after
        share-based pay. strength: its net debt over EBITDA, interest cover and share count
        over three years. progress: its latest fiscal year's revenue growth, gross margin
        change, operating profit per unit of revenue added and change in cash burn. These
        four are shown for every company, whether or not its ruleset scores them.
        """
        return read(lambda store: score_of(store, slug))

    @server.tool(annotations=_READ)
    def track_record() -> dict[str, object]:
        """How accurate the decision score has been, and which parts earn their weight.

        Every refresh logs each company's score and parts. logged: since when, how many
        months, and the next date an outcome becomes known; verdicts: per horizon (months, see
        return_horizons), bet (position or small bet), verdict and benchmark, how the stocks did
        against their industry's peers (each in its own currency) and against a world index in
        EUR, dividends included: average excess return, hit_pct for positions (a buy that beat
        the benchmark, a sell that lagged it), and for small bets avg_return_pct (with equal
        stakes, the gain of all of them together) and worst_return_pct (the largest single
        loss); parts: per part, mean_ic (above 0, a higher part score went with a better
        return) and the average excess where the part said for, neutral, against. backtest:
        the same per part for the own-history part and the parts graded from filed figures
        (quality, strength, progress, dilution) tried on ten years of the past, an early and
        biased read, and part composite, those parts together on today's weights (its scores
        sit near zero, so read its mean_ic). views: per horizon, change (strengthened,
        weakened, mixed) and benchmark, what followed the research reviews that moved our
        view, from the first research round on: reviews, months, avg_excess_pct, hit_pct (a
        strengthened view that beat the benchmark, a weakened one that lagged it). Read
        caveats before drawing conclusions: below 12 months (meaningful false) do not suggest
        changing the weights.
        """
        return read(track_record_of)

    @server.tool(annotations=_READ)
    def industries() -> list[dict[str, object]]:
        """List the narrow industries the watchlist companies belong to, and how we read them.

        Two readings, kept apart: long_term_level (the structural trend over five to ten
        years: strong_headwind to strong_tailwind) and hype_level (the market's mood: none,
        building, peak, deflating, washed_out), each with a summary, the review date and
        dated, sourced evidence. metric is what the industry is valued on (ev_ebitda, pe,
        ev_sales, or price_cash: market cap over net cash, for early-stage companies);
        cyclical means its companies are compared with their past on a five-year average of
        EBITDA.
        """
        return read(industries_of)

    @server.tool(annotations=_READ)
    def positions() -> dict[str, object]:
        """List what the owner holds: one row per open position, and the total in EUR.

        Start here for "what do I hold?" or "how are my positions doing?". Per position: shares,
        avg_cost and cost (average cost, fees included), the latest price and value, gain and
        gain_pct in the trading currency (ccy), and cost_eur, value_eur, gain_eur and
        gain_eur_pct in EUR, where the cost uses each buy day's rate and the value today's, so
        the EUR gain includes the currency's move. weight_pct is its share of all positions,
        realised the gains of sells so far. bet says whether it is a small bet (an emerging or
        pre-revenue company) or a position, and capital_pct what it cost as a share of the
        capital in trades.yaml. view, open_checks and next_results come from the research
        notes and the calendar. Gains are price gains: dividends are not counted.
        total_eur sums the open positions; its realised_eur covers every sell, closed
        positions included. size gives the size rule beside them: one small bet may cost
        small_bet_limit_pct of the capital and all of them together small_bets_limit_pct,
        and small_bets_pct is where they stand (null without capital_eur in trades.yaml).
        For the trades behind a position: `trades`.
        """
        today = datetime.now(UTC).date()
        return read(lambda store: positions_of(store, today))

    @server.tool(annotations=_READ)
    def trades(slug: str | None = None) -> list[dict[str, object]]:
        """List the owner's trades, oldest first, optionally one company's.

        Each row has the trade (id, side, shares, price, fee, the EUR rate of its day) and what
        it leaves: shares_after, cost_basis and cost_basis_eur. A sell also has realised and
        realised_eur: its proceeds after the fee minus the average cost of the shares sold.
        """
        return read(lambda store: trades_of(store, slug))

    @server.tool(annotations=_EDIT)
    def add_trade(trade: NewTrade) -> dict[str, object]:
        """Record a buy or sell the owner made, in trades.yaml, and return the position.

        Only call it when the owner reports a trade. price is per share in the listing's
        currency and fee in the same currency; date defaults to today, and an earlier date is
        filed at its place; id is the broker's order id if the owner gives one (one is made up
        otherwise); eur_rate is the rate the owner actually got (units of the trade currency
        per EUR), else the ECB rate of the day applies. Refused for a company that is not on
        the watchlist, an id already listed, or a sell of more shares than held at that point.
        trades.yaml.bak keeps the previous file. Returns the trade's id and the company's
        position after it (null once sold out). For several trades at once, `add_trades`.
        """
        today = datetime.now(UTC).date()
        filed = change(lambda: live.add_trade(settings, trade, today))
        position = read(lambda store: position_row(store, trade.slug))
        return {"trade": filed.trade_ids[0], "report": filed.report, "position": position}

    @server.tool(annotations=_EDIT)
    def add_trades(trades: list[NewTrade]) -> dict[str, object]:
        """Record several trades at once, each at its place by date: all of them or none.

        For filing what `reconcile` lists as missing, once the owner agrees, or a batch the
        owner reports. Fields and refusals are those of `add_trade`; trades of one day keep
        the order given. Returns the ids in the order given and the position of each company
        touched (null once sold out).
        """
        today = datetime.now(UTC).date()
        filed = change(lambda: live.add_trades(settings, trades, today))
        slugs = sorted({trade.slug for trade in trades})
        positions = read(lambda store: {slug: position_row(store, slug) for slug in slugs})
        return {"trades": list(filed.trade_ids), "report": filed.report, "positions": positions}

    @server.tool(annotations=_READ)
    def reconcile(
        trades: list[BrokerTrade] | None = None,
        holdings: list[BrokerHolding] | None = None,
        watchlist: list[Instrument] | None = None,
        since: date | None = None,
    ) -> dict[str, object]:
        """Compare a broker's records with the owner's trades.yaml and watchlist; change nothing.

        Pass whichever the broker gives, read through its own connector or an export:
        `trades` (its buys and sells: id, instrument, date, side, shares, price and fee in
        ccy), `holdings` (instrument and shares held now) and `watchlist` (the instruments in
        its list). An instrument is matched by isin, else by ticker (and mic, if given).

        trades returns: `missing` (ready for `add_trades`, with the broker's id), `differs`
        (one trade on both sides with another date, side, shares, price, fee or currency),
        `only_in_file` (ours from `since` on, which defaults to the broker's first trade day,
        that the broker lacks), `unknown` (not on the watchlist) and `other_currency` (ours,
        but traded in another currency than our listing; never converted). holdings returns
        the companies whose shares differ from what the trades add up to (`with_missing`
        counts the missing trades too). watchlist returns `not_on_watchlist` and
        `not_in_list`. Show the owner the result; file `missing` with `add_trades` only once
        the owner agrees, and never correct a difference without asking.
        """
        records = BrokerRecords(trades=trades, holdings=holdings, watchlist=watchlist, since=since)
        with lock:
            return reconciliation(settings, records)

    @server.tool(annotations=_REMOVE)
    def remove_trade(id: str) -> dict[str, object]:  # noqa: A002
        """Take a trade out of trades.yaml by its id (see `trades`), e.g. one entered by mistake.

        Only call it when the owner asks. Refused when the remaining trades no longer add up
        (a later sell would exceed what is held). trades.yaml.bak keeps the previous file.
        """
        report = change(lambda: live.remove_trade(settings, id))
        return {"removed": id, "report": report}

    @server.tool(annotations=_READ)
    def gaps() -> list[dict[str, object]]:
        """Companies whose figures miss concepts, are out of date or give a doubtful market cap.

        "out of date": the year ended over 16 months ago, so a newer annual report should exist
        but the source has none (add it by hand in financials/<slug>.yaml, or switch source).
        "market cap ... check the share count": ours is over 25% from the data source's, so
        the share count may be wrong (a split, a unit, a class of shares left out); a company
        with many pre-funded warrants is counted with them, and so stays above it.
        period_end null: no years at all.
        """
        return read(gap_list)

    @server.tool(annotations=_READ)
    def query(sql: str) -> dict[str, object]:
        """Run one read-only DuckDB SELECT over the tables `describe` lists (max 500 rows).

        Unqualified names resolve to the raw tables and the marts. Take column names from
        `describe`; some differ from the `valuation` tool's keys (fcf_yield_pct,
        net_debt_ebitda, grp). Money is in full units of the reporting currency unless a column
        says otherwise.
        """
        return read(lambda store: run_query(store, sql))

    @server.tool(annotations=_REFRESH)
    def refresh(what: Job | None = None) -> list[str]:
        """Fetch fresh fx, prices, financials, filings, insider trades and/or results dates.

        Takes a minute or two, rewrites the local data and rebuilds the marts. Only call it
        when the user asks for fresh data. Leave `what` empty to refresh everything.
        `statements` fetches Yahoo's quarterly income statements for companies that file
        no 10-Qs (trailing figures where Yahoo agrees with the annual report).
        `estimates` keeps the day's analysts' estimates and the quarters' surprises, and
        `shorts` the short interest of US listings (both Yahoo; neither reaches the score).
        `research` only reloads the notes in research/<slug>.yaml, and `trades` the trades
        in trades.yaml, both without the network. `history` fetches ten years of monthly
        closes, splits and ECB rates, which the multiples' own history is built from.
        `industries` reloads industries/<key>.yaml (no network), `peers` fetches Yahoo's
        figures for every peer and watchlist company, and `benchmarks` the aggregated
        industry averages (at most monthly; they change once a year). `history` also fetches
        the peers' and the benchmark index's monthly closes for the track record. Every
        refresh logs the scores it ends with (one entry per day).
        """
        with lock:
            return refresh_data(settings, what)

    return server
