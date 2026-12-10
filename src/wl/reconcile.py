"""Compare a broker's records with ours: its trades, its holdings and its watchlist.

Nothing here knows a broker. Claude reads the broker's records through whatever connector or
export the owner has, passes them in as the generic records below, and gets back what does
not agree. Nothing is changed: what is missing comes back in the shape ``add_trades`` takes,
to be filed once the owner agrees.

An instrument is one of our companies by its ISIN, or else by its ticker (and exchange, when
given). A broker's trade is one of ours by its id, or else by company, side and a trade day
at most a day apart, the closest share count first. So trades typed in by hand before the
broker's records were compared are recognised, and never filed twice.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from wl.models import TradeSide
from wl.sources.trades import TradeEntry, shares_held

if TYPE_CHECKING:
    from collections.abc import Sequence

    from wl.config import Company, Watchlist

SAME_TRADE_DAYS = 1  # a broker's trade day and ours may differ this much (time zone, settlement)
SHARES_TOLERANCE = 1e-6  # brokers round fractional shares; closer than this is the same count
PRICE_TOLERANCE = 1e-4  # relative: a price typed in is rounded to the cent
FEE_TOLERANCE = 0.005  # half a cent


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---------------------------------------------------------------- what a broker reports
class Instrument(_Frozen):
    """A security as a broker names it; give the ISIN when the broker has it."""

    isin: str | None = None
    ticker: str | None = None
    mic: str | None = Field(default=None, description="the exchange's MIC, if the broker gives it")
    name: str | None = None


class BrokerTrade(_Frozen):
    """A buy or sell as the broker records it."""

    id: str = Field(min_length=1, description="the broker's order or trade id")
    instrument: Instrument
    date: dt.date
    side: TradeSide
    shares: float = Field(gt=0)
    price: float = Field(gt=0, description="per share, in ccy")
    fee: float = Field(default=0.0, ge=0, description="in ccy")
    ccy: str = Field(pattern=r"^[A-Za-z]{3}$", description="the currency of price and fee")
    eur_rate: float | None = Field(
        default=None, gt=0, description="units of ccy per EUR, if the broker converted"
    )


class BrokerHolding(_Frozen):
    """What the broker says is held now."""

    instrument: Instrument
    shares: float = Field(ge=0)


# ---------------------------------------------------------------- what does not agree
class Unmatched(_Frozen):
    instrument: Instrument
    reason: str


class UnknownTrade(_Frozen):
    trade: BrokerTrade
    reason: str


class OtherCurrency(_Frozen):
    """Our company, traded in another currency than our listing: another line, not converted."""

    trade: BrokerTrade
    slug: str
    listing_ccy: str


class FieldGap(_Frozen):
    field: str
    ours: float | dt.date | str
    broker: float | dt.date | str


class TradeGap(_Frozen):
    """One trade on both sides that differs in some field; nothing is corrected."""

    id: str
    broker_id: str
    slug: str
    gaps: tuple[FieldGap, ...]


class TradesReport(_Frozen):
    since: dt.date | None  # file trades from this day on are judged
    matched: int
    missing: tuple[TradeEntry, ...]  # ready for add_trades
    differs: tuple[TradeGap, ...]
    only_in_file: tuple[TradeEntry, ...]
    unknown: tuple[UnknownTrade, ...]
    other_currency: tuple[OtherCurrency, ...]


class HoldingGap(_Frozen):
    slug: str
    broker: float
    ours: float  # what trades.yaml adds up to
    with_missing: float  # the same once the missing trades are filed


class HoldingsReport(_Frozen):
    differs: tuple[HoldingGap, ...]
    unknown: tuple[Unmatched, ...]


class Listed(_Frozen):
    slug: str
    name: str
    isin: str | None
    ticker: str
    mic: str


class WatchlistReport(_Frozen):
    not_on_watchlist: tuple[Unmatched, ...]  # in the broker's list, not on ours
    not_in_list: tuple[Listed, ...]  # on our watchlist, not in the broker's list


class Reconciliation(_Frozen):
    trades: TradesReport | None = None
    holdings: HoldingsReport | None = None
    watchlist: WatchlistReport | None = None


# ---------------------------------------------------------------- comparing
def compare(  # noqa: PLR0913  (each record kind is optional)
    watchlist: Watchlist,
    ours: Sequence[TradeEntry],
    *,
    trades: Sequence[BrokerTrade] | None = None,
    holdings: Sequence[BrokerHolding] | None = None,
    instruments: Sequence[Instrument] | None = None,
    since: dt.date | None = None,
) -> Reconciliation:
    """Compare whichever of the broker's records are given with our trades and watchlist."""
    companies = watchlist.companies
    trades_report = None if trades is None else compare_trades(trades, ours, companies, since)
    missing = () if trades_report is None else trades_report.missing
    return Reconciliation(
        trades=trades_report,
        holdings=None if holdings is None else compare_holdings(holdings, ours, missing, companies),
        watchlist=None if instruments is None else compare_watchlist(instruments, companies),
    )


def find(instrument: Instrument, companies: Sequence[Company]) -> Company | str:
    """Return the company an instrument is, or why it is none of them.

    The ticker is tried only against companies without an ISIN, or for an instrument without
    one: a company whose ISIN differs is another security, whatever its ticker.
    """
    isin = instrument.isin.strip().upper() if instrument.isin else None
    if isin:
        by_isin = [company for company in companies if company.isin == isin]
        if len(by_isin) == 1:
            return by_isin[0]
    ticker = instrument.ticker.strip().upper() if instrument.ticker else None
    if ticker is None:
        return f"no company with ISIN {isin}" if isin else "neither an ISIN nor a ticker given"
    mic = instrument.mic.strip().upper() if instrument.mic else None
    by_ticker = [
        company
        for company in companies
        if company.listing.ticker.upper() == ticker
        and (isin is None or company.isin is None)
        and mic in (None, company.listing.mic)
    ]
    if len(by_ticker) == 1:
        return by_ticker[0]
    if by_ticker:
        slugs = ", ".join(company.slug for company in by_ticker)
        return f"ticker {ticker} matches {slugs}; give its ISIN or exchange"
    return f"no company with {f'ISIN {isin} or ' if isin else ''}ticker {ticker}"


def compare_trades(
    broker: Sequence[BrokerTrade],
    ours: Sequence[TradeEntry],
    companies: Sequence[Company],
    since: dt.date | None,
) -> TradesReport:
    """Pair the broker's trades with ours; list what is missing, differs or is left over."""
    currency = {company.slug: company.listing.ccy for company in companies}
    ordered = sorted(broker, key=lambda trade: trade.date)
    left = {entry.id: entry for entry in ours}  # ours not paired yet, in file order
    pairs: list[tuple[TradeEntry, BrokerTrade]] = []
    unpaired: list[tuple[str, BrokerTrade, str]] = []
    unknown: list[UnknownTrade] = []
    other: list[OtherCurrency] = []
    for trade_id, trade in zip(_unique_ids(ordered), ordered, strict=True):
        mine = left.pop(trade_id, None)
        if mine is not None:
            pairs.append((mine, trade))
            continue
        found = find(trade.instrument, companies)
        if isinstance(found, str):
            unknown.append(UnknownTrade(trade=trade, reason=found))
        elif trade.ccy.upper() != found.listing.ccy:
            other.append(OtherCurrency(trade=trade, slug=found.slug, listing_ccy=found.listing.ccy))
        else:
            unpaired.append((trade_id, trade, found.slug))
    missing: list[TradeEntry] = []
    for trade_id, trade, slug in unpaired:
        mine = _closest(trade, slug, list(left.values()))
        if mine is None:
            missing.append(_entry(trade_id, trade, slug))
        else:
            del left[mine.id]
            pairs.append((mine, trade))
    first = since or min((trade.date for trade in broker), default=None)
    differs = (
        TradeGap(id=mine.id, broker_id=trade.id, slug=mine.slug, gaps=gaps)
        for mine, trade in pairs
        if (gaps := _gaps(mine, trade, currency.get(mine.slug)))
    )
    return TradesReport(
        since=first,
        matched=len(pairs),
        missing=tuple(missing),
        differs=tuple(differs),
        only_in_file=() if first is None else tuple(e for e in left.values() if e.date >= first),
        unknown=tuple(unknown),
        other_currency=tuple(other),
    )


def compare_holdings(
    holdings: Sequence[BrokerHolding],
    ours: Sequence[TradeEntry],
    missing: Sequence[TradeEntry],
    companies: Sequence[Company],
) -> HoldingsReport:
    """List each company whose shares at the broker differ from what our trades add up to."""
    broker: dict[str, float] = {}
    unknown: list[Unmatched] = []
    for holding in holdings:
        found = find(holding.instrument, companies)
        if isinstance(found, str):
            unknown.append(Unmatched(instrument=holding.instrument, reason=found))
        else:
            broker[found.slug] = broker.get(found.slug, 0.0) + holding.shares
    held = shares_held(ours)
    after = shares_held([*ours, *missing])
    slugs = sorted({*broker, *held, *after})
    differs = (
        HoldingGap(
            slug=slug,
            broker=broker.get(slug, 0.0),
            ours=held.get(slug, 0.0),
            with_missing=after.get(slug, 0.0),
        )
        for slug in slugs
        if abs(broker.get(slug, 0.0) - after.get(slug, 0.0)) > SHARES_TOLERANCE
    )
    return HoldingsReport(differs=tuple(differs), unknown=tuple(unknown))


def compare_watchlist(
    instruments: Sequence[Instrument], companies: Sequence[Company]
) -> WatchlistReport:
    """List the broker's entries we do not watch, and the companies its list lacks."""
    watched: set[str] = set()
    unmatched: list[Unmatched] = []
    for instrument in instruments:
        found = find(instrument, companies)
        if isinstance(found, str):
            unmatched.append(Unmatched(instrument=instrument, reason=found))
        else:
            watched.add(found.slug)
    lacking = (
        Listed(
            slug=company.slug,
            name=company.name,
            isin=company.isin,
            ticker=company.listing.ticker,
            mic=company.listing.mic,
        )
        for company in companies
        if company.slug not in watched
    )
    return WatchlistReport(not_on_watchlist=tuple(unmatched), not_in_list=tuple(lacking))


def _unique_ids(trades: Sequence[BrokerTrade]) -> list[str]:
    """Give a broker id that repeats (one order filled in parts) a suffix from its second use."""
    seen: dict[str, int] = {}
    ids: list[str] = []
    for trade in trades:
        seen[trade.id] = seen.get(trade.id, 0) + 1
        ids.append(trade.id if seen[trade.id] == 1 else f"{trade.id}-{seen[trade.id]}")
    return ids


def _closest(trade: BrokerTrade, slug: str, ours: Sequence[TradeEntry]) -> TradeEntry | None:
    """Our unpaired trade most like the broker's: same company and side, nearest day and size."""
    options = [
        entry
        for entry in ours
        if entry.slug == slug
        and entry.side == trade.side
        and abs((entry.date - trade.date).days) <= SAME_TRADE_DAYS
    ]
    return min(
        options,
        key=lambda entry: (abs((entry.date - trade.date).days), abs(entry.shares - trade.shares)),
        default=None,
    )


def _entry(trade_id: str, trade: BrokerTrade, slug: str) -> TradeEntry:
    return TradeEntry(
        id=trade_id,
        slug=slug,
        date=trade.date,
        side=trade.side,
        shares=trade.shares,
        price=trade.price,
        fee=trade.fee,
        eur_rate=trade.eur_rate,
    )


def _gaps(mine: TradeEntry, trade: BrokerTrade, listing_ccy: str | None) -> tuple[FieldGap, ...]:
    gaps: list[FieldGap] = []
    if mine.date != trade.date:
        gaps.append(FieldGap(field="date", ours=mine.date, broker=trade.date))
    if mine.side != trade.side:
        gaps.append(FieldGap(field="side", ours=mine.side, broker=trade.side))
    if abs(mine.shares - trade.shares) > SHARES_TOLERANCE:
        gaps.append(FieldGap(field="shares", ours=mine.shares, broker=trade.shares))
    if not math.isclose(mine.price, trade.price, rel_tol=PRICE_TOLERANCE):
        gaps.append(FieldGap(field="price", ours=mine.price, broker=trade.price))
    if abs(mine.fee - trade.fee) > FEE_TOLERANCE:
        gaps.append(FieldGap(field="fee", ours=mine.fee, broker=trade.fee))
    if listing_ccy is not None and trade.ccy.upper() != listing_ccy:
        gaps.append(FieldGap(field="ccy", ours=listing_ccy, broker=trade.ccy.upper()))
    return tuple(gaps)
