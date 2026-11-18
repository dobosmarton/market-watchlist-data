"""Results and dividend dates from Yahoo Finance's calendar, through yfinance.

Unofficial, like the Yahoo prices: it can break when Yahoo changes. Its dates are estimates
until a company confirms them, so every row is unconfirmed. Once a company has reported,
Yahoo keeps that day as the results date until it learns the next one, which makes the past
rows a record of when each company reported.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any, cast

from wl.models import CalendarEvent
from wl.sources.base import MissingIdentifierError, ProviderError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from wl.config import Company
    from wl.models import EventKind

SOURCE = "yahoo"
_NAMED_BY_YAHOO = " (date from Yahoo Finance)"
_SINGLE_DATES: tuple[tuple[str, EventKind, str], ...] = (
    ("Ex-Dividend Date", "ex_dividend", "Ex-dividend date"),
    ("Dividend Date", "dividend", "Dividend paid"),
)


class YahooCalendarProvider:
    """Needs the `yahoo` extra; without it every company is skipped with the same reason."""

    name = SOURCE

    def fetch(self, company: Company) -> list[CalendarEvent]:
        try:
            import yfinance as yf  # noqa: PLC0415  (optional dependency)
            from yfinance.exceptions import YFException  # noqa: PLC0415
        except ImportError as exc:
            msg = "install the optional extra for the calendar: uv sync --extra yahoo"
            raise MissingIdentifierError(msg) from exc

        # yfinance is untyped: its calendar is a plain dict, checked by parse_calendar
        ticker: Any = yf.Ticker(company.listing.yahoo)
        try:
            calendar: object = ticker.calendar
        except (YFException, OSError) as exc:  # OSError: its HTTP client's errors
            msg = f"Yahoo calendar for {company.listing.yahoo}: {exc}"
            raise ProviderError(msg) from exc
        if not isinstance(calendar, dict):
            msg = f"Yahoo calendar for {company.listing.yahoo}: unexpected {type(calendar)}"
            raise ProviderError(msg)
        fields = cast("dict[object, object]", calendar)
        return parse_calendar(company.slug, company.listing.yahoo, fields)


def parse_calendar(
    slug: str, symbol: str, calendar: Mapping[object, object]
) -> list[CalendarEvent]:
    """Turn yfinance's calendar dict into events; an unknown symbol gives an empty dict."""
    url = f"https://finance.yahoo.com/quote/{symbol}/"
    events: list[CalendarEvent] = []

    def add(kind: EventKind, day: date, title: str) -> None:
        events.append(
            CalendarEvent(
                slug=slug, source=SOURCE, kind=kind, date=day, title=title + _NAMED_BY_YAHOO,
                confirmed=False, url=url,
            )
        )  # fmt: skip

    results = _dates(calendar.get("Earnings Date"), symbol)
    if len(results) == 1:
        add("results", results[0], "Results")
    elif results:
        first, last = min(results), max(results)
        add("results", first, f"Results expected between {_day(first)} and {_day(last)}")
    for key, kind, title in _SINGLE_DATES:
        for day in _dates(calendar.get(key), symbol):
            add(kind, day, title)
    return events


def _dates(value: object, symbol: str) -> list[date]:
    """Read a calendar value as dates: Yahoo gives a date, a list of them, or nothing."""
    values: list[object] = list(value) if isinstance(value, list) else [value]  # pyright: ignore[reportUnknownArgumentType]
    days: list[date] = []
    for item in values:
        if item is None:
            continue
        if isinstance(item, datetime):
            days.append(item.date())
        elif isinstance(item, date):
            days.append(item)
        else:
            msg = f"Yahoo calendar for {symbol}: {item!r} is not a date"
            raise ProviderError(msg)
    return days


def _day(day: date) -> str:
    return f"{day.day} {day:%b %Y}"
