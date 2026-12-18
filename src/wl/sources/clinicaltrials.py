"""Clinical trials from ClinicalTrials.gov's API (v2: free, no key).

A company's trials are the studies whose lead sponsor is the name in its watchlist entry
(``trials_sponsor``). The registry matches ``query.lead`` on whole words anywhere in the
name, so the parent's name also finds a subsidiary's studies; only studies whose lead
sponsor is the configured name itself, ignoring case, are kept. Each fetch gives every trial
as the registry last posted it; the store keeps each version it sees, so a change is the
difference between two versions of a trial.
"""

from __future__ import annotations

import calendar
from collections import Counter
from dataclasses import dataclass
from datetime import date
from operator import attrgetter
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, ValidationError

from wl.http import get_bytes
from wl.models import CalendarEvent, Trial
from wl.sources.base import MissingIdentifierError, ProviderError

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    import httpx

    from wl.config import Company

SOURCE = "clinicaltrials"
STUDIES_URL = "https://clinicaltrials.gov/api/v2/studies"
STUDY_URL = "https://clinicaltrials.gov/study/{nct_id}"
PAGE_SIZE = 100
MAX_PAGES = 20  # 2,000 studies, more than any one sponsor on a watchlist leads
FIELDS = (
    "NCTId,BriefTitle,OverallStatus,Phase,PrimaryCompletionDate,PrimaryCompletionDateType,"
    "CompletionDate,LastUpdatePostDate,ResultsFirstPostDate,LeadSponsorName"
)
# a trial still under way, whose estimated primary completion is a date to watch
RUNNING = frozenset(
    {"NOT_YET_RECRUITING", "RECRUITING", "ENROLLING_BY_INVITATION", "ACTIVE_NOT_RECRUITING"}
)
_ESTIMATE = "Primary completion (estimate): "


# ---------------------------------------------------------------- the answer's shape
class _Dated(BaseModel):
    day: str = Field(alias="date")  # YYYY-MM-DD, or YYYY-MM for a month
    kind: str | None = Field(default=None, alias="type")  # ACTUAL or ESTIMATED


class _Identification(BaseModel):
    nct_id: str = Field(alias="nctId")
    title: str = Field(alias="briefTitle")


class _Status(BaseModel):
    status: str = Field(alias="overallStatus")
    primary_completion: _Dated | None = Field(default=None, alias="primaryCompletionDateStruct")
    completion: _Dated | None = Field(default=None, alias="completionDateStruct")
    results_posted: _Dated | None = Field(default=None, alias="resultsFirstPostDateStruct")
    last_update: _Dated = Field(alias="lastUpdatePostDateStruct")


class _Sponsor(BaseModel):
    name: str


class _Sponsors(BaseModel):
    lead: _Sponsor = Field(alias="leadSponsor")


class _Design(BaseModel):
    phases: tuple[str, ...] = ()


class _Protocol(BaseModel):
    identification: _Identification = Field(alias="identificationModule")
    status: _Status = Field(alias="statusModule")
    sponsors: _Sponsors = Field(alias="sponsorCollaboratorsModule")
    design: _Design = Field(default_factory=_Design, alias="designModule")


class _Study(BaseModel):
    protocol: _Protocol = Field(alias="protocolSection")


class _Page(BaseModel):
    studies: tuple[_Study, ...] = ()
    next_page_token: str | None = Field(default=None, alias="nextPageToken")


@dataclass(frozen=True, slots=True)
class Study:
    """A study the registry found, with its lead sponsor's name as the registry gives it."""

    sponsor: str
    trial: Trial


# ---------------------------------------------------------------- reading it
class ClinicalTrialsProvider:
    """The trials a company leads, page by page; a company without a sponsor name is skipped."""

    name = SOURCE

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def fetch(self, company: Company) -> list[Trial]:
        sponsor = company.trials_sponsor
        if sponsor is None:
            msg = "no trials_sponsor in watchlist.yaml"
            raise MissingIdentifierError(msg)

        studies = self._search(company.slug, sponsor)
        trials = led_by(sponsor, studies)
        if not trials:
            named = Counter(study.sponsor for study in studies).most_common(3)
            found = ", ".join(name for name, _ in named) or "nothing"
            msg = f"no study led by {sponsor!r} on ClinicalTrials.gov (its search found: {found})"
            raise MissingIdentifierError(msg)
        return trials

    def _search(self, slug: str, sponsor: str) -> list[Study]:
        params = {"query.lead": sponsor, "pageSize": str(PAGE_SIZE), "fields": FIELDS}
        studies: list[Study] = []
        token: str | None = None
        for _ in range(MAX_PAGES):
            paged = params if token is None else {**params, "pageToken": token}
            found, token = parse_page(slug, get_bytes(self._client, STUDIES_URL, paged))
            studies += found
            if token is None:
                return studies
        msg = f"ClinicalTrials.gov lists more than {MAX_PAGES} pages of studies for {sponsor!r}"
        raise ProviderError(msg)


def parse_page(slug: str, raw: bytes) -> tuple[list[Study], str | None]:
    """Read one page of studies, and the token of the next page (none on the last)."""
    try:
        page = _Page.model_validate_json(raw)
    except ValidationError as exc:
        msg = f"ClinicalTrials.gov answered in an unexpected shape: {exc}"
        raise ProviderError(msg) from exc
    studies = [
        Study(sponsor=study.protocol.sponsors.lead.name, trial=_trial(slug, study.protocol))
        for study in page.studies
    ]
    return studies, page.next_page_token


def led_by(sponsor: str, studies: Iterable[Study]) -> list[Trial]:
    """Keep the studies whose lead sponsor is the name itself, ignoring case."""
    wanted = sponsor.strip().casefold()
    return [study.trial for study in studies if study.sponsor.strip().casefold() == wanted]


def upcoming(trials: Iterable[Trial], today: date) -> list[CalendarEvent]:
    """Turn the running trials' estimated primary completions from today on into events.

    The calendar keeps one event of a kind a day, so trials ending on the same day share one.
    """
    by_day: dict[tuple[str, date], list[Trial]] = {}
    for trial in sorted(trials, key=attrgetter("nct_id")):
        day = trial.primary_completion
        if day is None or day < today or trial.primary_completion_actual:
            continue
        if trial.status in RUNNING:
            by_day.setdefault((trial.slug, day), []).append(trial)

    return [
        CalendarEvent(
            slug=slug, source=SOURCE, kind="event", date=day,
            title=_ESTIMATE + "; ".join(trial.title for trial in same), confirmed=False,
            url=STUDY_URL.format(nct_id=same[0].nct_id),
        )
        for (slug, day), same in sorted(by_day.items())
    ]  # fmt: skip


def phase_of(phases: Sequence[str]) -> str | None:
    """Name a study's phases: "Phase 2", "Phase 1/2" or "Early phase 1"; none for none."""
    if "EARLY_PHASE1" in phases:
        return "Early phase 1"
    numbers = [phase.removeprefix("PHASE") for phase in phases if phase.startswith("PHASE")]
    return f"Phase {'/'.join(numbers)}" if numbers else None


def registry_date(text: str) -> date:
    """Read a registry date; a month alone (YYYY-MM) stands for its last day."""
    try:
        if len(text) == len("YYYY-MM"):
            year, month = (int(part) for part in text.split("-"))
            return date(year, month, calendar.monthrange(year, month)[1])
        return date.fromisoformat(text)
    except ValueError as exc:
        msg = f"ClinicalTrials.gov gave a date in an unknown shape: {text!r}"
        raise ProviderError(msg) from exc


def _trial(slug: str, protocol: _Protocol) -> Trial:
    status, primary = protocol.status, protocol.status.primary_completion
    return Trial(
        slug=slug, nct_id=protocol.identification.nct_id, title=protocol.identification.title,
        phase=phase_of(protocol.design.phases), status=status.status,
        primary_completion=_day(primary),
        primary_completion_actual=primary is not None and primary.kind == "ACTUAL",
        completion=_day(status.completion), results_posted=_day(status.results_posted),
        last_update=registry_date(status.last_update.day), source=SOURCE,
    )  # fmt: skip


def _day(dated: _Dated | None) -> date | None:
    return None if dated is None else registry_date(dated.day)
