"""Short interest of US listings from Yahoo Finance, through yfinance.

The US exchanges publish the shares sold short twice a month, for a settlement date. Yahoo's
quote summary carries the newest settlement (the shares, their share of the float and the
days to cover them) and the share count of the month before. Other listings have none and
are skipped. Stored per settlement, so the history builds from the first fetch.
Unofficial and for personal use, like the Yahoo prices. Needs the ``yahoo`` extra.
It feeds ``marts.signals`` and the round's data brief, never the decision score.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, cast

from wl.models import ShortInterest
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.yahoo_figures import number

if TYPE_CHECKING:
    from collections.abc import Mapping

    from wl.config import Company

SOURCE = "yahoo"
NOT_PUBLISHED = "no short interest published for this listing"


class YahooShortInterestProvider:
    """The newest settlement's short interest, and the month before's, for a Yahoo symbol."""

    name = SOURCE

    def fetch(self, company: Company) -> list[ShortInterest]:
        try:
            import yfinance as yf  # noqa: PLC0415  (optional dependency)
            from yfinance.exceptions import YFException  # noqa: PLC0415
        except ImportError as exc:
            msg = "install the optional extra for short interest: uv sync --extra yahoo"
            raise MissingIdentifierError(msg) from exc

        symbol = company.listing.yahoo
        # yfinance is untyped: its info is a plain dict, checked by parse_short_interest
        ticker: Any = yf.Ticker(symbol)
        try:
            info: object = ticker.info
        except (YFException, OSError) as exc:  # OSError: its HTTP client's errors
            msg = f"Yahoo short interest for {symbol}: {exc}"
            raise ProviderError(msg) from exc
        if not isinstance(info, dict):
            msg = f"Yahoo short interest for {symbol}: unexpected reply"
            raise ProviderError(msg)
        return parse_short_interest(company.slug, cast("dict[str, object]", info))


def parse_short_interest(slug: str, info: Mapping[str, object]) -> list[ShortInterest]:
    """Read the newest settlement and the month before's, which Yahoo gives as shares alone.

    Yahoo's share of the float is a fraction; ours is a percentage.
    """
    settled, shares = _day(info.get("dateShortInterest")), number(info.get("sharesShort"))
    if settled is None or shares is None:
        raise MissingIdentifierError(NOT_PUBLISHED)
    fraction = number(info.get("shortPercentOfFloat"))
    found = [
        ShortInterest(
            slug=slug, settlement=settled, shares_short=shares,
            pct_float=None if fraction is None else fraction * 100,
            days_to_cover=number(info.get("shortRatio")), source=SOURCE,
        )
    ]  # fmt: skip
    before = _day(info.get("sharesShortPreviousMonthDate"))
    before_shares = number(info.get("sharesShortPriorMonth"))
    if before is not None and before_shares is not None and before < settled:
        found.append(
            ShortInterest(
                slug=slug, settlement=before, shares_short=before_shares, pct_float=None,
                days_to_cover=None, source=SOURCE,
            )
        )  # fmt: skip
    return found


def _day(value: object) -> date | None:
    """Read one of Yahoo's dates: seconds since 1970, midnight UTC of the day."""
    seconds = number(value)
    return None if seconds is None else datetime.fromtimestamp(seconds, UTC).date()
