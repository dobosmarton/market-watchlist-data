"""Long price history from Yahoo: a close per month and the splits, for multiples over time.

Yahoo's closes are adjusted for every later split, so the whole history is on today's share
basis; the splits say how to bring older share counts onto it (``marts.share_basis``).
Unofficial and for personal use, like the daily prices. Needs the ``yahoo`` extra.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from wl.models import MonthlyClose, PriceHistory, Split
from wl.sources.base import MissingIdentifierError, ProviderError

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import date

    from wl.config import Company
    from wl.models import DateRange

SOURCE = "yahoo"


@dataclass(frozen=True, slots=True)
class Month:
    """A month's close as Yahoo gives it, dated by any day of the month."""

    day: date
    close: float


class YahooHistoryProvider:
    """Monthly closes and splits for a company's Yahoo symbol over the window."""

    name = SOURCE

    def __init__(self, window: DateRange) -> None:
        self._window = window

    def fetch(self, company: Company) -> list[PriceHistory]:
        months, splits = _fetch_monthly(company.listing.yahoo, self._window)
        return [parse_history(company, months, splits, self._window)]


def parse_history(
    company: Company,
    months: Iterable[Month],
    splits: Iterable[tuple[date, float]],
    window: DateRange,
) -> PriceHistory:
    """Build the history from the months and the (day, ratio) splits.

    The month the window ends in is still running, so it is left out; a close that is not a
    positive number (a month without trading) is skipped.
    """
    slug, ccy = company.slug, company.listing.ccy

    closes = tuple(
        MonthlyClose(
            slug=slug, date=_month_end(month.day), close=month.close, ccy=ccy, source=SOURCE
        )
        for month in _finished(months, window)
    )
    in_window = tuple(
        Split(slug=slug, date=day, ratio=ratio, source=SOURCE)
        for day, ratio in splits
        if window.start <= day <= window.end and ratio > 0
    )
    return PriceHistory(slug=slug, closes=closes, splits=in_window)


def _finished(months: Iterable[Month], window: DateRange) -> list[Month]:
    """Drop the month the window ends in (still running) and months without a close."""
    running = (window.end.year, window.end.month)
    return [
        month
        for month in months
        if (month.day.year, month.day.month) != running and month.close > 0
    ]


def _fetch_monthly(symbol: str, window: DateRange) -> tuple[list[Month], list[tuple[date, float]]]:
    """Fetch a symbol's monthly closes and its splits in one request."""
    try:
        import yfinance as yf  # noqa: PLC0415  (optional dependency)
        from yfinance.exceptions import YFException  # noqa: PLC0415
    except ImportError as exc:
        msg = "install the optional extra for price history: uv sync --extra yahoo"
        raise MissingIdentifierError(msg) from exc

    # yfinance is untyped; its pandas objects are read as Any and validated into records.
    ticker: Any = yf.Ticker(symbol)
    try:
        frame: Any = ticker.history(
            start=window.start.isoformat(),
            end=window.end.isoformat(),
            interval="1mo",
            auto_adjust=False,
        )
        splits: Any = ticker.splits
    except (YFException, OSError) as exc:  # OSError: its HTTP client's errors
        msg = f"Yahoo price history for {symbol}: {exc}"
        raise ProviderError(msg) from exc

    months = [Month(day=stamp.date(), close=float(row["Close"])) for stamp, row in frame.iterrows()]
    ratios = [(stamp.date(), float(ratio)) for stamp, ratio in splits.items()]
    return months, ratios


def _month_end(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])
