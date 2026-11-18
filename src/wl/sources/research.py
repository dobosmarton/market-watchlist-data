"""Our own research notes: one YAML file per company with its thesis, reviews and checks.

The files live in the research directory (``research/<slug>.yaml``, gitignored, like the
hand-entered financials); ``research.example/`` shows the format. A research round adds a
review, judges the checks that came due and updates the dates to watch.

The current view is never typed in: it is the latest review that strengthened, weakened or
mixed the thesis, so a round that leaves it unchanged carries it forward.
"""

from __future__ import annotations

from datetime import date
from itertools import pairwise
from typing import TYPE_CHECKING, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from wl.models import (
    RESEARCH,
    CalendarEvent,
    Check,
    CheckStatus,
    EventKind,
    ResearchNote,
    Review,
    ThesisChange,
)
from wl.sources.base import MissingIdentifierError, ProviderError

if TYPE_CHECKING:
    from pathlib import Path

    from wl.config import Company

SOURCE = RESEARCH


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Review(_Strict):
    date: date
    change: ThesisChange
    period: str | None = None
    note: str = Field(min_length=1)
    source_url: str | None = None


class _Check(_Strict):
    id: str = Field(pattern=r"^[a-z0-9-]+$")
    question: str = Field(min_length=1)
    due: date | None = None
    status: CheckStatus = "open"
    result: str | None = None
    judged: date | None = None

    @model_validator(mode="after")
    def _judged_once_closed(self) -> Self:
        closed = self.status != "open"
        if closed and (self.result is None or self.judged is None):
            msg = f"check {self.id}: status {self.status} needs a result and the date judged"
            raise ValueError(msg)
        if not closed and self.judged is not None:
            msg = f"check {self.id}: an open check has no judged date"
            raise ValueError(msg)
        return self


class _Event(_Strict):
    date: date
    kind: EventKind = "results"
    title: str = Field(min_length=1)
    confirmed: bool = False  # announced by the company (a financial calendar, an invitation)
    source_url: str | None = None


class _File(_Strict):
    thesis: str = Field(min_length=1)
    reviews: tuple[_Review, ...] = ()
    checks: tuple[_Check, ...] = ()
    events: tuple[_Event, ...] = ()

    @model_validator(mode="after")
    def _one_review_a_day_oldest_first(self) -> Self:
        days = [review.date for review in self.reviews]
        if any(later <= earlier for earlier, later in pairwise(days)):
            msg = "reviews must be oldest first, at most one a day"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _unique_check_ids(self) -> Self:
        ids = [check.id for check in self.checks]
        repeated = sorted({i for i in ids if ids.count(i) > 1})
        if repeated:
            msg = f"check ids must be unique: {', '.join(repeated)}"
            raise ValueError(msg)
        return self


class ResearchProvider:
    name = SOURCE

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def fetch(self, company: Company) -> list[ResearchNote]:
        path = self._directory / f"{company.slug}.yaml"
        if not path.exists():
            msg = f"no {path} (see research.example/)"
            raise MissingIdentifierError(msg)
        return [parse_note(company.slug, path)]


def parse_note(slug: str, path: Path) -> ResearchNote:
    try:
        note = _File.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except ValidationError as exc:
        msg = f"{path}: {exc}"
        raise ProviderError(msg) from exc
    return ResearchNote(
        slug=slug,
        thesis=note.thesis.strip(),
        reviews=tuple(Review(slug=slug, **review.model_dump()) for review in note.reviews),
        checks=tuple(Check(slug=slug, **check.model_dump()) for check in note.checks),
        events=tuple(_event(slug, event) for event in note.events),
    )


def _event(slug: str, event: _Event) -> CalendarEvent:
    return CalendarEvent(
        slug=slug, source=SOURCE, kind=event.kind, date=event.date, title=event.title,
        confirmed=event.confirmed, url=event.source_url,
    )  # fmt: skip
