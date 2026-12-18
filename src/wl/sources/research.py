"""Our own research notes: one YAML file per company with its thesis, reviews and checks.

The files live in the research directory (``research/<slug>.yaml``, gitignored, like the
hand-entered financials); ``research.example/`` shows the format. A research round adds a
review, judges the checks that came due and updates the dates to watch.

The current view is never typed in: it is the latest review that strengthened, weakened or
mixed the thesis, so a round that leaves it unchanged carries it forward. A review moves it
only on grounds the file names: checks written earlier and judged since the review before,
a named event with a source, or both.

A verdict of the decision score that crossed a line gets a bear-case review, typed under
``challenges``: the verdict challenged, its outcome and a note. A challenge never changes a
score; the signals keep the crossing in view until one is on file.
"""

from __future__ import annotations

from datetime import date
from itertools import pairwise
from typing import TYPE_CHECKING, Self, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from wl.models import (
    RESEARCH,
    CalendarEvent,
    Challenge,
    ChallengeOutcome,
    Check,
    CheckStatus,
    EventKind,
    ResearchNote,
    Review,
    ReviewGround,
    ThesisChange,
    Verdict,
)
from wl.sources.base import MissingIdentifierError, ProviderError

if TYPE_CHECKING:
    from pathlib import Path

    from wl.config import Company

SOURCE = RESEARCH
MAX_EVENT_CHARS = 120
_MOVES_THE_VIEW: frozenset[ThesisChange] = frozenset({"strengthened", "weakened", "mixed"})
_JUDGED: frozenset[CheckStatus] = frozenset({"passed", "partly", "failed"})
# the check result a review moving the view this way cannot rest on
_AGAINST: dict[ThesisChange, CheckStatus] = {"strengthened": "failed", "weakened": "passed"}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Grounds(_Strict):
    checks: tuple[str, ...] = ()  # ids of checks judged since the previous review
    event: str | None = Field(default=None, min_length=1)  # a named event no check foresaw


class _Review(_Strict):
    date: date
    change: ThesisChange
    period: str | None = None
    note: str = Field(min_length=1)
    source_url: str | None = None
    grounds: _Grounds | None = None

    @model_validator(mode="after")
    def _grounds_only_when_the_view_moves(self) -> Self:
        named = self.grounds is not None and bool(self.grounds.checks or self.grounds.event)
        if self.change in _MOVES_THE_VIEW and not named:
            msg = (
                f"review {self.date}: change {self.change} needs grounds: checks judged since "
                "the previous review, an event, or both"
            )
            raise ValueError(msg)
        if self.change not in _MOVES_THE_VIEW and self.grounds is not None:
            msg = f"review {self.date}: change {self.change} takes no grounds"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _each_check_cited_once(self) -> Self:
        cited = self.grounds.checks if self.grounds else ()
        twice = sorted({i for i in cited if cited.count(i) > 1})
        if twice:
            msg = f"review {self.date}: grounds name check {', '.join(twice)} twice"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _event_on_one_sourced_line(self) -> Self:
        event = self.grounds.event if self.grounds else None
        if event is None:
            return self
        if "\n" in event or len(event) > MAX_EVENT_CHARS:
            msg = (
                f"review {self.date}: grounds.event is one line of at most {MAX_EVENT_CHARS} "
                "characters"
            )
            raise ValueError(msg)
        if self.source_url is None:
            msg = f"review {self.date}: grounds.event needs the review's source_url"
            raise ValueError(msg)
        return self


class _Check(_Strict):
    id: str = Field(pattern=r"^[a-z0-9-]+$")
    added: date  # the day the check was written
    question: str = Field(min_length=1)
    due: date | None = None
    status: CheckStatus = "open"
    result: str | None = None
    judged: date | None = None

    @model_validator(mode="before")
    @classmethod
    def _added_is_given(cls, data: object) -> object:
        """Name the check that lacks `added` (pydantic's own error gives only its index)."""
        fields = _as_fields(data)
        if fields is not None and "added" not in fields:
            msg = f"check {fields.get('id')}: needs added, the day it was written"
            raise ValueError(msg)
        return data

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

    @model_validator(mode="after")
    def _added_before_it_falls_due_or_is_judged(self) -> Self:
        if self.due is not None and self.added > self.due:
            msg = f"check {self.id}: added {self.added} is after its due date {self.due}"
            raise ValueError(msg)
        if self.judged is not None and self.added > self.judged:
            msg = f"check {self.id}: added {self.added} is after the day it was judged"
            raise ValueError(msg)
        return self


class _Challenge(_Strict):
    date: date
    verdict: Verdict  # the verdict challenged
    outcome: ChallengeOutcome
    note: str = Field(min_length=1)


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
    challenges: tuple[_Challenge, ...] = ()
    events: tuple[_Event, ...] = ()

    @model_validator(mode="after")
    def _one_review_a_day_oldest_first(self) -> Self:
        if not _oldest_first_one_a_day([review.date for review in self.reviews]):
            msg = "reviews must be oldest first, at most one a day"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _one_challenge_a_day_oldest_first(self) -> Self:
        if not _oldest_first_one_a_day([challenge.date for challenge in self.challenges]):
            msg = "challenges must be oldest first, at most one a day"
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

    @model_validator(mode="after")
    def _grounds_are_checks_judged_since_the_previous_review(self) -> Self:
        checks = {check.id: check for check in self.checks}
        previous: date | None = None
        for review in self.reviews:
            for check_id in review.grounds.checks if review.grounds else ():
                problem = _why_not_grounds(review, check_id, checks.get(check_id), previous)
                if problem is not None:
                    msg = f"review {review.date}: {problem}"
                    raise ValueError(msg)
            previous = review.date
        return self


def _oldest_first_one_a_day(days: list[date]) -> bool:
    return all(earlier < later for earlier, later in pairwise(days))


def _why_not_grounds(
    review: _Review, check_id: str, check: _Check | None, previous: date | None
) -> str | None:
    """Why a check the review cites cannot ground its move, or None when it can."""
    if check is None:
        return f"grounds check {check_id} is not in the file"
    if check.status not in _JUDGED or check.judged is None:
        return f"grounds check {check_id} is {check.status}, not judged passed, partly or failed"
    if check.judged > review.date or (previous is not None and check.judged <= previous):
        window = f"after the previous review ({previous}) and " if previous else ""
        return f"grounds check {check_id} was judged on {check.judged}, not {window}by this one"
    if check.added >= check.judged:
        return (
            f"grounds check {check_id} was added on the day it was judged ({check.judged}), "
            "so it foresaw nothing"
        )
    if _AGAINST.get(review.change) == check.status:
        return f"a {review.change} review cites the {check.status} check {check_id}"
    return None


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
        reviews=tuple(_review(slug, review) for review in note.reviews),
        grounds=tuple(
            ReviewGround(slug=slug, date=review.date, check_id=check_id)
            for review in note.reviews
            for check_id in (review.grounds.checks if review.grounds else ())
        ),
        checks=tuple(Check(slug=slug, **check.model_dump()) for check in note.checks),
        challenges=tuple(Challenge(slug=slug, **c.model_dump()) for c in note.challenges),
        events=tuple(_event(slug, event) for event in note.events),
    )


def _as_fields(data: object) -> dict[str, object] | None:
    """Return a YAML mapping's fields, or None for anything else."""
    return cast("dict[str, object]", data) if isinstance(data, dict) else None


def _review(slug: str, review: _Review) -> Review:
    event = review.grounds.event if review.grounds else None
    return Review(slug=slug, grounds_event=event, **review.model_dump(exclude={"grounds"}))


def _event(slug: str, event: _Event) -> CalendarEvent:
    return CalendarEvent(
        slug=slug, source=SOURCE, kind=event.kind, date=event.date, title=event.title,
        confirmed=event.confirmed, url=event.source_url,
    )  # fmt: skip
