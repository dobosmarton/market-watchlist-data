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
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from wl.models import TradeSide
from wl.sources.trades import TradeEntry, shares_held

if TYPE_CHECKING:
    from wl.config import Company, Watchlist

SAME_TRADE_DAYS = 1  # a broker's trade day and ours may differ this much (time zone, settlement)
SHARES_TOLERANCE = 1e-6  # brokers round fractional shares; closer than this is the same count
PRICE_TOLERANCE = 1e-4  # relative: a price typed in is rounded to the cent
FEE_TOLERANCE = 0.005  # half a cent

# identifiers and currencies compare in capitals, without the spaces a copy may bring along
type Code = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=1)]
type TradeField = Literal["date", "side", "shares", "price", "fee", "ccy"]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---------------------------------------------------------------- what a broker reports
class Instrument(_Frozen):
    """A security as a broker names it; give the ISIN when the broker has it."""

    isin: Code | None = None
    ticker: Code | None = None
    mic: Code | None = Field(default=None, description="the exchange's MIC, if the broker gives it")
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
    ccy: Code = Field(pattern=r"^[A-Za-z]{3}$", description="the currency of price and fee")
    eur_rate: float | None = Field(
        default=None, gt=0, description="units of ccy per EUR, if the broker converted"
    )


class BrokerHolding(_Frozen):
    """What the broker says is held now."""

    instrument: Instrument
    shares: float = Field(ge=0)


class BrokerRecords(_Frozen):
    """Whichever of a broker's records are to be compared; a kind left out is not compared."""

    trades: Sequence[BrokerTrade] | None = None
    holdings: Sequence[BrokerHolding] | None = None
    watchlist: Sequence[Instrument] | None = None
    since: dt.date | None = None  # judge our trades from this day on; else the broker's first


# ---------------------------------------------------------------- what does not agree
class UnknownInstrument(_Frozen):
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
    field: TradeField
    ours: float | dt.date | str
    broker: float | dt.date | str


class TradeGap(_Frozen):
    """One trade on both sides that differs in some field; nothing is corrected."""

    id: str
    broker_id: str
    slug: str
    gaps: tuple[FieldGap, ...]


class TradesReport(_Frozen):
    since: dt.date | None  # our trades from this day on are judged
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
    unknown: tuple[UnknownInstrument, ...]


class WatchedCompany(_Frozen):
    slug: str
    name: str
    isin: str | None
    ticker: str
    mic: str


class WatchlistReport(_Frozen):
    not_on_watchlist: tuple[UnknownInstrument, ...]  # in the broker's list, not on ours
    not_in_list: tuple[WatchedCompany, ...]  # on our watchlist, not in the broker's list


class Reconciliation(_Frozen):
    trades: TradesReport | None = None
    holdings: HoldingsReport | None = None
    watchlist: WatchlistReport | None = None


@dataclass(frozen=True, slots=True)
class Unfound:
    """Why an instrument is none of our companies."""

    reason: str


# ---------------------------------------------------------------- comparing
def compare(
    watchlist: Watchlist, ours: Sequence[TradeEntry], records: BrokerRecords
) -> Reconciliation:
    """Compare whichever of the broker's records are given with our trades and watchlist."""
    companies = watchlist.companies
    trades = records.trades
    report = None if trades is None else compare_trades(trades, ours, companies, records.since)
    missing = () if report is None else report.missing
    holdings = records.holdings
    instruments = records.watchlist
    return Reconciliation(
        trades=report,
        holdings=None if holdings is None else compare_holdings(holdings, ours, missing, companies),
        watchlist=None if instruments is None else compare_watchlist(instruments, companies),
    )


def company_of(instrument: Instrument, companies: Sequence[Company]) -> Company | Unfound:
    """Return the company an instrument is, or why it is none of them.

    The ticker is tried only against companies without an ISIN, or for an instrument without
    one: a company whose ISIN differs is another security, whatever its ticker.
    """
    isin, ticker, mic = instrument.isin, instrument.ticker, instrument.mic
    if isin is not None:
        by_isin = [company for company in companies if company.isin == isin]
        if len(by_isin) == 1:
            return by_isin[0]
    if ticker is None:
        return Unfound(f"no company with ISIN {isin}" if isin else "no ISIN and no ticker given")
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
        return Unfound(f"ticker {ticker} matches {slugs}; give its ISIN or exchange")
    looked_for = f"ISIN {isin} or ticker {ticker}" if isin else f"ticker {ticker}"
    return Unfound(f"no company with {looked_for}")


def compare_trades(
    broker: Sequence[BrokerTrade],
    ours: Sequence[TradeEntry],
    companies: Sequence[Company],
    since: dt.date | None,
) -> TradesReport:
    """Pair the broker's trades with ours; list what is missing, differs or is left over.

    Pairing by id comes first for every trade, so a trade filed under the broker's id is
    never taken by another trade that only looks like it.
    """
    ordered = sorted(broker, key=lambda trade: trade.date)
    left = {entry.id: entry for entry in ours}  # ours not paired yet, in file order
    pairs: list[tuple[TradeEntry, BrokerTrade]] = []
    ours_to_find: list[tuple[str, BrokerTrade, str]] = []  # (id to file under, trade, slug)
    unknown: list[UnknownTrade] = []
    other: list[OtherCurrency] = []
    for trade_id, trade in zip(_unique_ids(ordered), ordered, strict=True):
        if trade_id in left:
            pairs.append((left.pop(trade_id), trade))
            continue
        match _ours_or_why_not(trade, companies):
            case UnknownTrade() as stranger:
                unknown.append(stranger)
            case OtherCurrency() as other_line:
                other.append(other_line)
            case slug:
                ours_to_find.append((trade_id, trade, slug))
    missing: list[TradeEntry] = []
    for trade_id, trade, slug in ours_to_find:
        mine = _closest(trade, slug, list(left.values()))
        if mine is None:
            missing.append(_entry(trade_id, trade, slug))
        else:
            pairs.append((left.pop(mine.id), trade))
    first = since or min((trade.date for trade in broker), default=None)
    currency = {company.slug: company.listing.ccy for company in companies}
    gaps = [_trade_gap(mine, trade, currency.get(mine.slug)) for mine, trade in pairs]
    return TradesReport(
        since=first,
        matched=len(pairs),
        missing=tuple(missing),
        differs=tuple(gap for gap in gaps if gap is not None),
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
    unknown: list[UnknownInstrument] = []
    for holding in holdings:
        match company_of(holding.instrument, companies):
            case Unfound(reason):
                unknown.append(UnknownInstrument(instrument=holding.instrument, reason=reason))
            case company:
                broker[company.slug] = broker.get(company.slug, 0.0) + holding.shares
    held = shares_held(ours)
    after = shares_held([*ours, *missing])
    differs = (
        HoldingGap(
            slug=slug,
            broker=broker.get(slug, 0.0),
            ours=held.get(slug, 0.0),
            with_missing=after.get(slug, 0.0),
        )
        for slug in sorted({*broker, *held, *after})
        if abs(broker.get(slug, 0.0) - after.get(slug, 0.0)) > SHARES_TOLERANCE
    )
    return HoldingsReport(differs=tuple(differs), unknown=tuple(unknown))


def compare_watchlist(
    instruments: Sequence[Instrument], companies: Sequence[Company]
) -> WatchlistReport:
    """List the broker's entries we do not watch, and the companies its list lacks."""
    watched: set[str] = set()
    unknown: list[UnknownInstrument] = []
    for instrument in instruments:
        match company_of(instrument, companies):
            case Unfound(reason):
                unknown.append(UnknownInstrument(instrument=instrument, reason=reason))
            case company:
                watched.add(company.slug)
    lacking = (_watched(company) for company in companies if company.slug not in watched)
    return WatchlistReport(not_on_watchlist=tuple(unknown), not_in_list=tuple(lacking))


def _unique_ids(trades: Sequence[BrokerTrade]) -> list[str]:
    """Give a broker id that repeats (one order filled in parts) a suffix from its second use."""
    seen: dict[str, int] = {}
    ids: list[str] = []
    for trade in trades:
        seen[trade.id] = seen.get(trade.id, 0) + 1
        ids.append(trade.id if seen[trade.id] == 1 else f"{trade.id}-{seen[trade.id]}")
    return ids


def _ours_or_why_not(
    trade: BrokerTrade, companies: Sequence[Company]
) -> str | UnknownTrade | OtherCurrency:
    """Return the slug of the company a trade is in, or why it is not ours to file."""
    match company_of(trade.instrument, companies):
        case Unfound(reason):
            return UnknownTrade(trade=trade, reason=reason)
        case company if trade.ccy != company.listing.ccy:
            return OtherCurrency(trade=trade, slug=company.slug, listing_ccy=company.listing.ccy)
        case company:
            return company.slug


def _closest(trade: BrokerTrade, slug: str, ours: Sequence[TradeEntry]) -> TradeEntry | None:
    """Our unpaired trade most like the broker's: same company and side, nearest day and size."""
    options = [
        entry
        for entry in ours
        if entry.slug == slug
        and entry.side == trade.side
        and abs((entry.date - trade.date).days) <= SAME_TRADE_DAYS
    ]
    if not options:
        return None
    return min(
        options,
        key=lambda entry: (abs((entry.date - trade.date).days), abs(entry.shares - trade.shares)),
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


def _trade_gap(mine: TradeEntry, trade: BrokerTrade, listing_ccy: str | None) -> TradeGap | None:
    """Return how a paired trade differs between the two sides, or None when it agrees."""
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
    if listing_ccy is not None and trade.ccy != listing_ccy:
        gaps.append(FieldGap(field="ccy", ours=listing_ccy, broker=trade.ccy))
    if not gaps:
        return None
    return TradeGap(id=mine.id, broker_id=trade.id, slug=mine.slug, gaps=tuple(gaps))


def _watched(company: Company) -> WatchedCompany:
    return WatchedCompany(
        slug=company.slug,
        name=company.name,
        isin=company.isin,
        ticker=company.listing.ticker,
        mic=company.listing.mic,
    )
