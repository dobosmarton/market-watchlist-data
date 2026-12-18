"""Industry files: how a narrow industry is valued, who its peers are, and how we read it.

One YAML file per industry in the industries directory (``industries/<key>.yaml``,
gitignored); ``industries.example/`` shows the format. A file names the watchlist companies
in the industry, the peers outside the watchlist they are compared with, the multiple to
compare on, and two readings that are kept apart on purpose: the long-term trend of the
industry and the hype around it. It may also name the market series the industry moves with
(a commodity's price, a freight rate), whose daily closes the series job fetches.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, Literal, Self, TypedDict

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from wl.models import (
    AssessmentKind,
    HypeLevel,
    Industry,
    IndustryEvidence,
    IndustryFile,
    IndustryMember,
    IndustrySeries,
    Multiple,
    Peer,
    TrendLevel,
)
from wl.sources.base import MissingIdentifierError, ProviderError

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from pathlib import Path

    from wl.config import Watchlist

type _Unit = Literal["units", "thousands", "millions", "billions"]

_SCALE: dict[_Unit, float] = {"units": 1.0, "thousands": 1e3, "millions": 1e6, "billions": 1e9}
_URL = r"^https?://"


class _ReportFields(TypedDict):
    """A peer's report figures as the ``Peer`` record holds them, in full units."""

    rep_period_end: dt.date | None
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


_NO_REPORT = _ReportFields(
    rep_period_end=None, rep_ccy=None, rep_revenue=None, rep_ebitda=None, rep_net_income=None,
    rep_cash=None, rep_debt=None, rep_associates=None, rep_short_term_investments=None,
    rep_one_off_gains=None, rep_source_url=None,
)  # fmt: skip


# ---------------------------------------------------------------- the file's shape
class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Evidence(_Strict):
    claim: str = Field(min_length=1)
    date: dt.date
    source_url: str = Field(pattern=_URL)


class _Reading(_Strict):
    """What both readings share; each adds its own scale of levels."""

    summary: str = Field(min_length=1)
    reviewed: dt.date
    evidence: tuple[_Evidence, ...] = ()


class _LongTerm(_Reading):
    level: TrendLevel


class _Hype(_Reading):
    level: HypeLevel


class _Benchmark(_Strict):
    industry: str = Field(min_length=1)
    region: str = Field(min_length=1)


class _Reported(_Strict):
    """A peer's figures from its latest annual report (the year ending period_end)."""

    period_end: dt.date
    ccy: str = Field(pattern=r"^[A-Z]{3}$")
    unit: _Unit
    revenue: float | None = None
    ebitda: float | None = None  # operating profit plus D&A and write-downs
    net_income: float | None = None  # attributable to the parent's shareholders
    cash: float | None = None  # needed for EV/EBITDA and EV/Sales, not for P/E
    # borrowings (short-term ones and commercial paper included), without lease liabilities
    debt: float | None = None
    # equity-accounted investments at book value: the market cap includes them while EBITDA
    # leaves their profit out, so they come off the enterprise value
    associates: float | None = None
    # deposits and securities held as cash outside cash and equivalents; they come off the
    # enterprise value as cash does
    short_term_investments: float | None = None
    # gains (+) or losses (-) inside operating profit from disposals or remeasurements of
    # businesses or non-current assets, and bargain purchases; they come off the EBITDA
    one_off_gains: float | None = None
    source_url: str = Field(pattern=_URL)

    def peer_fields(self) -> _ReportFields:
        return _ReportFields(
            rep_period_end=self.period_end,
            rep_ccy=self.ccy,
            rep_revenue=self._in_units(self.revenue),
            rep_ebitda=self._in_units(self.ebitda),
            rep_net_income=self._in_units(self.net_income),
            rep_cash=self._in_units(self.cash),
            rep_debt=self._in_units(self.debt),
            rep_associates=self._in_units(self.associates),
            rep_short_term_investments=self._in_units(self.short_term_investments),
            rep_one_off_gains=self._in_units(self.one_off_gains),
            rep_source_url=self.source_url,
        )

    def _in_units(self, amount: float | None) -> float | None:
        return None if amount is None else amount * _SCALE[self.unit]


class _Peer(_Strict):
    name: str = Field(min_length=1)
    yahoo: str = Field(min_length=1)
    exclude: str | None = None  # the reason, when it is left out for now
    value: float | None = Field(default=None, gt=0)
    value_source_url: str | None = Field(default=None, pattern=_URL)
    value_as_of: dt.date | None = None
    reported: _Reported | None = None

    @model_validator(mode="after")
    def _a_typed_value_names_its_source(self) -> Self:
        unsourced = self.value_source_url is None or self.value_as_of is None
        if self.value is not None and unsourced:
            msg = f"peer {self.yahoo}: a typed value needs value_source_url and value_as_of"
            raise ValueError(msg)
        return self


class _Series(_Strict):
    symbol: str = Field(min_length=1)  # its Yahoo symbol
    name: str = Field(min_length=1)  # a fund standing in for a price says so: "(proxy)"


class _File(_Strict):
    name: str = Field(min_length=1)
    region: str = Field(min_length=1)
    cyclical: bool = False
    metric: Multiple
    companies: tuple[str, ...] = ()
    benchmark: _Benchmark | None = None
    peers: tuple[_Peer, ...] = ()
    long_term: _LongTerm | None = None
    hype: _Hype | None = None
    series: tuple[_Series, ...] = ()

    @model_validator(mode="after")
    def _each_peer_once(self) -> Self:
        symbols = [peer.yahoo for peer in self.peers]
        dupes = sorted({s for s in symbols if symbols.count(s) > 1})
        if dupes:
            msg = f"peers listed twice: {', '.join(dupes)}"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _each_series_once(self) -> Self:
        symbols = [series.symbol for series in self.series]
        dupes = sorted({s for s in symbols if symbols.count(s) > 1})
        if dupes:
            msg = f"series listed twice: {', '.join(dupes)}"
            raise ValueError(msg)
        return self


# ---------------------------------------------------------------- reading the files
def load_industries(directory: Path, watchlist: Watchlist) -> list[IndustryFile]:
    """Read every industry file: a skip without the directory, a failure for a bad file.

    A company belongs to at most one industry and has to be on the watchlist.
    """
    paths = sorted(directory.glob("*.yaml")) if directory.is_dir() else []
    if not paths:
        msg = f"no industry files in {directory} (see industries.example/)"
        raise MissingIdentifierError(msg)

    files = [parse_industry(path) for path in paths]
    _check_members(files, {company.slug for company in watchlist.companies})
    return files


def parse_industry(path: Path) -> IndustryFile:
    key = path.stem
    file = _read(path)
    long_term, hype = file.long_term, file.hype
    return IndustryFile(
        industry=_industry(key, file),
        members=tuple(IndustryMember(industry=key, slug=slug) for slug in file.companies),
        peers=tuple(_peer(key, peer) for peer in file.peers),
        evidence=(
            *_evidence(key, "long_term", long_term.evidence if long_term else ()),
            *_evidence(key, "hype", hype.evidence if hype else ()),
        ),
        series=tuple(
            IndustrySeries(industry=key, symbol=series.symbol, name=series.name)
            for series in file.series
        ),
    )


def _read(path: Path) -> _File:
    try:
        return _File.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (ValidationError, yaml.YAMLError) as exc:
        msg = f"{path}: {exc}"
        raise ProviderError(msg) from exc


def _check_members(files: Sequence[IndustryFile], listed: Collection[str]) -> None:
    placed: dict[str, str] = {}
    for file in files:
        for member in file.members:
            if member.slug not in listed:
                msg = f"{file.industry.key}: {member.slug!r} is not on the watchlist"
                raise ProviderError(msg)
            if member.slug in placed:
                first = placed[member.slug]
                msg = f"{member.slug} is in two industries: {first} and {member.industry}"
                raise ProviderError(msg)
            placed[member.slug] = member.industry


def _industry(key: str, file: _File) -> Industry:
    long_term, hype, benchmark = file.long_term, file.hype, file.benchmark
    return Industry(
        key=key, name=file.name, region=file.region, cyclical=file.cyclical, metric=file.metric,
        benchmark_industry=benchmark.industry if benchmark else None,
        benchmark_region=benchmark.region if benchmark else None,
        long_term_level=long_term.level if long_term else None,
        long_term_summary=long_term.summary if long_term else None,
        long_term_reviewed=long_term.reviewed if long_term else None,
        hype_level=hype.level if hype else None,
        hype_summary=hype.summary if hype else None,
        hype_reviewed=hype.reviewed if hype else None,
    )  # fmt: skip


def _peer(key: str, peer: _Peer) -> Peer:
    report = peer.reported.peer_fields() if peer.reported else _NO_REPORT
    return Peer(
        industry=key, symbol=peer.yahoo, name=peer.name, excluded=peer.exclude,
        value=peer.value, value_source_url=peer.value_source_url, value_as_of=peer.value_as_of,
        **report,
    )  # fmt: skip


def _evidence(
    key: str, kind: AssessmentKind, items: tuple[_Evidence, ...]
) -> tuple[IndustryEvidence, ...]:
    return tuple(
        IndustryEvidence(industry=key, kind=kind, seq=seq, **item.model_dump())
        for seq, item in enumerate(items)
    )
