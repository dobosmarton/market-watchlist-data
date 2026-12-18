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
    grounds_event: str | None  # the named event a review that moved the view rests on


class ReviewGround(_Record):
    """A check a review that moved the view cites as its grounds."""

    slug: str
    date: date  # the review's
    check_id: str


type Verdict = Literal["buy", "hold", "sell"]
type ChallengeOutcome = Literal["stands", "fragile", "artefact"]


class Challenge(_Record):
    """A bear-case review of a verdict that crossed a line: the case against the move."""

    slug: str
    date: date  # the day of the review
    verdict: Verdict  # the verdict challenged
    outcome: ChallengeOutcome  # fragile: it rests on one part or peer; artefact: no change
    note: str


class Check(_Record):
    """Something the thesis waits for, and how it turned out once judged."""

    slug: str
    id: str  # unique per company
    added: date  # the day the check was written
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
    grounds: tuple[ReviewGround, ...]  # the checks each review that moved the view cites
    checks: tuple[Check, ...]
    challenges: tuple[Challenge, ...]  # bear-case reviews of verdicts that moved
    events: tuple[CalendarEvent, ...]


class MonthlyClose(_Record):
    """A company's last close of a calendar month, dated by the month's last day."""

    slug: str
    date: date
    close: float  # as the source gives it: adjusted for every later split
    adj_close: float | None  # adjusted for dividends too: what holding the share returned
    ccy: str
    source: str


type MarketKind = Literal["peer", "index"]


class MarketClose(_Record):
    """A peer's or the benchmark index's last close of a month, adjusted for dividends."""

    symbol: str  # its Yahoo symbol
    kind: MarketKind
    date: date
    adj_close: float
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


# price_cash: market cap over net cash (cash and short-term investments less debt), for
# companies that live on the cash they raised
type Multiple = Literal["ev_ebitda", "pe", "ev_sales", "price_cash"]
type TrendLevel = Literal["strong_headwind", "headwind", "neutral", "tailwind", "strong_tailwind"]
type HypeLevel = Literal["none", "building", "peak", "deflating", "washed_out"]
type AssessmentKind = Literal["long_term", "hype"]


class Industry(_Record):
    """A narrow industry: how its companies are valued, and our two readings of it."""

    key: str  # the file's name
    name: str
    region: str  # where its companies compete: Global, Europe, North America ...
    cyclical: bool  # earnings swing with a cycle, so history uses the cycle-adjusted multiple
    metric: Multiple  # the multiple its companies are compared on
    benchmark_industry: str | None  # the matching row of the aggregated industry averages
    benchmark_region: str | None
    long_term_level: TrendLevel | None  # the structural trend over five to ten years
    long_term_summary: str | None
    long_term_reviewed: date | None
    hype_level: HypeLevel | None  # the market's mood, kept apart from the long-term trend
    hype_summary: str | None
    hype_reviewed: date | None


class IndustryMember(_Record):
    """A watchlist company placed in an industry."""

    industry: str
    slug: str


class Peer(_Record):
    """A company outside the watchlist that an industry's companies are compared with."""

    industry: str
    symbol: str  # its Yahoo symbol
    name: str
    excluded: str | None  # why it is left out of the comparison for now, if it is
    value: float | None  # the industry's multiple typed in from a source, replacing Yahoo's
    value_source_url: str | None
    value_as_of: date | None
    # figures typed in from its latest annual report, in full units of rep_ccy; with them its
    # multiple is worked out on today's market cap and the reported year, like ours
    rep_period_end: date | None
    rep_ccy: str | None
    rep_revenue: float | None
    rep_ebitda: float | None
    rep_net_income: float | None
    rep_cash: float | None
    rep_debt: float | None
    rep_associates: float | None
    rep_short_term_investments: float | None
    rep_one_off_gains: float | None
    rep_source_url: str | None


class IndustryEvidence(_Record):
    """One dated, sourced observation behind an industry's long-term or hype reading."""

    industry: str
    kind: AssessmentKind
    seq: int  # its place in the file
    claim: str
    date: date
    source_url: str


class IndustrySeries(_Record):
    """A market series an industry moves with: a commodity's or a freight rate's price."""

    industry: str
    symbol: str  # its Yahoo symbol
    name: str  # what it measures; a fund standing in for a price says so ("proxy")


class IndustryFile(_Record):
    """An industry file: the industry, its watchlist members, its peers and the evidence."""

    industry: Industry
    members: tuple[IndustryMember, ...]
    peers: tuple[Peer, ...]
    evidence: tuple[IndustryEvidence, ...]
    series: tuple[IndustrySeries, ...] = ()


class ListingFigures(_Record):
    """A listed share's market cap and raw trailing amounts, as a data source gives them.

    Only the amounts are kept: the multiples are worked out from them the same way for every
    share (``marts.listing_multiples``). A source's ready-made ratios can mix the listing's
    and the reporting currency.
    """

    symbol: str
    slug: str | None  # the watchlist company with this symbol, if any
    name: str
    as_of: date
    ccy: str  # of market_cap
    fin_ccy: str  # of the amounts below
    market_cap: float
    ebitda: float | None  # trailing twelve months
    debt: float | None
    cash: float | None
    net_income: float | None  # trailing twelve months
    revenue: float | None  # trailing twelve months
    change_52w: float | None  # share price change over 52 weeks, as a fraction
    source: str


type StatementConcept = Literal["revenue", "op_income", "net_income", "dna"]


class StatementFigure(_Record):
    """One income-statement amount a data source gives for a quarter or a fiscal year.

    Kept beside the filed figures, never mixed into them: ``marts.interim_ttm`` uses a
    source's quarters only where its fiscal year agrees with the filed one.
    """

    slug: str
    concept: StatementConcept
    tag: str  # the source's own name for the line
    months: Literal[3, 12]
    period_end: date
    value: float
    ccy: str
    source: str


type EstimateMeasure = Literal["eps", "revenue"]
# Yahoo's labels: this quarter, next quarter, this fiscal year, next fiscal year
type EstimatePeriod = Literal["0q", "+1q", "0y", "+1y"]


class Estimate(_Record):
    """Analysts' consensus for one measure and period, as a source gave it on one day.

    Kept per fetch day, so a revision is our own difference between two days' snapshots.
    Never reaches the decision score.
    """

    slug: str
    as_of: date  # the day it was fetched
    measure: EstimateMeasure
    period: EstimatePeriod
    avg: float
    low: float | None
    high: float | None
    analysts: int | None
    year_ago: float | None  # the period a year before; for +1y, that day's 0y estimate
    ccy: str | None  # as the source names it
    source: str


class Surprise(_Record):
    """A reported quarter's earnings per share against the consensus before it."""

    slug: str
    period_end: date
    eps_actual: float
    eps_estimate: float | None
    surprise_pct: float | None  # how far the actual was above (+) or below the estimate, in %
    source: str


class Consensus(_Record):
    """What one fetch gives for a company: the day's estimates and the quarters' surprises."""

    slug: str
    estimates: tuple[Estimate, ...]
    surprises: tuple[Surprise, ...]


class ShortInterest(_Record):
    """The shares of a listing sold short on one settlement date, as the exchange reported them.

    Never reaches the decision score.
    """

    slug: str
    settlement: date
    shares_short: float
    pct_float: float | None  # % of the float; none where only the shares are known
    days_to_cover: float | None  # shares short over the average daily volume
    source: str


class IndustryBenchmark(_Record):
    """An aggregated industry average for a region (Damodaran, NYU Stern; yearly)."""

    source: str
    region: str
    industry: str
    as_of: date
    firms: int
    ev_ebitda: float | None  # firms with positive EBITDA
    pe: float | None  # aggregate market cap over net income, profitable firms
    ev_sales: float | None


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


class Capital(_Record):
    """The money the owner means for the watchlist, cash included, from the trades file."""

    capital_eur: float


@dataclass(frozen=True, slots=True)
class Ledger:
    """The trades file as records: every trade, and the capital when the file states it."""

    trades: tuple[Trade, ...]
    capital: Capital | None = None


@dataclass(frozen=True)
class DateRange:
    """Inclusive range of calendar days."""

    start: date
    end: date

    @classmethod
    def last_days(cls, days: int) -> DateRange:
        today = datetime.now(UTC).date()
        return cls(today - timedelta(days=days), today)


class Trial(_Record):
    """One version of a clinical trial's record, as the registry (ClinicalTrials.gov) posted it."""

    slug: str
    nct_id: str  # the registry's id: NCT and eight digits
    title: str
    phase: str | None  # "Phase 2", "Phase 1/2", "Early phase 1"; none for a study without phases
    status: str  # the registry's overall status: RECRUITING, ACTIVE_NOT_RECRUITING, COMPLETED ...
    primary_completion: date | None  # when the data for the primary outcome is in
    primary_completion_actual: bool  # false: the sponsor's estimate
    completion: date | None
    results_posted: date | None  # the day results were first posted, if they were
    last_update: date  # the day the registry posted this version
    source: str


class SeriesClose(_Record):
    """A daily close of a sector series: a commodity future, or a fund standing in for a price."""

    symbol: str  # its Yahoo symbol
    date: date
    close: float
    ccy: str
    source: str
