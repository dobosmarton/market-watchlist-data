from __future__ import annotations

import math
import sys
from datetime import date, timedelta
from typing import TYPE_CHECKING, ClassVar

import httpx
import pandas as pd
import pytest

from wl.config import Watchlist
from wl.mcp_server import SignalFilter, signals_of
from wl.models import CalendarEvent, Consensus, Estimate, Surprise
from wl.pipeline import Job, RunReport, build_jobs
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.yahoo_estimates import YahooEstimatesProvider, parse_consensus

from .conftest import make_company, with_industry

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from wl.settings import Settings
    from wl.store import Row, Store

TODAY = date(2026, 11, 19)
QUARTER_END = date(2026, 9, 30)

# Yahoo's frames for ACME, as yfinance gives them: periods down, fields across
EPS: Mapping[object, Mapping[object, object]] = {
    "0q": {"avg": 1.1, "low": 1.0, "high": 1.2, "yearAgoEps": 1.0, "numberOfAnalysts": 12,
           "growth": 0.1, "currency": "USD"},
    "0y": {"avg": 4.4, "low": 4.0, "high": 4.8, "yearAgoEps": 4.0, "numberOfAnalysts": 20,
           "growth": 0.1, "currency": "USD"},
}  # fmt: skip
REVENUE: Mapping[object, Mapping[object, object]] = {
    "0y": {"avg": 2_200_000_000, "low": 2_100_000_000, "high": 2_300_000_000,
           "numberOfAnalysts": 18, "yearAgoRevenue": 2_000_000_000, "growth": 0.1,
           "currency": "USD"},
}  # fmt: skip
HISTORY: Mapping[object, Mapping[object, object]] = {
    pd.Timestamp(QUARTER_END): {"epsActual": 1.05, "epsEstimate": 1.0, "epsDifference": 0.05,
                                "surprisePercent": 0.05},
}  # fmt: skip


def parsed(
    eps: Mapping[object, Mapping[object, object]] = EPS,
    revenue: Mapping[object, Mapping[object, object]] = REVENUE,
    history: Mapping[object, Mapping[object, object]] = HISTORY,
) -> Consensus:
    return parse_consensus("acme", TODAY, eps, revenue, history)


# ---------------------------------------------------------------- parsing
def test_the_two_estimate_frames_become_one_record_per_measure_and_period() -> None:
    assert [
        (e.measure, e.period, e.avg, e.low, e.high, e.analysts, e.year_ago, e.ccy, e.as_of)
        for e in parsed().estimates
    ] == [
        ("eps", "0q", 1.1, 1.0, 1.2, 12, 1.0, "USD", TODAY),
        ("eps", "0y", 4.4, 4.0, 4.8, 20, 4.0, "USD", TODAY),
        ("revenue", "0y", 2.2e9, 2.1e9, 2.3e9, 18, 2e9, "USD", TODAY),
    ]


def test_a_reported_quarter_becomes_a_surprise_in_percent() -> None:
    assert [
        (s.period_end, s.eps_actual, s.eps_estimate, s.surprise_pct) for s in parsed().surprises
    ] == [(QUARTER_END, 1.05, 1.0, 5.0)]


@pytest.mark.parametrize(
    "eps",
    [
        {"0y": {**EPS["0y"], "avg": math.nan}},
        {"-1y": EPS["0y"]},
    ],
    ids=["no average", "a period we do not read"],
)
def test_a_row_without_an_estimate_we_read_is_left_out(
    eps: Mapping[object, Mapping[object, object]],
) -> None:
    assert [(e.measure, e.period) for e in parsed(eps=eps).estimates] == [("revenue", "0y")]


def test_a_quarter_not_reported_yet_gives_no_surprise() -> None:
    history: Mapping[object, Mapping[object, object]] = {
        pd.Timestamp(QUARTER_END): {"epsActual": math.nan, "epsEstimate": 1.0}
    }
    assert parsed(history=history).surprises == ()


def test_a_quarter_that_is_not_a_date_is_an_error() -> None:
    with pytest.raises(ProviderError, match="'Q3' is not a date"):
        parsed(history={"Q3": HISTORY[pd.Timestamp(QUARTER_END)]})


def test_a_listing_without_estimates_or_surprises_is_skipped() -> None:
    with pytest.raises(MissingIdentifierError, match=r"^Yahoo has no estimates$"):
        parsed(eps={}, revenue={}, history={})


# ---------------------------------------------------------------- provider
def _frame(rows: Mapping[object, Mapping[object, object]]) -> pd.DataFrame:
    """Build a frame as yfinance does: a label per row, a dtype per column."""
    return pd.DataFrame([dict(fields) for fields in rows.values()], index=pd.Index(list(rows)))


class _Ticker:
    """Stands in for yfinance's Ticker, with ACME's frames."""

    eps: ClassVar[Mapping[object, Mapping[object, object]]] = EPS
    history: ClassVar[Mapping[object, Mapping[object, object]]] = HISTORY

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol

    @property
    def earnings_estimate(self) -> pd.DataFrame:
        return _frame(self.eps)

    @property
    def revenue_estimate(self) -> pd.DataFrame:
        return _frame(REVENUE)

    @property
    def earnings_history(self) -> pd.DataFrame:
        return _frame(self.history)


class _Empty(_Ticker):
    """What yfinance gives for a fund or an unknown symbol: empty frames."""

    @property
    def earnings_estimate(self) -> pd.DataFrame:
        return pd.DataFrame()

    @property
    def revenue_estimate(self) -> pd.DataFrame:
        return pd.DataFrame()

    @property
    def earnings_history(self) -> pd.DataFrame:
        return pd.DataFrame()


class _Limited(_Ticker):
    @property
    def earnings_estimate(self) -> pd.DataFrame:
        from yfinance.exceptions import YFRateLimitError  # noqa: PLC0415

        raise YFRateLimitError


def _fetch_with(monkeypatch: pytest.MonkeyPatch, ticker: type[_Ticker]) -> list[Consensus]:
    import yfinance  # noqa: PLC0415

    monkeypatch.setattr(yfinance, "Ticker", ticker)
    return YahooEstimatesProvider(TODAY).fetch(make_company())


def test_the_provider_reads_yfinances_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _fetch_with(monkeypatch, _Ticker) == [parsed()]


def test_the_provider_reports_yahoo_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ProviderError, match="Yahoo estimates for ACME"):
        _fetch_with(monkeypatch, _Limited)


def test_without_yfinance_every_company_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "yfinance", None)  # makes the import fail
    with pytest.raises(MissingIdentifierError, match="--extra yahoo"):
        YahooEstimatesProvider(TODAY).fetch(make_company())


def estimates_report(
    store: Store, settings: Settings, monkeypatch: pytest.MonkeyPatch, ticker: type[_Ticker]
) -> RunReport:
    import yfinance  # noqa: PLC0415

    monkeypatch.setattr(yfinance, "Ticker", ticker)
    with httpx.Client() as client:
        job = build_jobs(store, client, settings)[Job.ESTIMATES]
        return job.run(Watchlist(companies=(make_company("acme"),)))


def test_the_job_stores_a_companys_estimates_and_surprises(
    listed: Store, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = estimates_report(listed, settings, monkeypatch, _Ticker)
    assert (report.ok, report.rows) == (["acme"], 4)


def test_the_job_skips_a_listing_with_empty_frames(
    listed: Store, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = estimates_report(listed, settings, monkeypatch, _Empty)
    assert report.skipped == {"acme": "Yahoo has no estimates"}


# ---------------------------------------------------------------- storage
def estimate(  # noqa: PLR0913
    as_of: date,
    avg: float,
    *,
    measure: str = "revenue",
    period: str = "0y",
    year_ago: float | None = 2e9,
    analysts: int = 18,
) -> Estimate:
    return Estimate.model_validate({
        "slug": "acme", "as_of": as_of, "measure": measure, "period": period, "avg": avg,
        "low": None, "high": None, "analysts": analysts, "year_ago": year_ago, "ccy": "USD",
        "source": "yahoo",
    })  # fmt: skip


def surprise(surprise_pct: float, period_end: date = QUARTER_END) -> Surprise:
    estimate_eps = 1.0
    return Surprise(
        slug="acme", period_end=period_end, eps_actual=estimate_eps * (1 + surprise_pct / 100),
        eps_estimate=estimate_eps, surprise_pct=surprise_pct, source="yahoo",
    )  # fmt: skip


def store_estimates(store: Store, *estimates: Estimate) -> Store:
    store.write_consensus([Consensus(slug="acme", estimates=estimates, surprises=())])
    return store


def store_surprises(store: Store, *surprises: Surprise) -> Store:
    store.write_consensus([Consensus(slug="acme", estimates=(), surprises=surprises)])
    return store


def test_a_second_days_snapshot_is_kept_beside_the_first(listed: Store) -> None:
    store_estimates(listed, estimate(TODAY - timedelta(days=1), 2.1e9))
    store_estimates(listed, estimate(TODAY, 2.2e9))
    rows = listed.query("SELECT as_of, avg FROM raw_estimates ORDER BY as_of")
    assert [(r["as_of"], r["avg"]) for r in rows] == [
        (TODAY - timedelta(days=1), 2.1e9), (TODAY, 2.2e9),
    ]  # fmt: skip


def test_fetching_again_the_same_day_replaces_that_days_snapshot(listed: Store) -> None:
    store_estimates(listed, estimate(TODAY, 2.1e9))
    store_estimates(listed, estimate(TODAY, 2.2e9))
    assert listed.query("SELECT avg FROM raw_estimates") == [{"avg": 2.2e9}]


def test_a_quarters_surprise_is_stored_once(listed: Store) -> None:
    store_surprises(listed, surprise(4.0))
    store_surprises(listed, surprise(6.0))
    assert listed.query("SELECT surprise_pct FROM raw_surprises") == [{"surprise_pct": 6.0}]


def test_deleting_a_company_drops_its_estimates_and_surprises(listed: Store) -> None:
    listed.write_consensus([parsed()])
    listed.delete_company("acme")
    left = listed.query(
        "SELECT (SELECT count(*) FROM raw_estimates) + (SELECT count(*) FROM raw_surprises) AS n"
    )
    assert left == [{"n": 0}]


# ---------------------------------------------------------------- the revision
def latest(store: Store, measure: str = "revenue", period: str = "0y") -> Row:
    (row,) = store.query(
        "SELECT as_of, avg, revision_since, revision_pct FROM estimates "
        "WHERE slug = 'acme' AND measure = ? AND period = ?",
        [measure, period],
    )
    return row


def test_the_revision_is_against_the_newest_snapshot_a_month_older(listed: Store) -> None:
    store_estimates(
        listed,
        estimate(TODAY - timedelta(days=45), 2.0e9),
        estimate(TODAY - timedelta(days=30), 2.1e9),  # the newest a month older
        estimate(TODAY - timedelta(days=10), 2.4e9),  # too recent to compare with
        estimate(TODAY, 2.31e9),
    )
    row = latest(listed)
    assert (row["as_of"], row["revision_since"], row["revision_pct"]) == (
        TODAY, TODAY - timedelta(days=30), pytest.approx(10.0),
    )  # fmt: skip


def test_no_revision_without_a_snapshot_a_month_older(listed: Store) -> None:
    store_estimates(listed, estimate(TODAY - timedelta(days=29), 2.0e9), estimate(TODAY, 2.2e9))
    assert latest(listed)["revision_pct"] is None


def test_no_revision_across_a_period_roll(listed: Store) -> None:
    # a month ago "this fiscal year" was the year before: its year-ago figure was older
    store_estimates(
        listed,
        estimate(TODAY - timedelta(days=30), 2.0e9, year_ago=1.8e9),
        estimate(TODAY, 2.2e9, year_ago=2.0e9),
    )
    assert (latest(listed)["revision_since"], latest(listed)["revision_pct"]) == (None, None)


def test_next_years_estimate_is_compared_while_this_year_has_not_rolled(listed: Store) -> None:
    # next year's year-ago figure is that day's estimate for this year, so it moves with it
    month_ago = TODAY - timedelta(days=30)
    store_estimates(
        listed,
        estimate(month_ago, 2.1e9),
        estimate(month_ago, 2.4e9, period="+1y", year_ago=2.1e9),
        estimate(TODAY, 2.2e9),
        estimate(TODAY, 2.52e9, period="+1y", year_ago=2.2e9),
    )
    assert latest(listed, period="+1y")["revision_pct"] == pytest.approx(5.0)


def test_the_latest_snapshot_drops_a_period_yahoo_no_longer_gives(listed: Store) -> None:
    store_estimates(
        listed,
        estimate(TODAY - timedelta(days=1), 1.1, measure="eps", period="0q"),
        estimate(TODAY, 2.2e9),
    )
    periods = listed.query("SELECT measure, period FROM estimates WHERE slug = 'acme'")
    assert periods == [{"measure": "revenue", "period": "0y"}]


# ---------------------------------------------------------------- signals
def estimate_signals(store: Store) -> list[tuple[object, ...]]:
    rows = store.query(
        "SELECT kind, date, title, standing FROM signals "
        "WHERE slug = 'acme' AND category = 'estimates' ORDER BY date, kind"
    )
    return [tuple(row.values()) for row in rows]


def results_day(day: date) -> CalendarEvent:
    return CalendarEvent(
        slug="acme", source="yahoo", kind="results", date=day, title="Results", confirmed=False,
        url=None,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("surprise_pct", "kinds"),
    [(5.0, ["results_beat"]), (-5.0, ["results_miss"]), (4.9, []), (-4.9, [])],
    ids=["5% above", "5% below", "4.9% above", "4.9% below"],
)
def test_results_beat_or_miss_from_a_five_percent_surprise(
    listed: Store, surprise_pct: float, kinds: list[str]
) -> None:
    store_surprises(listed, surprise(surprise_pct))
    assert [kind for kind, *_ in estimate_signals(listed)] == kinds


def test_a_beat_is_dated_by_the_results_day_nearest_after_the_quarter(listed: Store) -> None:
    days = [date(2026, 7, 30), date(2026, 10, 29), date(2026, 11, 12), date(2027, 1, 28)]
    listed.replace_upcoming_calendar("acme", "yahoo", [results_day(d) for d in days], TODAY)
    store_surprises(listed, surprise(5.0))
    assert estimate_signals(listed) == [(
        "results_beat", date(2026, 10, 29),
        "Earnings per share of 1.05 in the quarter to 30 Sep 2026, 5.0% above the estimate of 1.00",
        False,
    )]  # fmt: skip


def test_a_results_day_long_after_the_quarter_is_the_next_ones(listed: Store) -> None:
    # the quarter's own results day is missing; the next one, 121 days on, is not it: the
    # signal keeps the quarter's end
    march = date(2026, 3, 31)
    listed.replace_upcoming_calendar("acme", "yahoo", [results_day(date(2026, 7, 30))], TODAY)
    store_surprises(listed, surprise(-6.0, period_end=march))
    assert [(kind, day) for kind, day, *_ in estimate_signals(listed)] == [("results_miss", march)]


@pytest.mark.parametrize(
    ("now", "analysts", "kinds"),
    [
        (2.1e9, 3, ["estimates_raised"]),
        (1.9e9, 3, ["estimates_cut"]),
        (2.098e9, 3, []),
        (1.902e9, 3, []),
        (2.1e9, 2, []),
    ],
    ids=["+5%", "-5%", "+4.9%", "-4.9%", "two analysts"],
)
def test_this_years_estimate_revised_by_five_percent_stands_as_a_signal(
    listed: Store, now: float, analysts: int, kinds: list[str]
) -> None:
    store_estimates(
        listed,
        estimate(TODAY - timedelta(days=30), 2.0e9),
        estimate(TODAY, now, analysts=analysts),
    )
    assert [kind for kind, *_ in estimate_signals(listed)] == kinds


def test_a_revision_signal_says_what_moved_since_when(listed: Store) -> None:
    store_estimates(
        listed,
        estimate(TODAY - timedelta(days=30), 4.4, measure="eps", year_ago=4.0),
        estimate(TODAY, 4.0, measure="eps", year_ago=4.0, analysts=20),
    )
    assert estimate_signals(listed) == [(
        "estimates_cut", TODAY,
        "EPS estimate for this fiscal year cut 9.1% since 20 Oct 2026, to 4.00 USD (20 analysts)",
        True,
    )]  # fmt: skip


def test_a_revenue_revision_signal_gives_the_amount_in_billions(listed: Store) -> None:
    store_estimates(listed, estimate(TODAY - timedelta(days=30), 2.0e9), estimate(TODAY, 2.2e9))
    assert [title for _, _, title, _ in estimate_signals(listed)] == [
        (
            "Revenue estimate for this fiscal year raised 10.0% since 20 Oct 2026, to 2.20bn "
            "USD (18 analysts)"
        )
    ]


def test_the_signals_tool_lists_the_estimates_category(listed: Store) -> None:
    listed.replace_upcoming_calendar("acme", "yahoo", [results_day(date(2026, 10, 29))], TODAY)
    store_surprises(listed, surprise(8.0))
    shown = signals_of(listed, SignalFilter(category="estimates"), date(2026, 11, 5))
    assert [(r["kind"], r["category"]) for r in shown] == [("results_beat", "estimates")]


# ---------------------------------------------------------------- the decision score
def test_estimates_and_surprises_never_reach_the_decision_score(
    loaded: Store, tmp_path: Path
) -> None:
    with_industry(loaded, tmp_path)
    scores = (
        "SELECT s.slug, s.score, s.verdict, p.part, p.score AS points, p.reason "
        "FROM scores AS s JOIN score_parts AS p USING (slug) ORDER BY s.slug, p.part"
    )
    before = loaded.query(scores)
    store_estimates(loaded, estimate(TODAY - timedelta(days=30), 2.0e9), estimate(TODAY, 1.5e9))
    store_surprises(loaded, surprise(-30.0))
    assert (len(estimate_signals(loaded)), loaded.query(scores)) == (2, before)
