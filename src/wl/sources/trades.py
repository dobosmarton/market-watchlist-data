"""Our own share trades: one YAML file listing every buy and sell, oldest first.

The file is ``trades.yaml`` (gitignored); ``trades.example.yaml`` shows the format. Positions
are never typed in: they are what the trades add up to, worked out in ``marts.trades`` and
``marts.positions``. The file may also state the capital meant for the watchlist, which the
size limits of small bets are shares of (``marts.size_limits``).
"""

from __future__ import annotations

import datetime as dt
from itertools import pairwise
from typing import TYPE_CHECKING, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from wl.models import Capital, Ledger, Trade, TradeSide
from wl.sources.base import MissingIdentifierError, ProviderError

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence
    from pathlib import Path

    from wl.config import Watchlist

SHARE_ROUNDING = 1e-9  # a share count closer to zero than this is rounding, not a holding


class _TradeTerms(BaseModel):
    """What every trade states, whether it is read from the file or reported to a tool."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str
    side: TradeSide
    shares: float = Field(gt=0)
    price: float = Field(gt=0, description="per share, in the listing's currency")
    fee: float = Field(default=0.0, ge=0, description="in the listing's currency")
    eur_rate: float | None = Field(
        default=None, gt=0, description="trade currency per EUR actually paid; else the ECB rate"
    )
    note: str | None = None


class TradeEntry(_TradeTerms):
    """One trade as the file has it; the currency is the company's listing currency."""

    id: str = Field(min_length=1)
    date: dt.date


class NewTrade(_TradeTerms):
    """A trade as it is reported: the id and the date may be left out."""

    id: str | None = Field(default=None, description="the broker's order id, if known")
    date: dt.date | None = Field(default=None, description="the trade's day; today when left out")


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    capital_eur: float | None = Field(default=None, gt=0)
    trades: tuple[TradeEntry, ...] = ()

    @field_validator("trades", mode="before")
    @classmethod
    def _an_empty_list_is_fine(cls, value: object) -> object:
        return () if value is None else value  # "trades:" with nothing under it yet

    @model_validator(mode="after")
    def _unique_ids_oldest_first(self) -> Self:
        ids = [trade.id for trade in self.trades]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            msg = f"duplicate trade ids: {', '.join(dupes)}"
            raise ValueError(msg)
        for earlier, later in pairwise(self.trades):
            if later.date < earlier.date:
                msg = f"trades must be listed oldest first: {later.id} is dated before {earlier.id}"
                raise ValueError(msg)
        return self


def parse_entries(text: str) -> tuple[TradeEntry, ...]:
    """Read the file's trades; raises ``ValueError`` (pydantic's or YAML's) for a bad file."""
    return _parse(text).trades


def _parse(text: str) -> _File:
    try:
        return _File.model_validate(yaml.safe_load(text) or {})
    except yaml.YAMLError as exc:
        raise ValueError(str(exc)) from exc


def to_trades(entries: Sequence[TradeEntry], watchlist: Watchlist) -> tuple[Trade, ...]:
    """Turn file entries into records, each in its company's listing currency.

    Raises ``ValueError`` for a company that is not on the watchlist and for a sell of more
    shares than the trades before it left.
    """
    currency = {company.slug: company.listing.ccy for company in watchlist.companies}
    _check_listed(entries, currency.keys())
    _check_never_oversold(entries)
    return tuple(
        Trade(seq=seq, ccy=currency[entry.slug], **entry.model_dump())
        for seq, entry in enumerate(entries)
    )


def load_ledger(path: Path, watchlist: Watchlist) -> Ledger:
    """Read the file's trades and capital: a skip without a file, a failure for a bad one."""
    if not path.exists():
        msg = f"no {path} (see trades.example.yaml)"
        raise MissingIdentifierError(msg)
    try:
        file = _parse(path.read_text(encoding="utf-8"))
        trades = to_trades(file.trades, watchlist)
    except ValueError as exc:  # pydantic's ValidationError is one too
        msg = f"{path}: {exc}"
        raise ProviderError(msg) from exc
    capital = None if file.capital_eur is None else Capital(capital_eur=file.capital_eur)
    return Ledger(trades=trades, capital=capital)


def _check_listed(entries: Sequence[TradeEntry], listed: Collection[str]) -> None:
    for entry in entries:
        if entry.slug not in listed:
            msg = f"trade {entry.id} is for {entry.slug!r}, which is not on the watchlist"
            raise ValueError(msg)


def shares_held(entries: Iterable[TradeEntry]) -> dict[str, float]:
    """Return the shares each company's trades leave (zero for one sold out)."""
    held: dict[str, float] = {}
    for entry in entries:
        held[entry.slug] = held.get(entry.slug, 0.0) + _signed(entry)
    return held


def _signed(entry: TradeEntry) -> float:
    return entry.shares if entry.side == "buy" else -entry.shares


def _check_never_oversold(entries: Sequence[TradeEntry]) -> None:
    held: dict[str, float] = {}
    for entry in entries:
        before = held.get(entry.slug, 0.0)
        if entry.side == "sell" and entry.shares > before + SHARE_ROUNDING:
            msg = f"trade {entry.id} sells {entry.shares:g} {entry.slug} with {before:g} held"
            raise ValueError(msg)
        held[entry.slug] = before + _signed(entry)
