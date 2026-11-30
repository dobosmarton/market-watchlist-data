"""A company's raw amounts from Yahoo: market cap, EBITDA, debt, cash, profit, revenue.

Used to compare a company with its industry peers, all on the same source and basis. Only
the amounts are taken: Yahoo's ready-made ratios mix the listing's and the reporting
currency (a stock quoted in NOK that reports in USD gets an EV/EBITDA ten times too high),
so the multiples are worked out in ``marts.listing_multiples`` with ECB rates.
Unofficial and for personal use, like the Yahoo prices. Needs the ``yahoo`` extra.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from wl.models import ListingFigures
from wl.sources.base import MissingIdentifierError, ProviderError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import date

SOURCE = "yahoo"
# Yahoo names a few listings' currency in its minor unit (pence, cents, agorot), but gives
# their market cap in the major unit: GBp shows 2,645 a share and a market cap in pounds
_MAJOR_UNIT = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS"}


def fetch_figures(symbol: str, slug: str | None, today: date) -> ListingFigures:
    """Fetch one symbol's amounts; ``slug`` is the watchlist company it belongs to, if any."""
    try:
        import yfinance as yf  # noqa: PLC0415  (optional dependency)
        from yfinance.exceptions import YFException  # noqa: PLC0415
    except ImportError as exc:
        msg = "install the optional extra for peer figures: uv sync --extra yahoo"
        raise MissingIdentifierError(msg) from exc

    # yfinance is untyped: its info is a plain dict, checked by parse_figures
    ticker: Any = yf.Ticker(symbol)
    try:
        info: object = ticker.info
    except (YFException, OSError) as exc:  # OSError: its HTTP client's errors
        msg = f"Yahoo figures for {symbol}: {exc}"
        raise ProviderError(msg) from exc

    if not isinstance(info, dict):
        msg = f"Yahoo figures for {symbol}: unexpected reply"
        raise ProviderError(msg)
    return parse_figures(symbol, slug, info, today)  # pyright: ignore[reportUnknownArgumentType]


def parse_figures(
    symbol: str, slug: str | None, info: Mapping[str, object], today: date
) -> ListingFigures:
    """Turn yfinance's info dict into figures; an unknown symbol has no market cap."""
    market_cap, ccy = _number(info, "marketCap"), info.get("currency")
    if market_cap is None or market_cap <= 0 or not isinstance(ccy, str):
        msg = f"Yahoo has no market cap for {symbol} (wrong symbol?)"
        raise ProviderError(msg)

    ccy = major_unit(ccy)
    fin_ccy = info.get("financialCurrency")
    name = info.get("shortName") or info.get("longName") or symbol

    return ListingFigures(
        symbol=symbol, slug=slug, name=str(name), as_of=today, ccy=ccy,
        fin_ccy=fin_ccy if isinstance(fin_ccy, str) else ccy, market_cap=market_cap,
        ebitda=_number(info, "ebitda"), debt=_number(info, "totalDebt"),
        cash=_number(info, "totalCash"), net_income=_number(info, "netIncomeToCommon"),
        revenue=_number(info, "totalRevenue"), change_52w=_number(info, "52WeekChange"),
        source=SOURCE,
    )  # fmt: skip


def major_unit(ccy: str) -> str:
    """Name a currency Yahoo gives in its minor unit (GBp, ZAc ...) by its major one."""
    return _MAJOR_UNIT.get(ccy, ccy)


def _number(info: Mapping[str, object], key: str) -> float | None:
    """Read an amount; a flag, a text or Yahoo's NaN for "not known" is none."""
    value = info.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return None if math.isnan(value) else float(value)
