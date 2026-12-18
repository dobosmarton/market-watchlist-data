from __future__ import annotations

import math
from datetime import date, timedelta
from typing import TYPE_CHECKING, cast

import pytest

from wl.mcp_server import industries_of, score_of, scores_of, thesis_of
from wl.models import (
    Fact,
    IndustryBenchmark,
    Ledger,
    ListingFigures,
    MonthlyClose,
    PriceBar,
    PriceHistory,
)
from wl.sources.trades import TradeEntry, to_trades

from .conftest import (
    LATEST_YEAR,
    Fields,
    acme_facts,
    acme_prior_year,
    burning_year,
    growing_years,
    half_year,
    make_company,
    manual_fact,
    per_year,
    us_fact,
    weighted_shares,
    with_industry,
    with_notes,
    year_ends,
)

if TYPE_CHECKING:
    from pathlib import Path

    from wl.config import Watchlist
    from wl.store import Row, Store

TODAY = date(2026, 11, 28)
REPORTED = 18.333  # ACME's own EV/EBITDA: (50 x 100m shares + 500m net debt) / 300m
QUARTER_BELOW = math.log(0.75) / math.log(0.8)  # the peers part 25% below the median: +1.29
ACME_STRENGTH = 1 / 3  # net debt 500m over EBITDA 300m: 1.67 times, a third of a point for
STRONG_QUALITY = 5 / 3  # strong_record's: return on capital +2, conversion +1, cash flow +2


# ---------------------------------------------------------------- helpers
def reported_peers(*ebitdas: float, **figures: float) -> list[Fields]:
    """Peers A, B, C with these EBITDAs in their reports, 300 debt and 100 cash in USD."""
    return [
        {"name": n, "yahoo": n, "reported": {
            "period_end": "2025-12-31", "ccy": "USD", "unit": "units", "ebitda": e,
            "cash": 100.0, "debt": 300.0, "source_url": "https://example.com/report", **figures}}
        for n, e in zip("ABC", ebitdas, strict=True)
    ]  # fmt: skip


def shifted(day: date | None, years: int) -> date | None:
    """Move a day `years` years on (back, when negative); no day stays none."""
    return day.replace(year=day.year + years) if day else None


def acme_year(year: int) -> list[Fact]:
    """ACME's fiscal 2024 as acme_facts gives it, moved to fiscal `year`."""
    years = year - LATEST_YEAR
    return [
        fact.model_copy(update={
            "period_start": shifted(fact.period_start, years),
            "period_end": shifted(fact.period_end, years),
        })
        for fact in acme_facts()
    ]  # fmt: skip


def settled_record() -> list[Fact]:
    """ACME's fiscal 2022 to 2024, each like acme_facts' 2024: a profit in each, so settled."""
    return [*acme_year(2022), *acme_year(2023), *acme_facts()]


def strong_record() -> list[Fact]:
    """Give the settled record 500m of equity and 20m a year of share-based pay.

    That is a return on capital of 20%, cash conversion of 5 and free cash flow after
    share-based pay of 19% of revenue.
    """
    return [
        *settled_record(),
        *year_ends("StockholdersEquity", [5e8] * 3),
        *per_year("ShareBasedCompensation", [2e7] * 3),
    ]


def figures(symbol: str, multiple: float, slug: str | None = None) -> ListingFigures:
    """Yahoo figures in USD with this EV/EBITDA: enterprise value 1,200 over the EBITDA."""
    return ListingFigures(
        symbol=symbol, slug=slug, name=symbol, as_of=TODAY, ccy="USD", fin_ccy="USD",
        market_cap=1000.0, ebitda=1200.0 / multiple, debt=300.0, cash=100.0, net_income=50.0,
        revenue=800.0, change_52w=0.0, source="yahoo",
    )  # fmt: skip


def with_peers(store: Store, *peers: float, company: float = REPORTED) -> None:
    """Yahoo's EV/EBITDA for ACME (by default the same as its reports) and peers A, B, C."""
    store.upsert_listing_figures([
        figures("ACME", company, "acme"),
        *(figures(symbol, value) for symbol, value in zip("ABC", peers, strict=True)),
    ])  # fmt: skip


def cash_figures(
    symbol: str, net_cash: float, slug: str | None = None, *, market_cap: float = 1000.0
) -> ListingFigures:
    """Yahoo figures in USD of a loss-maker holding this much cash and no debt."""
    return ListingFigures(
        symbol=symbol, slug=slug, name=symbol, as_of=TODAY, ccy="USD", fin_ccy="USD",
        market_cap=market_cap, ebitda=-100.0, debt=0.0, cash=net_cash, net_income=-120.0,
        revenue=5.0, change_52w=0.0, source="yahoo",
    )  # fmt: skip


def with_cash_peers(store: Store, *net_cash: float, company: float = 5.0) -> None:
    """Yahoo's price to net cash for ACME (`company`) and for peers A, B, C (market cap 1,000)."""
    store.upsert_listing_figures([
        cash_figures("ACME", 1e9, "acme", market_cap=company * 1e9),
        *(cash_figures(symbol, cash) for symbol, cash in zip("ABC", net_cash, strict=True)),
    ])  # fmt: skip


def with_net_cash(store: Store, investments: float = 1.5e9) -> None:
    """ACME's fiscal 2024 with short-term investments: 1bn of net cash by default."""
    held = us_fact("ShortTermInvestments", investments, start=None, end=date(2024, 12, 31))
    store.replace_facts("acme", [*acme_facts(), held])


def with_history(store: Store, *closes: float) -> None:
    """Month-end closes from April 2025 on (ACME's fiscal 2024 is known from April 2025)."""
    months = [date(2025 + (3 + n) // 12, (3 + n) % 12 + 1, 28) for n in range(len(closes))]
    store.replace_price_history("acme", [PriceHistory(
        slug="acme",
        closes=tuple(MonthlyClose(slug="acme", date=day, close=close, adj_close=close, ccy="USD",
                                  source="t")
                     for day, close in zip(months, closes, strict=True)),
        splits=(),
    )])  # fmt: skip


def with_benchmark(store: Store, ev_ebitda: float) -> None:
    store.replace_benchmarks("Europe", [IndustryBenchmark(
        source="damodaran", region="Europe", industry="Machinery", as_of=date(2026, 1, 5),
        firms=210, ev_ebitda=ev_ebitda, pe=None, ev_sales=None,
    )])  # fmt: skip


def with_scored_company(store: Store, tmp_path: Path) -> None:
    """ACME with a strengthened thesis, peers 25% dearer and a building hype: a buy."""
    with_notes(store, "strengthened")
    hype = {
        "level": "building", "summary": "Rising attention.", "reviewed": "2026-11-28",
        "evidence": [{"claim": "Peers up 60%.", "date": "2026-11-28",
                      "source_url": "https://example.com/peers"}],
    }  # fmt: skip
    with_industry(store, tmp_path, hype=hype)
    with_peers(store, 20.0, 24.444, 30.0)


def parts(store: Store) -> dict[str, float]:
    rows = store.query("SELECT part, round(score, 3) AS score FROM score_parts WHERE slug = 'acme'")
    return {str(row["part"]): float(str(row["score"])) for row in rows}


def weights(store: Store) -> dict[str, float]:
    rows = store.query("SELECT part, weight FROM score_parts WHERE slug = 'acme'")
    return {str(row["part"]): float(str(row["weight"])) for row in rows}


def reasons(store: Store) -> dict[str, str]:
    rows = store.query("SELECT part, reason FROM score_parts WHERE slug = 'acme'")
    return {str(row["part"]): str(row["reason"]) for row in rows}


def verdict(store: Store) -> Row:
    (row,) = store.query("SELECT * FROM scores WHERE slug = 'acme'")
    return row


def compared(store: Store) -> Row:
    (row,) = store.query("SELECT * FROM peer_valuation")
    return row


# ---------------------------------------------------------------- the thesis
@pytest.mark.parametrize(
    ("view", "score"),
    [("strengthened", 2.0), ("open", 0.5), ("mixed", 0.0), ("weakened", -1.0)],
)
def test_the_thesis_part_is_our_view_plus_the_record_of_checks(
    loaded: Store, view: str, score: float
) -> None:
    with_notes(loaded, view)  # one check judged, and it passed: half a point more

    assert parts(loaded)["thesis"] == score


def test_the_thesis_part_says_why(loaded: Store) -> None:
    with_notes(loaded)

    assert reasons(loaded)["thesis"] == (
        "Our view is weakened since 7 Nov 2026, on an event: Order guide cut; of the checks "
        "judged, 1 passed, 0 partly and 0 failed."
    )


# ---------------------------------------------------------------- its own history
def test_history_counts_only_with_three_years_of_months(loaded: Store) -> None:
    with_notes(loaded)

    # today's EV/EBITDA is 18.3 (price 50, fiscal 2024); the past runs 30..65 a share
    with_history(loaded, *[30.0 + n for n in range(35)])
    assert "history" not in parts(loaded)

    with_history(loaded, *[30.0 + n for n in range(36)])
    (row,) = loaded.query(
        "SELECT percentile FROM own_valuation WHERE slug = 'acme' AND metric = 'ev_ebitda'"
    )
    percentile = float(str(row["percentile"]))
    assert parts(loaded)["history"] == pytest.approx((50 - percentile) / 25, abs=1e-3)
    assert reasons(loaded)["history"].startswith("EV/EBITDA of 18.3 is higher than in ")


def test_a_short_cycle_history_falls_back_to_the_plain_multiple(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded)
    with_industry(loaded, tmp_path, cyclical=True)  # one fiscal year: no cycle-adjusted series
    with_history(loaded, *[30.0 + n for n in range(36)])

    (row,) = loaded.query("SELECT metric FROM score_parts WHERE slug = 'acme' AND part = 'history'")

    assert row["metric"] == "ev_ebitda"


def test_history_is_capped_at_two_points(loaded: Store) -> None:
    with_notes(loaded)
    with_history(loaded, *[200.0] * 40)  # always far dearer than today

    assert parts(loaded)["history"] == 2.0


def test_a_latest_close_that_is_not_a_number_scores_no_valuation_part(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded)
    with_industry(loaded, tmp_path, peers=reported_peers(60.0, 50.0, 40.0))
    with_peers(loaded, 5.0, 5.0, 5.0)
    with_history(loaded, *[30.0 + n for n in range(36)])
    assert {"history", "peers"} <= set(parts(loaded))

    # a NaN close makes today's multiples NaN, which sorts above every number: clamped, it
    # would read as a full -2 for the history part and +2 for the peers part
    loaded.upsert_prices([PriceBar(
        slug="acme", date=date(2026, 10, 28), open=None, high=None, low=None, close=math.nan,
        volume=None, ccy="USD", source="yahoo",
    )])  # fmt: skip

    assert {"history", "peers"}.isdisjoint(parts(loaded))


# ---------------------------------------------------------------- its peers
@pytest.mark.parametrize(
    ("peers", "score"),
    [((20.0, 22.917, 30.0), 1.0), ((12.0, 14.667, 16.0), -1.0)],
    ids=["a fifth below the median", "a quarter above it"],
)
def test_peers_count_a_point_for_each_quarter_on_a_log_scale(
    loaded: Store, tmp_path: Path, peers: tuple[float, float, float], score: float
) -> None:
    with_notes(loaded)
    with_industry(loaded, tmp_path)
    with_peers(loaded, *peers)  # ACME at 18.3x

    assert parts(loaded)["peers"] == pytest.approx(score, abs=1e-3)


def test_the_peers_part_says_how_far_from_the_median_it_is(loaded: Store, tmp_path: Path) -> None:
    with_notes(loaded)
    with_industry(loaded, tmp_path)
    with_peers(loaded, 20.0, 24.444, 30.0)  # 18.3x against a median of 24.4x

    assert reasons(loaded)["peers"] == (
        "EV/EBITDA of 18.3 is 25% below the median of 3 Widgets peers (24.4, on trailing "
        "twelve-month figures)."
    )


def test_peers_are_not_used_when_the_trailing_figures_disagree_with_the_companys_report(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded)
    with_industry(loaded, tmp_path)
    with_peers(loaded, 20.0, 24.444, 30.0, company=9.0)  # Yahoo half of what the report gives

    row = compared(loaded)

    assert "peers" not in parts(loaded)
    assert (row["trusted"], row["basis"], round(float(str(row["ttm_gap_pct"])))) == (
        False, None, -51,
    )  # fmt: skip


def test_without_trusted_peers_the_broad_average_stands_in_at_half_strength(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded)
    with_industry(loaded, tmp_path, benchmark={"industry": "Machinery", "region": "Europe"})
    with_peers(loaded, 20.0, 24.444, 30.0, company=9.0)
    with_benchmark(loaded, 15.0)

    # 18.3x against 15x on the log scale, halved
    assert parts(loaded)["peers"] == pytest.approx(
        -math.log(18.333 / 15) / math.log(1.25) / 2, abs=1e-3
    )
    assert reasons(loaded)["peers"].endswith(
        "its peers wait for figures from their reports, since its multiple on trailing figures is "
        "51% off its own report."
    )


def with_peers_and_average(store: Store, tmp_path: Path, average: float) -> None:
    """ACME at 18.3x, 25% below its peers' median of 24.4x, and the Machinery average given."""
    with_notes(store)
    with_industry(store, tmp_path, benchmark={"industry": "Machinery", "region": "Europe"})
    with_peers(store, 20.0, 24.444, 30.0)
    with_benchmark(store, average)


AGREEMENT_IDS = ["the average agrees less", "it disagrees", "it agrees more"]


@pytest.mark.parametrize(
    ("average", "score"),
    [(20.0, -math.log(REPORTED / 20) / math.log(1.25)), (15.0, 0.0), (40.0, QUARTER_BELOW)],
    ids=AGREEMENT_IDS,
)
def test_a_peer_reading_counts_only_as_far_as_the_aggregated_average_agrees(
    loaded: Store, tmp_path: Path, average: float, score: float
) -> None:
    with_peers_and_average(loaded, tmp_path, average)

    assert parts(loaded)["peers"] == pytest.approx(score, abs=1e-3)


@pytest.mark.parametrize(
    ("average", "ending"),
    [
        (20.0, "puts it 8% below, so it counts only that far."),
        (15.0, "puts it 22% above, so the two disagree and it counts for nothing."),
        (40.0, "puts it 54% below."),
    ],
    ids=AGREEMENT_IDS,
)
def test_the_peers_part_says_how_far_the_aggregated_average_agrees(
    loaded: Store, tmp_path: Path, average: float, ending: str
) -> None:
    with_peers_and_average(loaded, tmp_path, average)

    assert reasons(loaded)["peers"].endswith(
        f"(24.4, on trailing twelve-month figures); the Europe average for Machinery "
        f"({average:.1f}, 210 firms, January 2026) {ending}"
    )


def test_the_broad_average_standing_in_says_which_months_file_it_is(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded)
    with_industry(loaded, tmp_path, benchmark={"industry": "Machinery", "region": "Europe"})
    with_peers(loaded, 20.0, 24.444, 30.0, company=9.0)  # the peers wait, the average stands in
    with_benchmark(loaded, 15.0)

    reason = reasons(loaded)["peers"]

    assert "the Europe average for Machinery (15.0, 210 firms, January 2026); " in reason


def test_peers_with_reported_figures_are_compared_with_the_companys_report(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded)
    # each peer's EV is 1,200 USD (market cap 1,000 from Yahoo + 300 debt - 100 cash) over the
    # EBITDA of its report: 60, 50 and 40, so 20x, 24x and 30x
    with_industry(loaded, tmp_path, peers=reported_peers(60.0, 50.0, 40.0))
    with_peers(loaded, 5.0, 5.0, 5.0, company=9.0)  # Yahoo's EBITDA no longer matters

    row = compared(loaded)

    assert (row["peer_data"], row["trusted"]) == ("reported", True)
    assert row["value"] == pytest.approx(REPORTED, abs=1e-3)
    assert row["peer_median"] == pytest.approx(24.0)
    assert reasons(loaded)["peers"].endswith("(24.0, from their annual reports).")


def test_equity_accounted_stakes_come_off_a_peers_enterprise_value(
    loaded: Store, tmp_path: Path
) -> None:
    with_industry(loaded, tmp_path, peers=reported_peers(50.0, 50.0, 50.0, associates=600.0))
    with_peers(loaded, 5.0, 5.0, 5.0)

    assert compared(loaded)["peer_median"] == pytest.approx(12.0)  # (1,200 - 600) / 50


def test_short_term_investments_come_off_a_peers_enterprise_value(
    loaded: Store, tmp_path: Path
) -> None:
    peers = reported_peers(50.0, 50.0, 50.0, short_term_investments=600.0)
    with_industry(loaded, tmp_path, peers=peers)
    with_peers(loaded, 5.0, 5.0, 5.0)

    assert compared(loaded)["peer_median"] == pytest.approx(12.0)  # (1,200 - 600) / 50


def test_a_peers_one_off_gains_come_off_its_ebitda(loaded: Store, tmp_path: Path) -> None:
    with_industry(loaded, tmp_path, peers=reported_peers(50.0, 50.0, 50.0, one_off_gains=10.0))
    with_peers(loaded, 5.0, 5.0, 5.0)

    assert compared(loaded)["peer_median"] == pytest.approx(30.0)  # 1,200 / (50 - 10)


def test_a_company_below_its_net_cash_scores_as_the_cheapest(loaded: Store, tmp_path: Path) -> None:
    # 6bn of short-term investments: EV 5bn + 1bn debt - 0.5bn cash - 6bn = -0.5bn
    investments = us_fact("ShortTermInvestments", 6e9, start=None, end=date(2024, 12, 31))
    loaded.replace_facts("acme", [*acme_facts(), investments])
    with_industry(loaded, tmp_path, peers=reported_peers(60.0, 50.0, 40.0))
    with_peers(loaded, 5.0, 5.0, 5.0)

    score, reason = parts(loaded)["peers"], reasons(loaded)["peers"]
    assert (score, reason.startswith("It trades below its net cash")) == (2.0, True)


def test_peers_mostly_below_their_net_cash_are_no_yardstick(loaded: Store, tmp_path: Path) -> None:
    # each peer's EV: 1,000 + 300 debt - 100 cash - 1,500 = -300
    peers = reported_peers(50.0, 50.0, 50.0, short_term_investments=1500.0)
    with_industry(loaded, tmp_path, peers=peers)
    with_peers(loaded, 5.0, 5.0, 5.0)

    assert (compared(loaded)["peer_median"], compared(loaded)["basis"]) == (-6.0, None)


def test_a_spin_off_without_an_annual_share_count_is_valued_on_its_trailing_filings(
    loaded: Store, tmp_path: Path
) -> None:
    # the year before the spin-off typed in from its Form 10 (no shares), then a 10-Q
    typed = [
        manual_fact("revenue", 2e9), manual_fact("net_income", 1e8),
        manual_fact("cash", 5e8, flow=False),
    ]  # fmt: skip
    loaded.replace_facts("acme", [*typed, *half_year()])
    with_industry(loaded, tmp_path, metric="pe", peers=reported_peers(1.0, 1.0, 1.0))
    with_peers(loaded, 5.0, 5.0, 5.0)

    (trailing,) = loaded.query("SELECT pe_ttm FROM valuation WHERE slug = 'acme'")

    assert compared(loaded)["reported"] == pytest.approx(float(str(trailing["pe_ttm"])))


# ---------------------------------------------------------------- price to net cash
def test_a_company_is_compared_with_its_peers_on_price_to_net_cash(
    loaded: Store, tmp_path: Path
) -> None:
    with_net_cash(loaded)  # a market cap of 5bn over 1bn of net cash: 5.0
    with_industry(loaded, tmp_path, metric="price_cash")
    with_cash_peers(loaded, 100.0, 150.0, 200.0)  # 10.0, 6.7 and 5.0

    row = compared(loaded)

    assert (row["basis"], row["value"]) == ("peers", pytest.approx(5.0))
    assert row["peer_median"] == pytest.approx(6.667, abs=1e-3)
    assert parts(loaded)["peers"] == pytest.approx(QUARTER_BELOW, abs=1e-3)
    assert reasons(loaded)["peers"] == (
        "Price to net cash of 5.0 is 25% below the median of 3 Widgets peers (6.7, on trailing "
        "twelve-month figures)."
    )


def test_the_companys_price_to_net_cash_comes_from_its_own_balance_sheet(
    loaded: Store, tmp_path: Path
) -> None:
    with_net_cash(loaded)
    with_industry(loaded, tmp_path, metric="price_cash")
    with_cash_peers(loaded, 100.0, 150.0, 200.0, company=10.0)  # Yahoo's market cap is twice

    row = compared(loaded)

    assert (row["value"], row["ttm"], row["trusted"]) == (
        pytest.approx(5.0), pytest.approx(10.0), True,
    )  # fmt: skip


def test_price_to_net_cash_never_falls_back_to_the_broad_average(
    loaded: Store, tmp_path: Path
) -> None:
    with_net_cash(loaded)
    benchmark = {"industry": "Machinery", "region": "Europe"}
    with_industry(loaded, tmp_path, metric="price_cash", benchmark=benchmark)
    loaded.replace_benchmarks("Europe", [IndustryBenchmark(
        source="damodaran", region="Europe", industry="Machinery", as_of=date(2026, 1, 5),
        firms=210, ev_ebitda=15.0, pe=20.0, ev_sales=3.0,
    )])  # fmt: skip

    row = compared(loaded)  # no peer has figures, and there is no average to stand in

    assert (row["benchmark"], row["basis"]) == (None, None)
    assert "peers" not in parts(loaded)


def test_a_company_below_its_net_cash_says_so(loaded: Store, tmp_path: Path) -> None:
    with_net_cash(loaded, 6e9)  # 5.5bn of net cash against a market cap of 5bn
    with_industry(loaded, tmp_path, metric="price_cash")
    with_cash_peers(loaded, 400.0, 500.0, 600.0)  # 2.5, 2.0 and 1.7

    assert reasons(loaded)["peers"] == (
        "It trades below its net cash: its price to net cash of 0.9 is 55% below the median of "
        "3 Widgets peers (2.0, on trailing twelve-month figures)."
    )


def test_an_industry_on_price_to_net_cash_has_no_history_part(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded)
    with_net_cash(loaded)
    with_industry(loaded, tmp_path, metric="price_cash")
    with_history(loaded, *[30.0 + n for n in range(36)])

    assert "history" not in parts(loaded)


# ---------------------------------------------------------------- the industry readings
@pytest.mark.parametrize(
    ("long_term", "hype", "expected"),
    [
        ("strong_tailwind", "peak", {"long_term": 2.0, "hype": -2.0}),
        ("headwind", "washed_out", {"long_term": -1.0, "hype": 1.0}),
        ("neutral", "deflating", {"long_term": 0.0, "hype": -0.5}),
    ],
)
def test_the_industry_readings_are_scored_apart(
    loaded: Store, tmp_path: Path, long_term: str, hype: str, expected: dict[str, float]
) -> None:
    with_industry(
        loaded, tmp_path,
        long_term={"level": long_term, "summary": "Demand grows.", "reviewed": "2026-11-28"},
        hype={"level": hype, "summary": "Mood.", "reviewed": "2026-11-28"},
    )  # fmt: skip

    found = parts(loaded)

    assert {k: found[k] for k in expected} == expected
    assert reasons(loaded)["long_term"] == (
        f"Widgets: {long_term.replace('_', ' ')} (reviewed 28 Nov 2026). Demand grows."
    )


# ---------------------------------------------------------------- rulesets and funding
NEUTRAL = {"level": "neutral", "summary": "s", "reviewed": "2026-11-28"}
NO_HYPE = {"level": "none", "summary": "s", "reviewed": "2026-11-28"}


def test_every_rulesets_weights_add_up_to_one(store: Store) -> None:
    rows = store.query("SELECT ruleset, sum(weight) AS total FROM score_weights GROUP BY ruleset")

    assert {str(row["ruleset"]): float(str(row["total"])) for row in rows} == {
        "established": 1.0, "emerging": 1.0, "pre_revenue": 1.0,
    }  # fmt: skip


def emerging_record() -> list[Fact]:
    """ACME growing 50% to 150m of revenue, its loss down 20m and its burn halved to 50m.

    Its 400m of cash at the end of fiscal 2024 lasts eight years.
    """
    return [
        *growing_years(revenue=[1e8, 1.5e8], op_income=[-1e8, -8e7], fcf=[-1e8, -5e7]),
        *year_ends("CashAndCashEquivalentsAtCarryingValue", [4e8]),
    ]


def test_a_company_with_revenue_and_no_profit_is_scored_as_emerging(loaded: Store) -> None:
    with_notes(loaded)
    loaded.replace_facts("acme", emerging_record())

    assert verdict(loaded)["ruleset"] == "emerging"


def test_an_emerging_company_weighs_its_progress_instead_of_its_own_history(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded)
    loaded.replace_facts("acme", emerging_record())
    with_industry(loaded, tmp_path, metric="ev_sales", long_term=NEUTRAL, hype=NO_HYPE)

    assert weights(loaded) == {
        "thesis": 0.3, "progress": 0.2, "funding": 0.15, "long_term": 0.05, "hype": 0.05,
    }  # fmt: skip


def test_a_company_without_revenue_is_scored_as_pre_revenue(loaded: Store) -> None:
    with_notes(loaded)
    loaded.replace_facts("acme", burning_year())

    assert verdict(loaded)["ruleset"] == "pre_revenue"


def test_the_owners_strategy_decides_the_ruleset(loaded: Store) -> None:
    with_notes(loaded)
    loaded.sync_companies([make_company().model_copy(update={"strategy": "emerging"})])

    assert verdict(loaded)["ruleset"] == "emerging"


def test_the_industry_names_the_multiple_but_not_the_ruleset(loaded: Store, tmp_path: Path) -> None:
    with_notes(loaded)
    with_industry(loaded, tmp_path, metric="price_cash")  # ACME makes a profit

    assert verdict(loaded)["ruleset"] == "established"


def test_a_bank_has_no_funding_part(loaded: Store, tmp_path: Path) -> None:
    with_notes(loaded)
    loaded.replace_facts("acme", burning_year())
    with_industry(loaded, tmp_path, metric="pe")  # a bank's operating cash flow is its trade

    assert "funding" not in parts(loaded)


@pytest.mark.parametrize(
    ("cash", "score"),
    [(0.0, -2.0), (1e8, -1.5), (4e8, 0.0), (6e8, 1.0), (2e9, 1.0)],
)
def test_two_years_of_cash_is_neutral_and_a_long_runway_scores_one_point_at_most(
    loaded: Store, cash: float, score: float
) -> None:
    loaded.replace_facts("acme", burning_year(cash=cash))  # a burn of 200m a year

    assert parts(loaded)["funding"] == pytest.approx(score)


def test_the_funding_part_says_how_long_the_cash_lasts(loaded: Store) -> None:
    loaded.replace_facts("acme", burning_year(cash=3e8, investments=1e8))

    assert reasons(loaded)["funding"] == (
        "Cash and short-term investments of 400m USD (31 Dec 2024) last 2.0 years at a burn of "
        "200m a year (fiscal year to 31 Dec 2024)."
    )


def test_parts_of_equal_weight_keep_a_fixed_order(loaded: Store, tmp_path: Path) -> None:
    with_notes(loaded)
    loaded.replace_facts("acme", burning_year())
    with_industry(loaded, tmp_path, long_term=NEUTRAL, hype=NO_HYPE)  # 5% each

    detail = score_of(loaded, "acme")

    assert verdict(loaded)["parts"] == "thesis, funding, progress, hype, long_term"
    assert [p["part"] for p in cast("list[Row]", detail["parts"])] == [
        "thesis", "funding", "progress", "hype", "long_term",
    ]  # fmt: skip


def burning_since_2023(shares_2023: float) -> list[Fact]:
    """ACME burning cash in fiscal 2024 on 100m shares, after a fiscal 2023 on `shares_2023`."""
    loss_2023 = us_fact("NetIncomeLoss", -1e8, start=date(2023, 1, 1), end=date(2023, 12, 31))
    return [*burning_year(), loss_2023, weighted_shares(shares_2023, 2023)]


@pytest.mark.parametrize(
    ("shares_2023", "score"),
    [(1e8 / 0.9, 1.0), (1e8, 1.0), (1e8 / 1.1, 0.0), (1e8 / 1.2, -1.0), (1e8 / 1.4, -2.0)],
    ids=["shrinking", "flat", "10% more", "20% more", "40% more"],
)
def test_a_share_count_growing_a_tenth_a_year_is_neutral_and_each_tenth_more_a_point_against(
    loaded: Store, shares_2023: float, score: float
) -> None:
    loaded.replace_facts("acme", burning_since_2023(shares_2023))

    assert parts(loaded)["dilution"] == pytest.approx(score)


def test_the_dilution_part_says_how_fast_the_share_count_grew(loaded: Store) -> None:
    loaded.replace_facts("acme", burning_since_2023(8e7))

    assert reasons(loaded)["dilution"] == "Share count +25% in fiscal 2024."


def doubling_established_company(store: Store) -> None:
    """Give ACME two profitable years, its share count doubling from 50m to 100m."""
    store.replace_facts("acme", [*acme_facts(), *acme_prior_year(), weighted_shares(5e7, 2023)])


def test_an_established_company_has_no_dilution_part(loaded: Store) -> None:
    doubling_established_company(loaded)

    assert "dilution" not in parts(loaded)


def test_the_score_tool_shows_the_dilution_of_every_company(loaded: Store) -> None:
    with_notes(loaded)
    doubling_established_company(loaded)

    dilution = cast("Row", score_of(loaded, "acme")["dilution"])

    assert dilution["growth_pct"] == pytest.approx(100.0)


def test_the_score_tool_shows_the_funding_behind_its_part(loaded: Store) -> None:
    with_notes(loaded)
    loaded.replace_facts("acme", burning_year())

    funding = cast("Row", score_of(loaded, "acme")["funding"])

    assert (funding["burns_cash"], funding["runway_years"]) == (True, pytest.approx(2.0))


# ---------------------------------------------------------------- quality and strength
def with_equity(store: Store, equity: float) -> None:
    """Give ACME's fiscal 2024 this equity and no cash flow, so its quality is its return.

    The return is operating profit of 200m over the equity and 500m of net debt.
    """
    store.replace_facts("acme", [
        *acme_facts(without="NetCashProvidedByUsedInOperatingActivities"),
        *year_ends("StockholdersEquity", [equity]),
    ])  # fmt: skip


@pytest.mark.parametrize(
    ("equity", "score"), [(5e8, 2.0), (1.5e9, 0.0), (3.5e9, -1.0)], ids=["20%", "10%", "5%"]
)
def test_a_return_on_capital_of_a_tenth_is_neutral_and_each_five_points_more_one_for(
    loaded: Store, equity: float, score: float
) -> None:
    with_equity(loaded, equity)

    assert parts(loaded)["quality"] == pytest.approx(score)


def test_the_quality_part_is_the_average_of_its_inputs(loaded: Store) -> None:
    loaded.replace_facts("acme", strong_record())

    assert parts(loaded)["quality"] == pytest.approx(STRONG_QUALITY, abs=1e-3)


def test_the_quality_part_names_its_inputs(loaded: Store) -> None:
    loaded.replace_facts("acme", strong_record())

    assert reasons(loaded)["quality"] == (
        "Quality: return on capital of 20% (median of 3 fiscal years); operating cash flow 5.0 "
        "times net income over 3 fiscal years; free cash flow after share-based pay 19% of "
        "revenue over 3 fiscal years."
    )


def test_without_a_return_there_is_no_quality_part(loaded: Store) -> None:
    # ACME files no equity: cash conversion alone only rules out a danger
    assert "quality" not in parts(loaded)


def test_a_bank_is_judged_on_its_return_on_equity_alone(loaded: Store, tmp_path: Path) -> None:
    loaded.replace_facts("acme", [*acme_facts(), *year_ends("StockholdersEquity", [1e9])])
    with_industry(loaded, tmp_path, metric="pe")

    assert reasons(loaded)["quality"] == (
        "Quality: return on equity of 10% (median of 1 fiscal year)."
    )


def test_a_banks_strength_leaves_its_debt_out(loaded: Store, tmp_path: Path) -> None:
    with_industry(loaded, tmp_path, metric="pe")

    assert "strength" not in parts(loaded)


def test_net_debt_of_twice_ebitda_is_neutral_and_each_turn_less_a_point_for(loaded: Store) -> None:
    assert parts(loaded)["strength"] == pytest.approx(ACME_STRENGTH, abs=1e-3)


def test_the_worse_of_leverage_and_interest_cover_counts(loaded: Store) -> None:
    # operating profit 200m covers 100m of interest twice: -4/3, worse than its leverage
    loaded.replace_facts("acme", [*acme_facts(), *per_year("InterestExpense", [1e8])])

    assert parts(loaded)["strength"] == pytest.approx(-4 / 3, abs=1e-3)


def test_net_cash_counts_a_point_and_leaves_interest_cover_out(loaded: Store) -> None:
    investments = us_fact("ShortTermInvestments", 1.5e9, start=None, end=date(2024, 12, 31))
    interest = per_year("InterestExpense", [1e8])
    loaded.replace_facts("acme", [*acme_facts(), investments, *interest])

    assert (parts(loaded)["strength"], reasons(loaded)["strength"]) == (1.0, "Strength: net cash.")


def test_net_debt_without_ebitda_counts_fully_against(loaded: Store) -> None:
    loss = per_year("OperatingIncomeLoss", [-2e8])  # EBITDA: -200m + 100m of depreciation
    loaded.replace_facts("acme", [*acme_facts(without="OperatingIncomeLoss"), *loss])

    assert parts(loaded)["strength"] == -2.0


@pytest.mark.parametrize(
    ("shares_2021", "score"),
    [(1e8 / 0.97**3, 1.0), (1e8 / 1.03**3, -1.0)],
    ids=["3% a year bought back", "3% a year issued"],
)
def test_shares_bought_back_count_for_strength_and_shares_issued_against(
    loaded: Store, shares_2021: float, score: float
) -> None:
    year_2021 = [  # a profit in both years on file, so established
        us_fact("Revenues", 2e9, start=date(2021, 1, 1), end=date(2021, 12, 31)),
        us_fact("OperatingIncomeLoss", 2e8, start=date(2021, 1, 1), end=date(2021, 12, 31)),
        weighted_shares(shares_2021, 2021),
    ]
    loaded.replace_facts("acme", [*acme_facts(), *year_2021])

    assert parts(loaded)["strength"] == pytest.approx((ACME_STRENGTH + score) / 2, abs=1e-3)


@pytest.mark.parametrize(
    ("peers", "score"),
    [((36.0, 40.0, 50.0), 0.0), ((8.0, 9.0, 10.0), -2.0)],
    ids=["cheap counts for nothing", "dear still counts against"],
)
def test_while_quality_is_negative_the_peers_part_counts_only_against(
    loaded: Store, tmp_path: Path, peers: tuple[float, float, float], score: float
) -> None:
    with_equity(loaded, 7.5e9)  # a return on capital of 2.5%: quality -1.5
    with_industry(loaded, tmp_path)
    with_peers(loaded, *peers)

    assert parts(loaded)["peers"] == score


def test_a_cheap_part_that_counts_for_nothing_says_why(loaded: Store, tmp_path: Path) -> None:
    with_equity(loaded, 7.5e9)
    with_industry(loaded, tmp_path)
    with_peers(loaded, 36.0, 40.0, 50.0)

    assert reasons(loaded)["peers"].endswith(
        "It counts for nothing while the quality part is negative."
    )


def test_the_score_tool_shows_the_quality_and_strength_behind_their_parts(loaded: Store) -> None:
    with_notes(loaded)

    detail = score_of(loaded, "acme")

    assert (
        cast("Row", detail["quality"])["cash_conversion"],
        cast("Row", detail["strength"])["net_debt_ebitda"],
    ) == (5.0, 1.67)  # the tool rounds to two decimals


# ---------------------------------------------------------------- progress
EMERGING_PROGRESS = (1.5 + 0.0 + 1.6 + 2.0) / 4  # growth, gross margin, leverage, burn


def test_an_emerging_companys_progress_is_the_average_of_its_inputs(loaded: Store) -> None:
    loaded.replace_facts("acme", emerging_record())

    assert parts(loaded)["progress"] == pytest.approx(EMERGING_PROGRESS, abs=1e-3)


def test_the_progress_part_names_its_inputs(loaded: Store) -> None:
    loaded.replace_facts("acme", emerging_record())

    assert reasons(loaded)["progress"] == (
        "Progress: revenue +50% in fiscal 2024; gross margin +0.0 points to 60%; operating "
        "profit +0.40 for each unit of revenue added; cash burn down 50%."
    )


def test_the_progress_part_says_when_free_cash_flow_turned_positive(loaded: Store) -> None:
    loaded.replace_facts("acme", growing_years(revenue=[1e8, 1.5e8], fcf=[-1e8, 1e7]))

    assert reasons(loaded)["progress"].endswith("; free cash flow turned positive.")


def test_an_established_company_has_no_progress_part(loaded: Store) -> None:
    loaded.replace_facts("acme", [*acme_facts(), *acme_prior_year()])

    assert "progress" not in parts(loaded)


def test_a_pre_revenue_companys_progress_is_its_checks_at_full_strength(loaded: Store) -> None:
    with_notes(loaded)  # one check judged, and it passed
    loaded.replace_facts("acme", burning_year())

    assert parts(loaded)["progress"] == 2.0


def test_a_pre_revenue_companys_checks_leave_its_thesis_part(loaded: Store) -> None:
    with_notes(loaded, "strengthened")
    loaded.replace_facts("acme", burning_year())

    assert (parts(loaded)["thesis"], reasons(loaded)["thesis"]) == (
        1.5, "Our view is strengthened since 7 Nov 2026, on an event: Order guide cut.",
    )  # fmt: skip


def test_the_score_tool_shows_the_progress_behind_its_part(loaded: Store) -> None:
    with_notes(loaded)
    loaded.replace_facts("acme", emerging_record())

    progress = cast("Row", score_of(loaded, "acme")["progress"])

    assert progress["burn_change_pct"] == -50.0


# ---------------------------------------------------------------- small bets
CHECK_JUDGED = date(2026, 11, 7)  # the day the example notes' one judged check passed


def small_bet(store: Store, tmp_path: Path, *, view: str, cash: float) -> None:
    """ACME without revenue, burning 200m a year, valued on price to net cash.

    Its market cap of 5bn is set against its cash; the peers' median is 6.7 times theirs.
    """
    with_notes(store, view)
    store.replace_facts("acme", burning_year(cash=cash))
    with_industry(store, tmp_path, metric="price_cash")
    with_cash_peers(store, 100.0, 150.0, 200.0)


def bought(store: Store, watchlist: Watchlist, day: date) -> None:
    """Record our one buy of ACME, a share on `day`."""
    trade = TradeEntry(id="t", slug="acme", date=day, side="buy", shares=1, price=45)
    store.replace_ledger(Ledger(trades=to_trades([trade], watchlist)))


def test_a_small_bet_scoring_buy_says_start_small(loaded: Store, tmp_path: Path) -> None:
    small_bet(loaded, tmp_path, view="strengthened", cash=2e9)  # 2.5 times its cash: cheap

    row = verdict(loaded)

    assert (row["verdict"], row["action"]) == ("buy", "start small")


def test_a_held_small_bet_with_a_check_passed_since_the_last_buy_says_add_on_proof(
    loaded: Store, tmp_path: Path, watchlist: Watchlist
) -> None:
    small_bet(loaded, tmp_path, view="strengthened", cash=2e9)
    bought(loaded, watchlist, CHECK_JUDGED - timedelta(days=12))

    assert verdict(loaded)["action"] == "add on proof"


def test_a_held_small_bet_without_a_check_passed_since_the_last_buy_holds(
    loaded: Store, tmp_path: Path, watchlist: Watchlist
) -> None:
    small_bet(loaded, tmp_path, view="strengthened", cash=2e9)
    bought(loaded, watchlist, CHECK_JUDGED + timedelta(days=3))

    row = verdict(loaded)

    assert (row["verdict"], row["action"], row["gate"]) == (
        "hold", "hold",
        "a small bet is added to only once a check passes, and none has since the last buy",
    )  # fmt: skip


def test_a_held_small_bet_scoring_sell_says_stop(
    loaded: Store, tmp_path: Path, watchlist: Watchlist
) -> None:
    small_bet(loaded, tmp_path, view="weakened", cash=1e8)  # half a year of cash, 50 times it
    bought(loaded, watchlist, CHECK_JUDGED)

    row = verdict(loaded)

    assert (row["verdict"], row["action"]) == ("sell", "stop")


# ---------------------------------------------------------------- the score
def test_missing_parts_share_out_their_weight(loaded: Store, tmp_path: Path) -> None:
    with_notes(loaded, "strengthened")  # thesis +2.0, weight 0.30
    with_industry(loaded, tmp_path)
    with_peers(loaded, 20.0, 24.444, 30.0)  # peers weight 0.15; strength weight 0.10

    row = verdict(loaded)

    weighted = 0.3 * 2 + 0.15 * QUARTER_BELOW + 0.1 * ACME_STRENGTH
    assert row["score"] == pytest.approx(50 + 25 * weighted / 0.55, abs=0.01)  # 87.6
    assert row["coverage_pct"] == pytest.approx(55.0)
    assert (row["verdict"], row["action"]) == ("buy", "consider buying")
    assert str(row["reasons"]).startswith("Our view is strengthened")  # the part that moves it most


def test_a_weakened_thesis_never_scores_buy(loaded: Store, tmp_path: Path) -> None:
    loaded.replace_facts("acme", strong_record())  # settled: buy from 65
    with_notes(loaded, "weakened")  # thesis -1.0
    with_industry(
        loaded, tmp_path,
        long_term={"level": "strong_tailwind", "summary": "s", "reviewed": "2026-11-28"},
        hype={"level": "washed_out", "summary": "s", "reviewed": "2026-11-28"},
    )  # fmt: skip
    with_peers(loaded, 36.0, 40.0, 50.0)  # 18.3x against 40x: peers +2.0

    row = verdict(loaded)

    # 50 + 25 x (-0.3 + 0.2 x 5/3 quality + 0.3 peers + 0.1 x 1/3 strength + 0.1 + 0.05) / 0.85
    assert float(str(row["score"])) > 65
    assert (row["verdict"], row["gate"]) == ("hold", "a weakened thesis cannot score buy")


def test_an_open_thesis_says_research_first_instead_of_buy(loaded: Store, tmp_path: Path) -> None:
    loaded.replace_facts("acme", strong_record())  # settled: buy from 65
    with_notes(loaded, "open")  # thesis +0.5 (the check that passed)
    with_industry(loaded, tmp_path)
    with_peers(loaded, 36.0, 40.0, 50.0)  # peers +2.0

    row = verdict(loaded)
    (signal,) = loaded.query("SELECT kind, title FROM signals WHERE category = 'score'")

    assert float(str(row["score"])) > 65  # 50 + 25 x (0.15 + 0.2 x 5/3 + 0.3 + 0.1/3) / 0.75
    assert (row["verdict"], row["action"]) == ("hold", "research first")
    assert str(row["gate"]).startswith("an open thesis cannot score buy")
    assert signal["kind"] == "research"
    assert str(signal["title"]).startswith("Score 77 of 100: research first. ")


def test_an_open_thesis_below_buy_is_an_ordinary_hold(loaded: Store, tmp_path: Path) -> None:
    with_notes(loaded, "open")
    with_industry(loaded, tmp_path)
    with_peers(loaded, 15.0, 18.333, 22.0)  # at the median: peers 0

    row = verdict(loaded)

    assert row["score"] == pytest.approx(50 + 25 * (0.15 + 0.1 * ACME_STRENGTH) / 0.55, abs=0.01)
    assert (row["verdict"], row["gate"], row["action"]) == ("hold", None, "not buying now")
    assert loaded.query("SELECT * FROM signals WHERE category = 'score'") == []


def test_a_company_not_profitable_in_each_of_three_years_needs_75_for_buy(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded, "strengthened")
    with_industry(loaded, tmp_path)
    with_peers(loaded, 12.0, 14.667, 16.0)  # peers -1: a score of 72 on one fiscal year

    row = verdict(loaded)

    assert (row["verdict"], row["buy_from"], row["gate"]) == (
        "hold", 75.0,
        "a company without a profit in each of its last three fiscal years needs 75 for buy",
    )  # fmt: skip


def test_a_company_profitable_in_each_of_three_years_needs_65_for_buy(
    loaded: Store, tmp_path: Path
) -> None:
    loaded.replace_facts("acme", settled_record())
    with_notes(loaded, "strengthened")
    with_industry(loaded, tmp_path)
    with_peers(loaded, 12.0, 14.667, 16.0)  # the same score of 72

    row = verdict(loaded)

    assert (row["verdict"], row["buy_from"]) == ("buy", 65.0)


def test_a_low_score_says_sell(loaded: Store, tmp_path: Path) -> None:
    with_notes(loaded, "weakened")
    with_industry(loaded, tmp_path)
    with_peers(loaded, 8.0, 9.0, 10.0)  # 18.3x against 9x: peers -2.0

    row = verdict(loaded)

    assert (row["verdict"], row["action"]) == ("sell", "avoid")


def test_a_holding_hears_its_verdict_as_what_to_do_with_it(
    loaded: Store, tmp_path: Path, watchlist: Watchlist
) -> None:
    with_notes(loaded, "weakened")
    with_industry(loaded, tmp_path)
    with_peers(loaded, 8.0, 9.0, 10.0)
    trade = TradeEntry(id="t", slug="acme", date=date(2026, 10, 26), side="buy", shares=1, price=45)
    loaded.replace_ledger(Ledger(trades=to_trades([trade], watchlist)))

    (signal,) = loaded.query("SELECT kind, title, held FROM signals WHERE category = 'score'")

    assert verdict(loaded)["action"] == "consider selling"
    assert (signal["kind"], signal["held"]) == ("sell", True)
    assert str(signal["title"]).startswith("Score 24 of 100: consider selling. ")


def test_without_a_valuation_part_there_is_no_verdict(loaded: Store) -> None:
    with_notes(loaded, "strengthened")

    row = verdict(loaded)

    assert (row["verdict"], row["action"]) == (None, "no verdict yet")
    assert row["gate"] == "needs the thesis and at least one valuation part"
    assert loaded.query("SELECT * FROM signals WHERE category = 'score'") == []


# ---------------------------------------------------------------- tools
def test_the_scores_tool_ranks_the_companies(loaded: Store, tmp_path: Path) -> None:
    with_scored_company(loaded, tmp_path)

    (ranked,) = scores_of(loaded)

    assert (ranked["slug"], ranked["verdict"]) == ("acme", "buy")


def test_the_scores_tool_lists_companies_with_a_verdict_first(
    loaded: Store, tmp_path: Path
) -> None:
    with_scored_company(loaded, tmp_path)
    with_notes(loaded, "weakened")  # ACME: a verdict, on a lower score
    # euro-co: no notes and no industry, only a long runway, so a high score and no verdict
    year = {"start": date(2025, 1, 1), "end": date(2025, 12, 31)}
    loaded.replace_facts("euro-co", [
        Fact(slug="euro-co", taxonomy="ifrs-full", tag=tag, unit="EUR", period_start=start,
             period_end=year["end"], value=value, form="ESEF", source="esef", source_url="u")
        for tag, value, start in (
            ("ProfitLossFromOperatingActivities", -2e8, year["start"]),
            ("ProfitLoss", -2e8, year["start"]),
            ("CashFlowsFromUsedInOperatingActivities", -1.5e8, year["start"]),
            ("CashAndCashEquivalents", 1e9, None),
        )
    ])  # fmt: skip

    ranked = scores_of(loaded)

    assert [row["slug"] for row in ranked] == ["acme", "euro-co"]
    assert (ranked[0]["verdict"] is not None, ranked[1]["verdict"]) == (True, None)
    assert float(str(ranked[1]["score"])) > float(str(ranked[0]["score"]))


def test_the_score_tool_explains_one_company(loaded: Store, tmp_path: Path) -> None:
    with_scored_company(loaded, tmp_path)

    detail = score_of(loaded, "acme")

    parts_shown = [p["part"] for p in cast("list[Row]", detail["parts"])]
    assert parts_shown == ["thesis", "peers", "strength", "hype"]
    assert [p["symbol"] for p in cast("list[Row]", detail["peers"])] == ["A", "B", "C"]
    assert cast("Row", detail["industry"])["basis"] == "peers"


def test_the_industries_tool_lists_members_peers_and_evidence(
    loaded: Store, tmp_path: Path
) -> None:
    with_scored_company(loaded, tmp_path)

    (industry,) = industries_of(loaded)

    assert (industry["key"], industry["companies"], industry["peers"]) == ("widgets", ["acme"], 3)
    assert cast("list[Row]", industry["evidence"])[0]["claim"] == "Peers up 60%."


def test_the_thesis_tool_carries_the_verdict(loaded: Store, tmp_path: Path) -> None:
    with_scored_company(loaded, tmp_path)

    found = thesis_of(loaded, "acme", TODAY)

    assert cast("Row", found["score"])["verdict"] == "buy"
