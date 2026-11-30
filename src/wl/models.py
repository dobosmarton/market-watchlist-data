"""Typed records that flow from sources into storage, and the values sources are asked for."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FxRate(_Record):
    date: date
    base: str
    quote: str
    rate: float
    source: str


class PriceBar(_Record):
    slug: str
    date: date
    open: float | None
    high: float | None
    low: float | None
    close: float
    volume: float | None
    ccy: str
    source: str


class Fact(_Record):
    """One reported XBRL value: a concept for a period, in a unit."""

    slug: str
    taxonomy: str  # us-gaap | ifrs-full | dei | company extension prefix
    tag: str
    unit: str  # USD, EUR, shares, ...
    period_start: date | None  # None for instant (balance-sheet) facts
    period_end: date
    value: float
    fiscal_year: int | None = None
    fiscal_period: str | None = None  # FY, Q1.. (SEC only)
    form: str | None = None  # 10-K, 40-F, ESEF
    filed: date | None = None
    accession: str | None = None
    source: str
    source_url: str


class Filing(_Record):
    """A regulatory filing or exchange announcement about a company."""

    slug: str
    source: str
    id: str  # unique within the source: SEC accession number, exchange message id
    date: date  # filed or published
    form: str  # SEC form type (8-K, 10-Q, ...) or the exchange's category ("Inside information")
    items: str | None = None  # 8-K item numbers, e.g. "2.02,9.01"
    period: date | None = None  # the period a report covers
    title: str
    url: str


class InsiderTrade(_Record):
    """One transaction an insider reported, such as a line of an SEC Form 4."""

    slug: str
    source: str
    id: str  # the filing's id; with `line`, unique within the source
    line: int
    filed: date
    trade_date: date
    person: str
    role: str  # officer title, Director, 10% owner; BaFin: Management board ...
    code: str  # SEC transaction code (P buy, S sale, A award, M exercise, F tax, G gift, J other)
    acquired: bool
    shares: float
    price: float | None
    ccy: str
    owned_after: float | None
    planned: bool  # under a Rule 10b5-1 trading plan (US only)
    derivative: bool  # options, units and the like rather than the shares themselves
    amendment: bool  # from an amended filing (4/A), which restates the original's trades
    security: str
    url: str


type EventKind = Literal["results", "ex_dividend", "dividend", "guidance", "event"]


class CalendarEvent(_Record):
    """A dated event for a company: a results day, an ex-dividend date and the like."""

    slug: str
    source: str  # yahoo (Yahoo Finance's estimates) or research (our own notes)
    kind: EventKind
    date: date
    title: str
    confirmed: bool  # announced by the company; Yahoo's dates are estimates
    url: str | None


RESEARCH = "research"  # the source of everything read from research/<slug>.yaml

type ThesisChange = Literal["first review", "strengthened", "weakened", "mixed", "unchanged"]
type CheckStatus = Literal["open", "passed", "partly", "failed", "dropped"]


class Review(_Record):
    """One research round's verdict on a company's thesis."""

    slug: str
    date: date
    change: ThesisChange
    period: str | None  # the reporting period reviewed, if any ("Q3 2026")
    note: str
    source_url: str | None


class Check(_Record):
    """Something the thesis waits for, and how it turned out once judged."""

    slug: str
    id: str  # unique per company
    question: str
    due: date | None
    status: CheckStatus
    result: str | None  # what the evidence showed, once no longer open
    judged: date | None


class ResearchNote(_Record):
    """A company's research file: its thesis, the reviews, the checks and dates to watch."""

    slug: str
    thesis: str
    reviews: tuple[Review, ...]
    checks: tuple[Check, ...]
    events: tuple[CalendarEvent, ...]


class MonthlyClose(_Record):
    """A company's last close of a calendar month, dated by the month's last day."""

    slug: str
    date: date
    close: float  # as the source gives it: adjusted for every later split
    ccy: str
    source: str


class Split(_Record):
    """A share split, or a distribution the price source adjusts older prices for."""

    slug: str
    date: date
    ratio: float  # new shares per old share: 2.0 for a 2-for-1 split, 0.5 for a 1-for-2
    source: str


class PriceHistory(_Record):
    """A company's long price history: a close per month and the splits in between."""

    slug: str
    closes: tuple[MonthlyClose, ...]
    splits: tuple[Split, ...]


type TradeSide = Literal["buy", "sell"]


class Trade(_Record):
    """One of the owner's own share trades, from the trades file."""

    id: str  # unique: the broker's order id, or any label
    seq: int  # its place in the file; orders trades of the same day
    slug: str
    date: date
    side: TradeSide
    shares: float  # fractions allowed
    price: float  # per share, in ccy
    ccy: str  # the company's listing currency
    fee: float  # in ccy
    eur_rate: float | None  # units of ccy per EUR actually paid; the ECB rate applies when unset
    note: str | None


@dataclass(frozen=True)
class DateRange:
    """Inclusive range of calendar days."""

    start: date
    end: date

    @classmethod
    def last_days(cls, days: int) -> DateRange:
        today = datetime.now(UTC).date()
        return cls(today - timedelta(days=days), today)
