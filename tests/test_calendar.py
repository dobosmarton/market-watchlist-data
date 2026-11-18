from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

import pytest

from wl.mcp_server import SignalFilter, signals_of
from wl.models import CalendarEvent
from wl.sources import yahoo_calendar
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.yahoo_calendar import YahooCalendarProvider, parse_calendar

from .conftest import make_company

if TYPE_CHECKING:
    from wl.config import Watchlist
    from wl.store import Store

TODAY = date(2026, 11, 18)


def yahoo_event(day: date, kind: str = "results", title: str = "Results") -> CalendarEvent:
    return CalendarEvent.model_validate({
        "slug": "acme", "source": "yahoo", "kind": kind, "date": day, "title": title,
        "confirmed": False, "url": None,
    })  # fmt: skip


@pytest.fixture
def listed(store: Store, watchlist: Watchlist) -> Store:
    store.sync_companies(watchlist.companies)
    return store


# ---------------------------------------------------------------- parsing
def test_a_results_day_and_dividend_dates_become_events() -> None:
    events = parse_calendar("acme", "ACME", {
        "Earnings Date": [date(2027, 1, 6)],
        "Ex-Dividend Date": date(2026, 11, 16),
        "Dividend Date": datetime(2026, 11, 25, tzinfo=UTC),
        "Earnings Average": 0.89,  # estimates are left out
    })  # fmt: skip
    assert [(e.kind, e.date, e.title) for e in events] == [
        ("results", date(2027, 1, 6), "Results (date from Yahoo Finance)"),
        ("ex_dividend", date(2026, 11, 16), "Ex-dividend date (date from Yahoo Finance)"),
        ("dividend", date(2026, 11, 25), "Dividend paid (date from Yahoo Finance)"),
    ]
    assert {(e.source, e.confirmed, e.url) for e in events} == {
        ("yahoo", False, "https://finance.yahoo.com/quote/ACME/")
    }


def test_a_results_range_is_one_event_on_its_first_day() -> None:
    (event,) = parse_calendar(
        "acme", "ACME", {"Earnings Date": [date(2027, 2, 8), date(2027, 2, 4)]}
    )
    assert (event.date, event.title) == (
        date(2027, 2, 4),
        "Results expected between 4 Feb 2027 and 8 Feb 2027 (date from Yahoo Finance)",
    )


@pytest.mark.parametrize("calendar", [{}, {"Earnings Date": []}, {"Ex-Dividend Date": None}])
def test_no_dates_no_events(calendar: dict[object, object]) -> None:
    assert parse_calendar("acme", "ACME", calendar) == []


def test_a_value_that_is_not_a_date_is_an_error() -> None:
    with pytest.raises(ProviderError, match="'soon' is not a date"):
        parse_calendar("acme", "ACME", {"Earnings Date": ["soon"]})


# ---------------------------------------------------------------- provider
class _Ticker:
    calendar: object = {"Earnings Date": [date(2026, 11, 19)]}

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol


def test_the_provider_asks_yahoo_by_the_yahoo_symbol(monkeypatch: pytest.MonkeyPatch) -> None:
    import yfinance  # noqa: PLC0415

    monkeypatch.setattr(yfinance, "Ticker", _Ticker)
    (event,) = YahooCalendarProvider().fetch(make_company())
    assert (event.slug, event.date, event.url) == (
        "acme", date(2026, 11, 19), "https://finance.yahoo.com/quote/ACME/",
    )  # fmt: skip


def test_the_provider_reports_yahoo_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    import yfinance  # noqa: PLC0415
    from yfinance.exceptions import YFRateLimitError  # noqa: PLC0415

    class Limited:
        def __init__(self, symbol: str) -> None:
            self.symbol = symbol

        @property
        def calendar(self) -> object:
            raise YFRateLimitError

    monkeypatch.setattr(yfinance, "Ticker", Limited)
    with pytest.raises(ProviderError, match="Yahoo calendar for ACME"):
        YahooCalendarProvider().fetch(make_company())


def test_the_provider_rejects_a_calendar_that_is_not_a_dict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import yfinance  # noqa: PLC0415

    class Odd(_Ticker):
        calendar: object = ["not", "a", "dict"]

    monkeypatch.setattr(yfinance, "Ticker", Odd)
    with pytest.raises(ProviderError, match="unexpected"):
        YahooCalendarProvider().fetch(make_company())


def test_without_yfinance_every_company_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "yfinance", None)  # makes the import fail
    with pytest.raises(MissingIdentifierError, match="--extra yahoo"):
        YahooCalendarProvider().fetch(make_company())


# ---------------------------------------------------------------- storage and signals
def test_past_dates_stay_and_upcoming_ones_are_replaced(listed: Store) -> None:
    listed.replace_upcoming_calendar(
        "acme", "yahoo", [yahoo_event(date(2026, 11, 5)), yahoo_event(date(2027, 2, 4))], TODAY
    )
    listed.replace_upcoming_calendar("acme", "yahoo", [yahoo_event(date(2027, 2, 11))], TODAY)
    dates = [r["date"] for r in listed.query("SELECT date FROM calendar ORDER BY date")]
    assert dates == [date(2026, 11, 5), date(2027, 2, 11)]  # the moved estimate left nothing


def test_deleting_a_company_drops_its_dates(listed: Store) -> None:
    listed.replace_upcoming_calendar("acme", "yahoo", [yahoo_event(date(2027, 2, 4))], TODAY)
    listed.delete_company("acme")
    assert listed.query("SELECT * FROM raw_calendar") == []


def test_signals_show_dates_within_the_window_either_side(listed: Store) -> None:
    days = [date(2026, 10, 1), date(2026, 11, 5), date(2026, 12, 4), date(2027, 2, 4)]
    listed.replace_upcoming_calendar(
        "acme", yahoo_calendar.SOURCE, [yahoo_event(day) for day in days], date(2026, 1, 1)
    )
    shown = signals_of(listed, SignalFilter(category="calendar"), TODAY)
    assert [(r["date"], r["kind"], r["category"]) for r in shown] == [
        ("2026-12-04", "results", "calendar"),
        ("2026-11-05", "results", "calendar"),
    ]
    further = signals_of(listed, SignalFilter(category="calendar", days=60, ahead=90), TODAY)
    assert [r["date"] for r in further] == ["2027-02-04", "2026-12-04", "2026-11-05", "2026-10-01"]
