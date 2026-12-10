"""Annual figures typed in by hand from a company's report, for filers no XBRL source covers.

One YAML file per company in the manual directory (``financials/<slug>.yaml``, gitignored);
``financials.example/`` shows the format. Figures become facts under the ``manual`` taxonomy,
which ``concepts.py`` maps onto every concept at the lowest priority.

A file can also give interim periods (a quarter, a half or nine months from the start of the
fiscal year), each with the same period a year earlier as its report shows it. They become
facts of the form ``interim``, from which ``marts.fin_ttm`` works out trailing twelve months
as it does from 10-Qs; they never enter the annual figures.

A company with ``financials: sec`` or ``esef`` can have a file too: ``WithManualYears`` adds
its years to the filed facts, for years the filings do not cover yet (a spin-off's last year
before its first annual report). Filed figures outrank typed ones wherever both give a year.

Any file can also give ``adjustments:``, a fiscal year's one-off gains inside operating profit
(``Concept.ONE_OFF_GAINS``), which no filing tags: they apply beside the filed figures and
come off that year's EBITDA.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from wl.concepts import INSTANTS, MANUAL_TAXONOMY, Concept
from wl.models import Fact
from wl.sources.base import MissingIdentifierError, ProviderError

if TYPE_CHECKING:
    from pathlib import Path

    from wl.config import Company
    from wl.sources.base import Provider

SOURCE = "manual"
INTERIM = "interim"  # the form of a typed interim period's facts
_SCALE = {"units": 1.0, "thousands": 1e3, "millions": 1e6}
_SHARE_CONCEPTS = frozenset({Concept.SHARES_DILUTED})
_MONTHS_PER_YEAR = 12
# the fields of a typed period that are not figures; every other field is a concept
_NOT_FIGURES = frozenset({"period_end", "source_url", "months", "note"})


class _Entry(BaseModel):
    """What every entry of the file gives: where its period ends and the report it is from."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    period_end: date
    source_url: str


class _FiscalYear(_Entry):
    """An entry for a whole fiscal year, as the annual report gives it."""

    @property
    def start(self) -> date:
        return _year_start(self.period_end)

    @property
    def fiscal_period(self) -> str:
        return "FY"

    @property
    def form(self) -> str:
        return SOURCE


class _Figures(_Entry):
    """A period's figures; the keys are the concept names from ``concepts.py``."""

    revenue: float
    op_income: float | None = None
    net_income: float  # attributable to owners of the parent
    cfo: float | None = None
    capex: float | None = None
    dna: float | None = None
    cash: float | None = None
    short_term_investments: float | None = None  # deposits and securities outside cash
    debt_total: float | None = None  # borrowings, excluding lease liabilities
    debt_noncurrent: float | None = None
    debt_current: float | None = None
    gross_profit: float | None = None  # revenue less the cost of sales
    interest_expense: float | None = None  # finance costs: interest on borrowings and leases
    share_based_pay: float | None = None  # the cash flow statement's add-back
    equity: float | None = None  # total, non-controlling interests included
    total_assets: float | None = None


class _Year(_Figures, _FiscalYear):
    """One fiscal year."""

    shares_diluted: float | None = None  # diluted weighted average
    eps_diluted: float | None = None  # in currency units, never scaled


class _Interim(_Figures):
    """The first months of a fiscal year. No share count: the trailing one is a quarter's."""

    months: Literal[3, 6, 9]

    @property
    def start(self) -> date:
        return _span_start(self.period_end, self.months)

    @property
    def fiscal_period(self) -> str:
        return {3: "Q1", 6: "H1", 9: "9M"}[self.months]

    @property
    def form(self) -> str:
        return INTERIM


class _Adjustment(_FiscalYear):
    """A fiscal year's one-off gains (+) or losses (-) inside operating profit, with why."""

    one_off_gains: float
    note: str = Field(min_length=1)


type _Period = _Year | _Interim | _Adjustment


class _Report(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    currency: str = Field(pattern=r"^[A-Z]{3}$")
    money_unit: Literal["units", "thousands", "millions"]
    shares_unit: Literal["units", "thousands", "millions"]
    years: tuple[_Year, ...] = ()
    interim: tuple[_Interim, ...] = ()
    adjustments: tuple[_Adjustment, ...] = ()

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        if not (self.years or self.interim or self.adjustments):
            msg = "the file gives no years, interim periods or adjustments"
            raise ValueError(msg)
        return self


class ManualProvider:
    name = SOURCE

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def has_file(self, company: Company) -> bool:
        return self._path(company).exists()

    def fetch(self, company: Company) -> list[Fact]:
        path = self._path(company)
        if not path.exists():
            msg = f"no {path} (see financials.example/)"
            raise MissingIdentifierError(msg)
        return parse_report(company, path)

    def _path(self, company: Company) -> Path:
        return self._directory / f"{company.slug}.yaml"


@dataclass(frozen=True)
class WithManualYears:
    """A filing source plus the company's typed years, when it has a file."""

    filed: Provider[Fact]
    manual: ManualProvider

    def fetch(self, company: Company) -> list[Fact]:
        facts = self.filed.fetch(company)
        if not self.manual.has_file(company):
            return facts
        return [*facts, *self.manual.fetch(company)]


def parse_report(company: Company, path: Path) -> list[Fact]:
    try:
        report = _Report.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except ValidationError as exc:
        msg = f"{path}: {exc}"
        raise ProviderError(msg) from exc
    _check(company, report, path)
    periods: tuple[_Period, ...] = (*report.years, *report.interim, *report.adjustments)
    return [fact for period in periods for fact in _facts(company, report, period, path)]


def _check(company: Company, report: _Report, path: Path) -> None:
    if report.currency != company.reporting_ccy:
        msg = f"{path}: currency {report.currency} is not reporting_ccy {company.reporting_ccy}"
        raise ProviderError(msg)
    fiscal_years: tuple[_FiscalYear, ...] = (*report.years, *report.adjustments)
    for entry in fiscal_years:
        if entry.period_end.month != company.fiscal_year_end_month:
            msg = (
                f"{path}: period_end {entry.period_end} does not end in fiscal_year_end_month "
                f"{company.fiscal_year_end_month}"
            )
            raise ProviderError(msg)
    for period in report.interim:
        _check_interim(company, period, report.interim, path)


def _check_interim(
    company: Company, period: _Interim, periods: tuple[_Interim, ...], path: Path
) -> None:
    """Check an interim period starts with the fiscal year and comes with its year-earlier twin."""
    months_in = (period.period_end.month - company.fiscal_year_end_month) % _MONTHS_PER_YEAR
    if months_in != period.months:
        msg = (
            f"{path}: interim period_end {period.period_end} is not {period.months} months "
            f"into a fiscal year ending in month {company.fiscal_year_end_month}"
        )
        raise ProviderError(msg)
    if not any(_a_year_apart(period, other) for other in periods):
        msg = (
            f"{path}: interim period ending {period.period_end} needs the same period a year "
            "earlier (or later), as its report shows it"
        )
        raise ProviderError(msg)


def _a_year_apart(period: _Interim, other: _Interim) -> bool:
    """Say whether two interim periods are the same span of two consecutive fiscal years."""
    return (
        other.months == period.months
        and other.period_end.month == period.period_end.month
        and abs(other.period_end.year - period.period_end.year) == 1
    )


def _facts(company: Company, report: _Report, period: _Period, path: Path) -> list[Fact]:
    """Turn one typed period into facts: flows over the period, instants at its end."""
    values = period.model_dump(exclude=set(_NOT_FIGURES), exclude_none=True)
    facts: list[Fact] = []
    for name, value in values.items():
        concept = Concept(name)
        unit, scale = _unit(report, concept)
        facts.append(
            Fact(
                slug=company.slug,
                taxonomy=MANUAL_TAXONOMY,
                tag=concept.value,
                unit=unit,
                period_start=None if concept in INSTANTS else period.start,
                period_end=period.period_end,
                value=value * scale,
                fiscal_year=period.period_end.year,
                fiscal_period=period.fiscal_period,
                form=period.form,
                accession=path.name,
                source=SOURCE,
                source_url=period.source_url,
            )
        )
    return facts


def _unit(report: _Report, concept: Concept) -> tuple[str, float]:
    """Return the fact unit and the multiplier that turns the file's figure into it."""
    if concept is Concept.EPS_DILUTED:
        return f"{report.currency}/shares", 1.0
    if concept in _SHARE_CONCEPTS:
        return "shares", _SCALE[report.shares_unit]
    return report.currency, _SCALE[report.money_unit]


def _span_start(end: date, months: int) -> date:
    """Return the first day of the ``months`` whole months that end with ``end``'s month."""
    first = end.month - months  # the first month, counted from 0 = January of end's year
    return date(end.year + first // _MONTHS_PER_YEAR, first % _MONTHS_PER_YEAR + 1, 1)


def _year_start(end: date) -> date:
    """Return the first day of the fiscal year that ends on ``end`` (29 Feb counts as 28)."""
    try:
        previous = end.replace(year=end.year - 1)
    except ValueError:
        previous = end.replace(year=end.year - 1, day=28)
    return previous + timedelta(days=1)
