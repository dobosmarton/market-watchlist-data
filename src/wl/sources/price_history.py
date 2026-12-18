"""Long price history from Yahoo: a close per month and the splits, for multiples over time.

A month's close is its last trading day's, taken from daily bars: just after a month ends,
Yahoo's monthly bar can still close on the day before. Yahoo's closes are adjusted for every
later split, so the whole history is on today's share basis; the splits say how to bring
older share counts onto it (``marts.share_basis``). The adjusted close also counts
dividends, so it measures what holding a share returned: the track record compares a
company with its peers and the benchmark index on it.
The same daily bars give the sector series an industry file names (a commodity future, or a
fund standing in for a price) their daily closes.
Unofficial and for personal use, like the daily prices. Needs the ``yahoo`` extra.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from operator import attrgetter
from typing import TYPE_CHECKING, Any

from wl.models import MarketClose, MonthlyClose, PriceHistory, SeriesClose, Split
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.yahoo_figures import currency, number, price

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import date

    from wl.config import Company
    from wl.models import DateRange, MarketKind

SOURCE = "yahoo"


@dataclass(frozen=True, slots=True)
class TradingDay:
    """A day's close, always a positive number, and its close with dividends, if Yahoo has it."""

    day: date
    close: float
    adj_close: float | None


@dataclass(frozen=True, slots=True)
class Daily:
    """What one Yahoo request returns: the trading days, the splits, the currency."""

    days: list[TradingDay]
    splits: list[tuple[date, float]]
    ccy: str | None


@dataclass(frozen=True, slots=True)
class Monthly:
    """What one Yahoo request returns: each month's last trading day, the splits, the currency."""

    months: list[TradingDay]
    splits: list[tuple[date, float]]
    ccy: str | None


class YahooHistoryProvider:
    """Monthly closes and splits for a company's Yahoo symbol over the window."""

    name = SOURCE

    def __init__(self, window: DateRange) -> None:
        self._window = window

    def fetch(self, company: Company) -> list[PriceHistory]:
        found = _fetch_monthly(company.listing.yahoo, self._window)
        return [parse_history(company, found.months, found.splits, self._window)]


def fetch_market_closes(symbol: str, kind: MarketKind, window: DateRange) -> list[MarketClose]:
    """Fetch a peer's or the index's monthly adjusted closes over the window."""
    found = _fetch_monthly(symbol, window)
    if found.ccy is None:
        msg = f"Yahoo gives no currency for {symbol} (wrong symbol?)"
        raise ProviderError(msg)
    return parse_market_closes(symbol, kind, found.ccy, found.months, window)


def fetch_series_closes(symbol: str, window: DateRange) -> list[SeriesClose]:
    """Fetch a sector series' daily closes over the window."""
    found = _fetch_daily(symbol, window)
    if found.ccy is None:
        msg = f"Yahoo gives no currency for {symbol} (wrong symbol?)"
        raise ProviderError(msg)
    return parse_series_closes(symbol, found.ccy, found.days)


def parse_series_closes(symbol: str, ccy: str, days: Iterable[TradingDay]) -> list[SeriesClose]:
    """Keep each trading day's close, as quoted (without dividends: a price, not a return)."""
    return [
        SeriesClose(symbol=symbol, date=day.day, close=day.close, ccy=ccy, source=SOURCE)
        for day in days
    ]


def parse_history(
    company: Company,
    months: Iterable[TradingDay],
    splits: Iterable[tuple[date, float]],
    window: DateRange,
) -> PriceHistory:
    """Build the history from each month's last trading day and the (day, ratio) splits.

    The month the window ends in is still running, so it is left out.
    """
    slug, ccy = company.slug, company.listing.ccy

    closes = tuple(
        MonthlyClose(
            slug=slug, date=_month_end(month.day), close=month.close,
            adj_close=month.adj_close, ccy=ccy, source=SOURCE,
        )
        for month in _finished(months, window)
    )  # fmt: skip
    in_window = tuple(
        Split(slug=slug, date=day, ratio=ratio, source=SOURCE)
        for day, ratio in splits
        if window.start <= day <= window.end and ratio > 0
    )
    return PriceHistory(slug=slug, closes=closes, splits=in_window)


def parse_market_closes(
    symbol: str, kind: MarketKind, ccy: str, months: Iterable[TradingDay], window: DateRange
) -> list[MarketClose]:
    """Keep the finished months that have an adjusted close."""
    return [
        MarketClose(
            symbol=symbol, kind=kind, date=_month_end(month.day), adj_close=month.adj_close,
            ccy=ccy, source=SOURCE,
        )
        for month in _finished(months, window)
        if month.adj_close is not None and month.adj_close > 0
    ]  # fmt: skip


def month_ends(days: Iterable[TradingDay]) -> list[TradingDay]:
    """Each month's last trading day, oldest month first."""
    in_order = sorted(days, key=attrgetter("day"))
    last_of_month = {(day.day.year, day.day.month): day for day in in_order}  # later days win

    return list(last_of_month.values())


def _finished(months: Iterable[TradingDay], window: DateRange) -> list[TradingDay]:
    """Drop the month the window ends in: it is still running."""
    running = (window.end.year, window.end.month)
    return [month for month in months if (month.day.year, month.day.month) != running]


def _fetch_monthly(symbol: str, window: DateRange) -> Monthly:
    """Fetch a symbol's daily closes, its splits and its currency; keep each month's last."""
    found = _fetch_daily(symbol, window)
    return Monthly(months=month_ends(found.days), splits=found.splits, ccy=found.ccy)


def _fetch_daily(symbol: str, window: DateRange) -> Daily:
    """Fetch a symbol's daily closes, its splits and its currency."""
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
            interval="1d",
            auto_adjust=False,
        )
        splits: Any = ticker.splits
        metadata: object = ticker.history_metadata
    except (YFException, OSError) as exc:  # OSError: its HTTP client's errors
        msg = f"Yahoo price history for {symbol}: {exc}"
        raise ProviderError(msg) from exc

    days = _trading_days(frame)
    if not days:  # writing nothing would replace the history stored before
        msg = f"Yahoo gives no prices for {symbol} (wrong symbol, or a failed request: try again)"
        raise ProviderError(msg)

    ratios = [(stamp.date(), float(ratio)) for stamp, ratio in splits.items()]
    return Daily(days=days, splits=ratios, ccy=currency(metadata, "currency"))


def _trading_days(frame: Any) -> list[TradingDay]:  # noqa: ANN401  (a pandas frame)
    """Read the frame's rows as trading days; a day without a close (NaN from Yahoo) is none."""
    rows = (
        (stamp.date(), price(row.get("Close")), number(row.get("Adj Close")))
        for stamp, row in frame.iterrows()
    )
    return [
        TradingDay(day=day, close=close, adj_close=adj_close)
        for day, close, adj_close in rows
        if close is not None
    ]


def _month_end(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])
