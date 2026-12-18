from __future__ import annotations

import calendar
import json
from datetime import date
from types import MappingProxyType
from typing import TYPE_CHECKING

import duckdb
import pytest

from wl.mcp_server import track_record_of
from wl.models import (
    DateRange,
    FxRate,
    MarketClose,
    MarketKind,
    MonthlyClose,
    PriceBar,
    PriceHistory,
)
from wl.pipeline import Job, MarketClosesJob
from wl.sources.base import ProviderError
from wl.sources.price_history import TradingDay, parse_market_closes
from wl.sources.yahoo_figures import currency
from wl.store import Store

from .conftest import (
    burning_year,
    fiscal_year,
    make_company,
    per_year,
    with_industry,
    with_notes,
    year_ends,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from wl.config import Watchlist
    from wl.settings import Settings
    from wl.store import Row

JAN_2025 = date(2025, 1, 31)


# ---------------------------------------------------------------- helpers
def month_ends(start: date, count: int) -> list[date]:
    """List the last day of `count` months, from `start`'s month on."""
    first = start.year * 12 + start.month - 1  # months counted from January of year 0
    years_and_months = [divmod(first + n, 12) for n in range(count)]
    return [month_end(year, month + 1) for year, month in years_and_months]


def month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def with_closes(
    store: Store, slug: str, *closes: float, start: date = JAN_2025, ccy: str = "EUR"
) -> None:
    """Month-end closes (dividends included) for a watchlist company, from `start` on."""
    days = month_ends(start, len(closes))
    monthly = tuple(
        MonthlyClose(slug=slug, date=day, close=close, adj_close=close, ccy=ccy, source="t")
        for day, close in zip(days, closes, strict=True)
    )

    store.replace_price_history(slug, [PriceHistory(slug=slug, closes=monthly, splits=())])


def market(
    symbol: str, kind: MarketKind, *closes: float, start: date = JAN_2025
) -> list[MarketClose]:
    days = month_ends(start, len(closes))
    return [
        MarketClose(symbol=symbol, kind=kind, date=day, adj_close=close, ccy="EUR", source="t")
        for day, close in zip(days, closes, strict=True)
    ]


def with_index(store: Store, *closes: float, start: date = JAN_2025) -> None:
    store.replace_index_closes(market("IWDA.AS", "index", *closes, start=start))


def with_logged(  # noqa: PLR0913
    store: Store,
    slug: str,
    as_of: date,
    score: float,
    verdict: str,
    *,
    ruleset: str | None = None,
    **parts: float,
) -> None:
    """Log a score as a refresh would, with the part scores given (no ruleset: logged before)."""
    store.query(
        "INSERT INTO score_log (as_of, slug, score, verdict, gate, coverage_pct, held, buy_from, "
        "sell_to, logged_at, ruleset) VALUES (?, ?, ?, ?, NULL, 100, FALSE, 65, 35, now(), ?)",
        [as_of, slug, score, verdict, ruleset],
    )

    for part, value in parts.items():
        store.query(
            "INSERT INTO score_part_log VALUES (?, ?, ?, ?, 0.25, NULL, 1, now())",
            [as_of, slug, part, value],
        )


def outcome(store: Store, horizon: int = 3) -> Row:
    (row,) = store.query(
        "SELECT * FROM forward_returns WHERE slug = 'acme' AND month = ? AND horizon = ?",
        [JAN_2025, horizon],
    )
    return row


def logged(store: Store) -> list[Row]:
    return store.query("SELECT as_of, slug, score, verdict FROM score_log ORDER BY as_of")


# ---------------------------------------------------------------- the log
def test_logging_records_every_score_and_its_parts(loaded: Store) -> None:
    with_notes(loaded)

    written = loaded.log_scores()

    (part,) = loaded.query("SELECT weight, scale_version FROM score_part_log WHERE part = 'thesis'")
    assert written == 1  # ACME; euro-co has no research notes, so no score
    assert logged(loaded)[0]["as_of"] == date(2026, 10, 27)  # the scores' price date
    assert (float(str(part["weight"])), part["scale_version"]) == (0.3, 4)


def test_logging_records_the_ruleset_of_each_score(loaded: Store) -> None:
    with_notes(loaded)
    loaded.replace_facts("acme", burning_year())

    loaded.log_scores()

    (row,) = loaded.query("SELECT ruleset FROM score_log")
    assert row["ruleset"] == "pre_revenue"


def test_an_older_store_gets_the_ruleset_column(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True)
    with duckdb.connect(str(settings.db_path)) as con:  # score_log before rulesets
        con.execute(
            "CREATE TABLE score_log (as_of DATE, slug VARCHAR, score DOUBLE, "
            "PRIMARY KEY (as_of, slug))"
        )
        con.execute("INSERT INTO score_log VALUES ('2026-11-30', 'acme', 70.0)")

    with Store.open(settings) as store:
        rows = store.query("SELECT ruleset FROM score_log")

    assert rows == [{"ruleset": None}]  # logged before rulesets: kept as it was


def test_logging_again_the_same_day_replaces_that_day(loaded: Store) -> None:
    with_notes(loaded, "weakened")
    loaded.log_scores()
    with_notes(loaded, "strengthened")

    loaded.log_scores()

    (row,) = logged(loaded)
    (current,) = loaded.query("SELECT score FROM scores")
    assert row["score"] == current["score"]  # the strengthened thesis's


def test_the_quality_strength_and_progress_parts_are_carried_into_the_outcomes(
    loaded: Store,
) -> None:
    with_logged(
        loaded, "acme", date(2025, 1, 20), 70.0, "buy", quality=1.5, strength=-0.5, progress=1.0
    )

    (row,) = loaded.query(
        "SELECT DISTINCT quality, strength, progress FROM score_outcomes WHERE slug = 'acme'"
    )

    assert row == {"quality": 1.5, "strength": -0.5, "progress": 1.0}


def test_a_new_day_is_added_and_the_old_one_kept(loaded: Store) -> None:
    with_notes(loaded)
    loaded.log_scores()
    next_day = PriceBar(
        slug="acme", date=date(2026, 10, 28), open=None, high=None, low=None, close=51.0,
        volume=None, ccy="USD", source="t",
    )  # fmt: skip
    loaded.upsert_prices([next_day])

    loaded.log_scores()

    assert [row["as_of"] for row in logged(loaded)] == [date(2026, 10, 27), date(2026, 10, 28)]


def test_a_company_that_leaves_keeps_its_log(loaded: Store) -> None:
    with_notes(loaded)
    loaded.log_scores()

    loaded.delete_company("acme")

    assert len(logged(loaded)) == 1  # a dropped company's verdicts stay in the record


# ---------------------------------------------------------------- monthly closes of peers and index
def test_market_closes_keep_finished_months_with_an_adjusted_close() -> None:
    window = DateRange(date(2016, 11, 30), date(2026, 11, 28))
    months = [TradingDay(date(2026, 9, 1), 10.0, 9.5), TradingDay(date(2026, 10, 1), 11.0, None),
              TradingDay(date(2026, 11, 1), 12.0, 12.0)]  # fmt: skip

    found = parse_market_closes("WID.DE", "peer", "EUR", months, window)

    assert [(c.date, c.adj_close, c.kind) for c in found] == [(date(2026, 9, 30), 9.5, "peer")]


def test_the_quote_currency_is_read_from_a_mapping_that_is_not_a_dict() -> None:
    metadata = MappingProxyType({"currency": "GBp", "symbol": "SPX.L"})  # as yfinance's own

    assert currency(metadata, "currency") == "GBP"


def test_without_metadata_there_is_no_quote_currency() -> None:
    assert currency(None, "currency") is None


def test_the_market_job_reports_a_failing_symbol_and_goes_on(watchlist: Watchlist) -> None:
    written: dict[str, int] = {}

    def fetch(symbol: str) -> list[MarketClose]:
        if symbol == "BAD":
            msg = "no currency"
            raise ProviderError(msg)
        return market(symbol, "peer", 10.0, 11.0)

    def write(symbol: str, closes: Sequence[MarketClose]) -> int:
        written[symbol] = len(closes)
        return len(closes)

    job = MarketClosesJob(symbols=lambda: ["A", "BAD", "B"], fetch=fetch, write=write)

    report = job.run(watchlist)

    assert (report.job, report.ok, report.rows) == (Job.HISTORY, ["A", "B"], 4)
    assert report.failed == {"BAD": "no currency"}


def test_a_changed_index_replaces_the_old_one(loaded: Store) -> None:
    loaded.replace_index_closes(market("OLD.AS", "index", 10.0))

    loaded.replace_index_closes(market("IWDA.AS", "index", 20.0))

    assert loaded.query("SELECT DISTINCT symbol FROM raw_market_closes") == [{"symbol": "IWDA.AS"}]


# ---------------------------------------------------------------- what followed
def test_a_forward_return_runs_from_one_month_end_to_another(loaded: Store) -> None:
    with_closes(loaded, "acme", 100.0, 102.0, 104.0, 110.0)  # January to April

    assert outcome(loaded)["return_pct"] == pytest.approx(10.0)


def test_a_horizon_that_has_not_passed_has_no_return(loaded: Store) -> None:
    with_closes(loaded, "acme", 100.0, 102.0, 104.0, 110.0)

    found = loaded.query("SELECT * FROM forward_returns WHERE slug = 'acme' AND horizon = 6")

    assert found == []


def test_the_excess_over_peers_uses_their_median_in_their_own_currency(
    loaded: Store, tmp_path: Path
) -> None:
    with_industry(loaded, tmp_path)  # peers A, B and C
    with_closes(loaded, "acme", 100.0, 100.0, 100.0, 110.0)
    for symbol, end in (("A", 100.0), ("B", 105.0), ("C", 120.0)):
        loaded.replace_peer_closes(symbol, market(symbol, "peer", 100.0, 100.0, 100.0, end))

    row = outcome(loaded)

    assert (row["peers_return_pct"], row["peers_used"]) == (pytest.approx(5.0), 3)
    assert row["excess_peers_pct"] == pytest.approx(5.0)


def test_with_fewer_than_three_peers_there_is_no_peer_excess(loaded: Store, tmp_path: Path) -> None:
    with_industry(loaded, tmp_path)
    with_closes(loaded, "acme", 100.0, 100.0, 100.0, 110.0)
    for symbol in ("A", "B"):
        loaded.replace_peer_closes(symbol, market(symbol, "peer", 100.0, 100.0, 100.0, 104.0))

    row = outcome(loaded)

    assert (row["peers_used"], row["excess_peers_pct"]) == (2, None)


def test_the_excess_over_the_index_is_in_euros(loaded: Store) -> None:
    # ACME rises 10% in USD while the dollar falls from 1.0 to 1.1 to the euro: flat in EUR
    loaded.upsert_fx([
        FxRate(date=date(2025, 1, 31), base="EUR", quote="USD", rate=1.0, source="t"),
        FxRate(date=date(2025, 4, 30), base="EUR", quote="USD", rate=1.1, source="t"),
    ])  # fmt: skip
    with_closes(loaded, "acme", 100.0, 100.0, 100.0, 110.0, ccy="USD")
    with_index(loaded, 100.0, 101.0, 102.0, 104.0)

    row = outcome(loaded)

    assert (row["return_pct"], row["return_eur_pct"]) == (pytest.approx(10.0), pytest.approx(0.0))
    assert row["excess_index_pct"] == pytest.approx(-4.0)


# ---------------------------------------------------------------- how the logged scores did
def test_a_month_counts_once_with_its_last_score(loaded: Store) -> None:
    with_logged(loaded, "acme", date(2025, 1, 10), 40.0, "hold")
    with_logged(loaded, "acme", date(2025, 1, 20), 70.0, "buy")

    rows = loaded.query("SELECT DISTINCT month, score FROM score_outcomes WHERE slug = 'acme'")

    assert rows == [{"month": JAN_2025, "score": 70.0}]


def test_the_ruleset_and_the_cash_burners_parts_are_carried_into_the_outcomes(
    loaded: Store,
) -> None:
    with_logged(loaded, "acme", date(2024, 12, 20), 60.0, "hold", thesis=1.0)  # before rulesets
    with_logged(
        loaded, "acme", date(2025, 1, 20), 70.0, "buy",
        ruleset="cash_burning", funding=-1.5, dilution=-2.0,
    )  # fmt: skip

    rows = loaded.query(
        "SELECT DISTINCT month, ruleset, funding, dilution FROM score_outcomes "
        "WHERE slug = 'acme' ORDER BY month"
    )

    assert rows == [
        {"month": date(2024, 12, 31), "ruleset": "established", "funding": None, "dilution": None},
        {"month": JAN_2025, "ruleset": "cash_burning", "funding": -1.5, "dilution": -2.0},
    ]


@pytest.mark.parametrize(
    ("ruleset", "bet"),
    [(None, "position"), ("established", "position"), ("emerging", "small bet"),
     ("pre_revenue", "small bet"), ("cash_burning", "small bet"), ("early_stage", "small bet")],
)  # fmt: skip
def test_each_outcome_says_how_its_company_was_held(
    loaded: Store, ruleset: str | None, bet: str
) -> None:
    with_logged(loaded, "acme", date(2025, 1, 20), 70.0, "buy", ruleset=ruleset)

    rows = loaded.query("SELECT DISTINCT bet FROM score_outcomes WHERE slug = 'acme'")

    assert rows == [{"bet": bet}]


def test_every_ruleset_says_how_its_companies_are_held(loaded: Store) -> None:
    unheld = loaded.query(
        "SELECT DISTINCT ruleset FROM score_weights "
        "WHERE ruleset NOT IN (SELECT ruleset FROM rulesets)"
    )

    assert unheld == []


def test_an_outcome_waits_for_its_horizon(loaded: Store) -> None:
    with_logged(loaded, "acme", date(2025, 1, 20), 70.0, "buy")
    with_closes(loaded, "acme", 100.0, 102.0, 104.0, 110.0)

    rows = loaded.query(
        "SELECT horizon, due, return_pct FROM score_outcomes WHERE slug = 'acme' ORDER BY horizon"
    )

    assert [(r["horizon"], r["due"]) for r in rows] == [
        (3, date(2025, 4, 30)), (6, date(2025, 7, 31)), (12, date(2026, 1, 31)),
        (24, date(2027, 1, 31)), (36, date(2028, 1, 31)),
    ]  # fmt: skip
    assert [r["horizon"] for r in rows if r["return_pct"] is not None] == [3]  # passed so far


def test_a_buy_that_beat_the_index_counts_as_a_hit(loaded: Store) -> None:
    with_logged(loaded, "acme", date(2025, 1, 20), 70.0, "buy")
    with_closes(loaded, "acme", 100.0, 102.0, 104.0, 110.0)
    with_index(loaded, 100.0, 101.0, 102.0, 104.0)

    (row,) = loaded.query(
        "SELECT * FROM track_record WHERE horizon = 3 AND verdict = 'buy' AND benchmark = 'index'"
    )

    assert (row["bet"], row["observations"], row["hit_pct"]) == ("position", 1, 100.0)
    assert row["avg_excess_pct"] == pytest.approx(6.0)
    assert row["meaningful"] is False  # one month is far from twelve


def test_small_bets_are_measured_by_their_gain_together_and_their_worst_loss(
    loaded: Store,
) -> None:
    with_index(loaded, 100.0, 100.0, 100.0, 100.0)
    for slug, end in (("a", 160.0), ("b", 70.0), ("c", 90.0)):  # one pays for the other two
        with_logged(loaded, slug, date(2025, 1, 20), 70.0, "buy", ruleset="emerging")
        with_closes(loaded, slug, 100.0, 100.0, 100.0, end)

    (row,) = loaded.query("SELECT * FROM track_record WHERE horizon = 3 AND benchmark = 'index'")

    # one in three won, which says little: no hit rate
    assert (row["bet"], row["hit_pct"], row["avg_return_pct"], row["worst_return_pct"]) == (
        "small bet", None, pytest.approx(20 / 3), pytest.approx(-30.0),
    )  # fmt: skip


def test_a_part_that_ranks_the_returns_gets_a_positive_correlation(loaded: Store) -> None:
    with_index(loaded, 100.0, 100.0, 100.0, 100.0)
    for slug, part, end in (("a", 2.0, 130.0), ("b", 0.0, 110.0), ("c", -2.0, 90.0)):
        with_logged(loaded, slug, date(2025, 1, 20), 50.0, "hold", history=part)
        with_closes(loaded, slug, 100.0, 100.0, 100.0, end)

    (row,) = loaded.query(
        "SELECT * FROM part_record WHERE source = 'logged' AND horizon = 3 AND part = 'history' "
        "AND benchmark = 'index'"
    )

    assert (row["mean_ic"], row["months"]) == (pytest.approx(1.0), 1)
    assert (row["high_avg_excess_pct"], row["low_avg_excess_pct"]) == (
        pytest.approx(30.0), pytest.approx(-10.0),
    )  # fmt: skip


def test_parts_logged_on_different_scales_are_measured_apart(loaded: Store) -> None:
    with_index(loaded, 100.0, 100.0, 100.0, 100.0)
    for slug, part, end in (("a", 2.0, 130.0), ("b", 0.0, 110.0), ("c", -2.0, 90.0)):
        with_logged(loaded, slug, date(2025, 1, 20), 50.0, "hold", history=part)
        with_closes(loaded, slug, 100.0, 100.0, 100.0, end)
    loaded.query("UPDATE score_part_log SET scale_version = 2 WHERE slug = 'c'")

    rows = loaded.query(
        "SELECT scale_version, high_n + mid_n + low_n AS observations FROM part_record "
        "WHERE source = 'logged' AND horizon = 3 AND part = 'history' AND benchmark = 'index' "
        "ORDER BY scale_version"
    )

    assert [(r["scale_version"], r["observations"]) for r in rows] == [(1, 2), (2, 1)]


# ---------------------------------------------------------------- the own-history backtest
def with_rising_history(store: Store) -> None:
    """Four fiscal years and 40 month-ends from April 2022, each dearer than all before."""
    years = [fiscal_year(y, ebitda=300e6, shares=100e6) for y in (2021, 2022, 2023, 2024)]
    store.replace_facts("acme", [fact for year in years for fact in year])
    with_closes(store, "acme", *[30.0 + n for n in range(40)], start=date(2022, 4, 30))


def test_the_backtest_ranks_each_month_against_earlier_months_only(loaded: Store) -> None:
    with_rising_history(loaded)

    rows = loaded.query(
        "SELECT DISTINCT month, months_before, percentile, part_score FROM history_backtest "
        "ORDER BY month"
    )

    # later, dearer months would pull the percentile down if they counted
    assert rows[0]["months_before"] == 36
    assert {(r["percentile"], r["part_score"]) for r in rows} == {(100.0, -2.0)}


def test_the_backtest_measures_what_followed(loaded: Store) -> None:
    with_rising_history(loaded)

    (row,) = loaded.query(
        "SELECT return_pct FROM history_backtest WHERE month = '2025-04-30' AND horizon = 3"
    )

    assert row["return_pct"] == pytest.approx((69 / 66 - 1) * 100)


# ---------------------------------------------------------------- the measured parts' backtest
def test_the_measured_parts_grade_each_fiscal_year_and_mark_todays(loaded: Store) -> None:
    with_rising_history(loaded)

    rows = loaded.query(
        "SELECT period_end, current FROM measured_parts WHERE slug = 'acme' "
        "AND part = 'strength' ORDER BY period_end NULLS LAST"
    )

    years = [(date(year, 12, 31), False) for year in (2021, 2022, 2023, 2024)]
    assert [(r["period_end"], r["current"]) for r in rows] == [*years, (None, True)]


def test_a_month_is_graded_on_the_latest_annual_report_out_by_then(loaded: Store) -> None:
    with_rising_history(loaded)  # fiscal 2023's report is out 90 days after its end

    rows = loaded.query(
        "SELECT month, period_end FROM measured_backtest WHERE part = 'strength' "
        "AND horizon = 3 AND month IN ('2024-02-29', '2024-03-31') ORDER BY month"
    )

    assert [(r["month"], r["period_end"]) for r in rows] == [
        (date(2024, 2, 29), date(2022, 12, 31)), (date(2024, 3, 31), date(2023, 12, 31)),
    ]  # fmt: skip


def test_only_the_parts_a_company_is_scored_on_are_tried(loaded: Store) -> None:
    with_rising_history(loaded)  # established: dilution and progress graded, not scored

    graded = loaded.query("SELECT DISTINCT part FROM measured_parts ORDER BY part")
    tried = loaded.query("SELECT DISTINCT part FROM measured_backtest")

    assert ([r["part"] for r in graded], [r["part"] for r in tried]) == (
        ["dilution", "progress", "strength"], ["strength"],
    )  # fmt: skip


def test_a_pre_revenue_companys_progress_is_not_tried_on_its_figures(loaded: Store) -> None:
    with_notes(loaded)  # its progress part is the record of its checks
    loaded.replace_facts("acme", [  # two fiscal years without revenue, the burn halving
        *per_year("NetIncomeLoss", [-2e8, -1e8]),
        *per_year("NetCashProvidedByUsedInOperatingActivities", [-2e8, -1e8]),
        *per_year("PaymentsToAcquirePropertyPlantAndEquipment", [1e7, 1e7]),
        *year_ends("CashAndCashEquivalentsAtCarryingValue", [5e8, 4e8]),
    ])  # fmt: skip
    with_closes(loaded, "acme", *[10.0] * 8)

    graded = loaded.query("SELECT 1 FROM measured_parts WHERE part = 'progress'")
    tried = loaded.query("SELECT 1 FROM measured_backtest WHERE part = 'progress'")

    assert (len(graded), len(tried)) == (1, 0)  # fiscal 2024's, today's too


def test_the_part_record_reads_both_backtests_and_their_composite(loaded: Store) -> None:
    with_rising_history(loaded)
    with_index(loaded, *[100.0] * 40, start=date(2022, 4, 30))

    rows = loaded.query(
        "SELECT DISTINCT part FROM part_record WHERE source = 'backtest' ORDER BY part"
    )

    assert [r["part"] for r in rows] == ["composite", "history", "strength"]


# ---------------------------------------------------------------- the composite backtest
APR_2025 = date(2025, 4, 30)  # the rising history's first month with 36 months before it


def tried_in(store: Store, month: date) -> dict[str, float]:
    """Map each part ACME's backtests try in a month to its score, at the 3-month horizon."""
    rows = store.query(
        "SELECT 'history' AS part, part_score FROM history_backtest "
        "WHERE slug = 'acme' AND month = ? AND horizon = 3 "
        "UNION ALL SELECT part, part_score FROM measured_backtest "
        "WHERE slug = 'acme' AND month = ? AND horizon = 3",
        [month, month],
    )
    return {str(r["part"]): float(str(r["part_score"])) for r in rows}


def composite_in(store: Store, month: date) -> object:
    (row,) = store.query(
        "SELECT part_score FROM composite_backtest "
        "WHERE slug = 'acme' AND month = ? AND horizon = 3",
        [month],
    )
    return row["part_score"]


def test_the_composite_is_the_average_of_the_parts_tried_on_the_rulesets_weights(
    loaded: Store,
) -> None:
    with_rising_history(loaded)
    loaded.sync_companies([make_company().model_copy(update={"strategy": "emerging"})])
    parts = tried_in(loaded, APR_2025)  # emerging: progress weighs 0.20, dilution 0.10

    assert composite_in(loaded, APR_2025) == pytest.approx(
        (0.20 * parts["progress"] + 0.10 * parts["dilution"]) / 0.30
    )


def test_a_month_with_only_one_part_tried_has_no_composite(loaded: Store) -> None:
    with_rising_history(loaded)  # strength from 2022 on, the own history from April 2025

    strength = loaded.query(
        "SELECT 1 FROM measured_backtest WHERE month = '2025-03-31' AND horizon = 3"
    )
    composite = loaded.query(
        "SELECT 1 FROM composite_backtest WHERE month = '2025-03-31' AND horizon = 3"
    )

    assert (len(strength), len(composite)) == (1, 0)


def test_the_weights_of_the_parts_not_tried_are_shared_among_the_rest(loaded: Store) -> None:
    with_rising_history(loaded)  # established, without a quality part, a view, peers or readings
    parts = tried_in(loaded, APR_2025)

    # history's 0.15 and strength's 0.10 carry the whole weight between them
    assert composite_in(loaded, APR_2025) == pytest.approx(
        0.6 * parts["history"] + 0.4 * parts["strength"]
    )


def with_tried_history(store: Store, slug: str, *, ebitda: float, end: float) -> None:
    """Give `slug` ACME's rising history on the EBITDA given, then a close of `end` by July 2025.

    Its 37 month-ends from April 2022 are each dearer than all before, up to 66 in April 2025.
    """
    years = [fiscal_year(y, ebitda=ebitda, shares=100e6) for y in (2021, 2022, 2023, 2024)]
    facts = [fact.model_copy(update={"slug": slug}) for year in years for fact in year]
    store.replace_facts(slug, facts)
    rising = [30.0 + n for n in range(37)]
    with_closes(store, slug, *rising, 66.0, 66.0, end, start=date(2022, 4, 30))
    store.upsert_prices([
        PriceBar(slug=slug, date=date(2026, 10, 27), open=None, high=None, low=None, close=end,
                 volume=None, ccy="USD", source="t")
    ])  # fmt: skip


def test_the_composite_is_measured_beside_the_parts_tried(loaded: Store) -> None:
    loaded.sync_companies([make_company(slug) for slug in ("a", "b", "c")])
    with_index(loaded, *[100.0] * 40, start=date(2022, 4, 30))
    # the same own history; the more EBITDA, the safer the balance sheet and the higher the rise
    for slug, ebitda, end in (("a", 1000e6, 80.0), ("b", 300e6, 70.0), ("c", 200e6, 60.0)):
        with_tried_history(loaded, slug, ebitda=ebitda, end=end)

    (row,) = loaded.query(
        "SELECT mean_ic, months FROM part_record WHERE source = 'backtest' "
        "AND part = 'composite' AND horizon = 3 AND benchmark = 'index'"
    )

    assert (row["mean_ic"], row["months"]) == (pytest.approx(1.0), 1)


# ---------------------------------------------------------------- what followed a moved view
def with_review(store: Store, day: date, change: str) -> None:
    """File a research review of ACME's thesis on `day`, as a research round does."""
    store.query(
        "INSERT INTO raw_reviews (slug, date, change, note, fetched_at) "
        "VALUES ('acme', ?, ?, 'a note', now())",
        [day, change],
    )


def with_a_beat(store: Store) -> None:
    """ACME up 10% from January to April 2025 while the index rose 4%."""
    with_closes(store, "acme", 100.0, 102.0, 104.0, 110.0)
    with_index(store, 100.0, 101.0, 102.0, 104.0)


def views_over_three_months(store: Store) -> list[Row]:
    return store.query("SELECT * FROM view_record WHERE horizon = 3 AND benchmark = 'index'")


@pytest.mark.parametrize(
    ("change", "hit_pct"),
    [("strengthened", 100.0), ("weakened", 0.0), ("mixed", None)],
    ids=["a strengthened view then a beat is a hit", "a weakened view then a beat is a miss",
         "a mixed view has no hit rate"],
)  # fmt: skip
def test_a_review_that_moved_the_view_is_judged_by_what_followed(
    loaded: Store, change: str, hit_pct: float | None
) -> None:
    with_review(loaded, date(2025, 1, 15), change)
    with_a_beat(loaded)

    (row,) = views_over_three_months(loaded)

    assert (row["change"], row["hit_pct"]) == (change, hit_pct)


def test_two_reviews_in_a_month_count_once_with_the_later(loaded: Store) -> None:
    with_review(loaded, date(2025, 1, 5), "weakened")
    with_review(loaded, date(2025, 1, 25), "strengthened")
    with_a_beat(loaded)

    rows = views_over_three_months(loaded)

    assert [(r["change"], r["reviews"]) for r in rows] == [("strengthened", 1)]


def test_a_review_that_left_the_view_where_it_was_is_no_observation(loaded: Store) -> None:
    with_review(loaded, date(2025, 1, 5), "first review")
    with_review(loaded, date(2025, 1, 25), "unchanged")
    with_a_beat(loaded)

    assert views_over_three_months(loaded) == []


def test_a_horizon_not_yet_passed_gives_no_view_row(loaded: Store) -> None:
    with_review(loaded, date(2025, 1, 15), "strengthened")
    with_a_beat(loaded)  # three months of what followed, not six

    rows = loaded.query("SELECT 1 FROM view_record WHERE horizon = 6")

    assert rows == []


# ---------------------------------------------------------------- the tool
def test_the_track_record_tool_reports_the_log_and_the_caveats(loaded: Store) -> None:
    with_notes(loaded)
    loaded.log_scores()

    found = track_record_of(loaded)

    log = found["logged"]
    assert isinstance(log, dict)
    assert (log["days"], log["months"], log["next_outcome_due"]) == (1, 1, "2027-01-31")
    assert found["backtest"] == []
    assert "12 months" in str(found["caveats"])


def test_the_track_record_tool_reports_what_followed_each_moved_view_as_text(
    loaded: Store,
) -> None:
    with_review(loaded, date(2025, 1, 15), "strengthened")
    with_a_beat(loaded)

    found = json.loads(json.dumps(track_record_of(loaded)))  # plain values only, so usable as text

    assert [(v["horizon"], v["change"], v["benchmark"], v["hit_pct"]) for v in found["views"]] == [
        (3, "strengthened", "index", 100.0)
    ]
