from __future__ import annotations

import math
from datetime import date
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar

import pandas as pd
import pytest

from wl.models import DateRange, FxRate, MonthlyClose, PriceHistory, Split
from wl.pipeline import HistoryJob, Job, RunReport
from wl.sources.base import ProviderError
from wl.sources.price_history import TradingDay, YahooHistoryProvider, month_ends, parse_history

from .conftest import acme_facts, fiscal_year, make_company

if TYPE_CHECKING:
    from collections.abc import Mapping

    from wl.config import Watchlist
    from wl.store import Row, Store

WINDOW = DateRange(date(2016, 11, 30), date(2026, 11, 28))


def history(*closes: tuple[str, float], splits: tuple[tuple[str, float], ...] = ()) -> PriceHistory:
    return PriceHistory(
        slug="acme",
        closes=tuple(
            MonthlyClose(slug="acme", date=date.fromisoformat(day), close=close, adj_close=close,
                         ccy="USD", source="yahoo")
            for day, close in closes
        ),
        splits=tuple(
            Split(slug="acme", date=date.fromisoformat(day), ratio=ratio, source="yahoo")
            for day, ratio in splits
        ),
    )  # fmt: skip


def series(store: Store, metric: str) -> dict[str, float]:
    rows = store.query(
        "SELECT date, round(value, 3) AS value FROM valuation_history "
        "WHERE slug = 'acme' AND metric = ? AND NOT latest ORDER BY date",
        [metric],
    )
    return {str(row["date"]): float(str(row["value"])) for row in rows}


def own(store: Store, metric: str) -> Row:
    (row,) = store.query("SELECT * FROM own_valuation WHERE slug = 'acme' AND metric = ?", [metric])
    return row


# ---------------------------------------------------------------- the source
def test_a_month_closes_on_its_last_trading_day() -> None:
    last_of_november = TradingDay(date(2026, 11, 30), 21.0, 20.5)  # a Monday
    days = [
        last_of_november,
        TradingDay(date(2026, 11, 27), 20.0, 19.5),
        TradingDay(date(2026, 12, 1), 22.0, 22.0),
        TradingDay(date(2026, 10, 29), 18.0, None),
    ]

    found = month_ends(days)

    assert [day.day for day in found] == [date(2026, 10, 29), date(2026, 11, 30), date(2026, 12, 1)]


class _DailyTicker:
    """Stands in for yfinance's Ticker: daily closes, no splits, quoted in USD."""

    days: ClassVar[tuple[tuple[str, float], ...]] = (
        ("2026-10-29", 18.0), ("2026-10-30", math.nan), ("2026-11-02", 20.0),
    )  # fmt: skip
    history_metadata: ClassVar[Mapping[str, str]] = MappingProxyType({"currency": "USD"})

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self.splits = pd.Series([], index=pd.DatetimeIndex([]), dtype=float)

    def history(self, **_: object) -> pd.DataFrame:
        index = pd.DatetimeIndex([day for day, _ in self.days], tz="America/New_York")
        closes = [close for _, close in self.days]
        return pd.DataFrame({"Close": closes, "Adj Close": closes}, index=index)


def test_the_provider_keeps_each_finished_months_last_daily_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import yfinance  # noqa: PLC0415

    monkeypatch.setattr(yfinance, "Ticker", _DailyTicker)

    (found,) = YahooHistoryProvider(WINDOW).fetch(make_company())

    # 30 Oct has no close, so October closes on the 29th; November is still running
    assert [(c.date, c.close) for c in found.closes] == [(date(2026, 10, 31), 18.0)]


def test_no_prices_from_yahoo_is_a_failure_not_an_empty_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import yfinance  # noqa: PLC0415

    class Empty(_DailyTicker):
        days: ClassVar[tuple[tuple[str, float], ...]] = ()

    monkeypatch.setattr(yfinance, "Ticker", Empty)

    with pytest.raises(ProviderError, match="no prices for ACME"):
        YahooHistoryProvider(WINDOW).fetch(make_company())


def test_history_keeps_finished_months_dated_by_their_last_day() -> None:
    months = [TradingDay(date(2024, 2, 1), 40.0, 42.0), TradingDay(date(2026, 10, 1), 50.0, None),
              TradingDay(date(2026, 11, 1), 55.0, 55.0)]  # fmt: skip
    splits = [(date(2022, 9, 14), 3.0), (date(2010, 1, 4), 2.0)]

    found = parse_history(make_company(), months, splits, WINDOW)

    assert [(c.date, c.close, c.adj_close, c.ccy) for c in found.closes] == [
        (date(2024, 2, 29), 40.0, 42.0, "USD"),
        (date(2026, 10, 31), 50.0, None, "USD"),  # November is still running
    ]
    assert [(s.date, s.ratio) for s in found.splits] == [(date(2022, 9, 14), 3.0)]


def test_a_refresh_replaces_the_whole_history(loaded: Store) -> None:
    loaded.replace_price_history("acme", [history(("2026-08-31", 90.0), ("2026-09-30", 96.0))])
    after_split = history(("2026-08-31", 45.0), splits=(("2026-09-15", 2.0),))

    written = loaded.replace_price_history("acme", [after_split])

    assert written == 2
    assert loaded.query("SELECT date, close FROM raw_prices_monthly") == [
        {"date": date(2026, 8, 31), "close": 45.0}
    ]


def test_deleting_a_company_deletes_its_history(loaded: Store) -> None:
    loaded.replace_price_history(
        "acme", [history(("2026-08-31", 45.0), splits=(("2026-09-15", 2.0),))]
    )

    loaded.delete_company("acme")

    assert loaded.query("SELECT * FROM raw_splits") == []
    assert loaded.query("SELECT * FROM raw_prices_monthly") == []


class _Stub:
    def __init__(self, report: RunReport) -> None:
        self._report = report

    def run(self, watchlist: Watchlist) -> RunReport:  # noqa: ARG002
        return self._report


def test_the_history_job_reports_the_companies_and_counts_the_rates(watchlist: Watchlist) -> None:
    rates = _Stub(RunReport(Job.FX, rows=40, ok=["USD"]))
    closes = _Stub(RunReport(Job.HISTORY, rows=7, ok=["acme"], failed={"euro-co": "no symbol"}))
    peers = _Stub(RunReport(Job.HISTORY, rows=5, ok=["WID.DE"], failed={"BAD": "no currency"}))
    index = _Stub(RunReport(Job.HISTORY, rows=3, ok=["IWDA.AS"]))
    job = HistoryJob(rates=rates, closes=closes, peer_closes=peers, index_closes=index)

    report = job.run(watchlist)

    assert (report.job, report.rows) == (Job.HISTORY, 55)
    assert report.ok == ["acme", "WID.DE", "IWDA.AS"]
    assert report.failed == {"euro-co": "no symbol", "BAD": "no currency"}


# ---------------------------------------------------------------- multiples over time
def test_each_month_uses_the_report_that_was_out_by_then(loaded: Store) -> None:
    # fiscal 2024 (EBITDA 300m, net income 100m, net debt 500m, 100m shares) is known from
    # 31 March 2025; fiscal 2025 doubles EBITDA and is known from 31 March 2026
    loaded.replace_facts("acme", [*acme_facts(), *fiscal_year(2025, ebitda=600e6, shares=100e6)])
    loaded.replace_price_history(
        "acme",
        [history(("2025-02-28", 50.0), ("2025-03-31", 50.0), ("2026-02-28", 60.0),
                 ("2026-03-31", 60.0))],
    )  # fmt: skip

    assert series(loaded, "ev_ebitda") == {
        "2025-03-31": 18.333,  # (50 x 100m + 500m) / 300m
        "2026-02-28": 21.667,  # (60 x 100m + 500m) / 300m: fiscal 2025 is not out yet
        "2026-03-31": 10.833,  # (60 x 100m + 500m) / 600m
    }
    assert series(loaded, "pe") == {"2025-03-31": 50.0, "2026-02-28": 60.0, "2026-03-31": 60.0}
    assert series(loaded, "ev_sales")["2025-03-31"] == 2.75


def test_a_loss_has_no_multiple(loaded: Store) -> None:
    loaded.replace_facts("acme", fiscal_year(2024, ebitda=-50e6, shares=100e6, net_income=-80e6))
    loaded.replace_price_history("acme", [history(("2025-06-30", 50.0))])

    assert series(loaded, "ev_ebitda") == {}
    assert series(loaded, "pe") == {}
    assert series(loaded, "ev_sales") == {"2025-06-30": 2.75}


def test_the_cycle_multiple_averages_up_to_five_years_and_needs_three(loaded: Store) -> None:
    years = [fiscal_year(y, ebitda=e, shares=100e6)
             for y, e in ((2021, 100e6), (2022, 200e6), (2023, 300e6), (2024, 1000e6))]  # fmt: skip
    loaded.replace_facts("acme", [fact for year in years for fact in year])
    loaded.replace_price_history(
        "acme", [history(("2023-06-30", 50.0), ("2024-06-30", 50.0), ("2025-06-30", 50.0))]
    )

    assert series(loaded, "ev_ebitda_cycle") == {
        "2024-06-30": 27.5,   # 5.5bn over the average of 100m, 200m and 300m
        "2025-06-30": 13.75,  # ... and the 1bn peak year, where ev_ebitda alone reads 5.5
    }  # fmt: skip
    assert series(loaded, "ev_ebitda")["2025-06-30"] == 5.5


def test_older_share_counts_are_brought_onto_todays_basis(loaded: Store) -> None:
    # a 2-for-1 split in 2025: fiscal 2025's report restates 2024 (200m), 2023 still says 100m
    years = [fiscal_year(y, ebitda=300e6, shares=s)
             for y, s in ((2022, 98e6), (2023, 100e6), (2024, 200e6), (2025, 204e6))]  # fmt: skip
    loaded.replace_facts("acme", [fact for year in years for fact in year])
    closes = history(("2024-06-30", 25.0), ("2025-06-30", 25.0), splits=(("2025-05-02", 2.0),))
    loaded.replace_price_history("acme", [closes])

    factors = loaded.query("SELECT period_end, basis_factor FROM share_basis ORDER BY period_end")

    assert [row["basis_factor"] for row in factors] == [2.0, 2.0, 1.0, 1.0]
    # both months: 25 x 200m shares on today's basis, although one count was filed as 100m
    assert series(loaded, "pe") == {"2024-06-30": 50.0, "2025-06-30": 50.0}


def test_a_split_the_filings_already_reflect_changes_nothing(loaded: Store) -> None:
    years = [fiscal_year(y, ebitda=300e6, shares=200e6) for y in (2023, 2024)]
    loaded.replace_facts("acme", [fact for year in years for fact in year])
    loaded.replace_price_history(
        "acme", [history(("2025-06-30", 25.0), splits=(("2025-05-02", 2.0),))]
    )

    assert series(loaded, "pe") == {"2025-06-30": 50.0}


def test_a_distribution_is_taken_back_out_of_the_older_prices(loaded: Store) -> None:
    # the source lowered the closes before a spin-off by 1.25; the share count never changed
    loaded.replace_facts("acme", fiscal_year(2023, ebitda=300e6, shares=100e6))
    closes = history(("2024-06-30", 40.0), ("2025-06-30", 50.0), splits=(("2025-01-15", 1.25),))
    loaded.replace_price_history("acme", [closes])

    assert series(loaded, "pe") == {"2024-06-30": 50.0, "2025-06-30": 50.0}
    assert loaded.query("SELECT DISTINCT basis_factor FROM share_basis") == [{"basis_factor": 1.0}]


@pytest.mark.parametrize(
    ("quote", "reporting", "pe"),
    [
        ("NOK", "USD", 5.0),   # 50 NOK at 10 NOK and 1 USD to the euro: 5 USD a share
        ("EUR", "USD", 62.5),  # 50 EUR at 1.25 USD to the euro
        ("USD", "EUR", 40.0),  # 50 USD at 1.25 USD to the euro
    ],
)  # fmt: skip
def test_the_price_is_converted_at_the_rate_of_its_day(
    loaded: Store, quote: str, reporting: str, pe: float
) -> None:
    company = make_company("acme", ccy=quote, reporting_ccy=reporting)
    loaded.sync_companies([company])
    year = [fact.model_copy(update={"unit": fact.unit.replace("USD", reporting)})
            for fact in fiscal_year(2023, ebitda=300e6, shares=100e6)]  # fmt: skip
    loaded.replace_facts("acme", year)
    rates = {"NOK": 10.0, "USD": 1.0} if quote == "NOK" else {"USD": 1.25}
    loaded.upsert_fx([
        FxRate(date=date(2024, 6, 28), base="EUR", quote=ccy, rate=rate, source="t")
        for ccy, rate in rates.items()
    ])  # fmt: skip
    loaded.replace_price_history("acme", [history(("2024-06-30", 50.0))])

    assert series(loaded, "pe") == {"2024-06-30": pe}


# ---------------------------------------------------------------- today against the past
def test_today_is_ranked_against_the_companys_own_past(loaded: Store) -> None:
    # the latest daily close is 50 (27 Oct 2026), on fiscal 2024: a P/E of 50
    months = [(f"2025-{month:02d}-28", close) for month, close in
              ((4, 30.0), (5, 40.0), (6, 50.0), (7, 60.0), (8, 70.0))]  # fmt: skip
    loaded.replace_price_history("acme", [history(*months)])

    ranked = own(loaded, "pe")

    assert (ranked["current"], ranked["as_of"], ranked["months"]) == (50.0, date(2026, 10, 27), 5)
    assert (ranked["percentile"], ranked["median"]) == (60.0, 50.0)
    assert ranked["since"] == date(2025, 4, 28)
    assert (ranked["low"], ranked["high"]) == (pytest.approx(34.0), pytest.approx(66.0))
    assert ranked["fin_period_end"] == date(2024, 12, 31)


def test_without_a_past_there_is_nothing_to_rank_against(loaded: Store) -> None:
    assert loaded.query("SELECT * FROM own_valuation") == []

    (today,) = loaded.query("SELECT metric, value FROM valuation_history WHERE metric = 'pe'")
    assert today == {"metric": "pe", "value": 50.0}  # today's multiple is still there
