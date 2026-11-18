from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
import yaml
from mcp.server.mcpserver.exceptions import ToolError

from wl.mcp_server import SignalFilter, research_of, signals_of, thesis_of
from wl.models import CalendarEvent, ResearchNote, Review
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.research import ResearchProvider, parse_note

from .conftest import make_company

if TYPE_CHECKING:
    from wl.store import Row, Store

EXAMPLE = Path(__file__).parents[1] / "research.example"
TODAY = date(2026, 11, 18)


def example() -> ResearchNote:
    return parse_note("acme", EXAMPLE / "acme.yaml")


def write_note(tmp_path: Path, content: dict[str, object]) -> Path:
    path = tmp_path / "acme.yaml"
    path.write_text(yaml.safe_dump(content), encoding="utf-8")
    return path


def review(day: str, change: str = "unchanged") -> dict[str, object]:
    return {"date": day, "change": change, "note": f"round of {day}"}


def with_reviews(*reviews: dict[str, object]) -> ResearchNote:
    """Return the example note with these reviews instead of its own."""
    built = tuple(
        Review.model_validate({"slug": "acme", "period": None, "source_url": None, **r})
        for r in reviews
    )
    return example().model_copy(update={"reviews": built})


def results_on(day: date) -> CalendarEvent:
    return CalendarEvent(
        slug="acme", source="yahoo", kind="results", date=day, title="Results",
        confirmed=False, url="https://example.com/r",
    )  # fmt: skip


def rows(value: object) -> list[Row]:
    """Narrow a tool result field to its list of rows."""
    assert isinstance(value, list)
    return cast("list[Row]", value)


def research_row(store: Store) -> Row:
    (row,) = store.query("SELECT * FROM research WHERE slug = 'acme'")
    return row


def kinds(store: Store) -> list[tuple[object, ...]]:
    rows = store.query(
        "SELECT kind, date, standing FROM signals WHERE category = 'research' ORDER BY date, kind"
    )
    return [tuple(row.values()) for row in rows]


# ---------------------------------------------------------------- the file
def test_the_example_file_loads() -> None:
    note = example()
    assert note.thesis.startswith("Orders recover in 2027")
    assert [(r.date, r.change) for r in note.reviews] == [
        (date(2026, 10, 10), "first review"),
        (date(2026, 11, 7), "weakened"),
        (date(2026, 11, 17), "unchanged"),
    ]
    assert [(c.id, c.status) for c in note.checks] == [
        ("q4-orders", "open"), ("cash-conversion", "open"), ("q3-margin", "passed"),
    ]  # fmt: skip
    results, day = note.events
    assert (results.kind, results.confirmed, results.source) == ("results", True, "research")
    assert (day.kind, day.confirmed, day.url) == ("event", False, None)


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"reviews": [review("2026-11-07"), review("2026-10-10")]}, "oldest first"),
        ({"reviews": [review("2026-11-07"), review("2026-11-07")]}, "one a day"),
        ({"reviews": [review("2026-11-07", "better")]}, "change"),
        ({"checks": [{"id": "a", "question": "q"}, {"id": "a", "question": "r"}]}, "unique: a"),
        ({"checks": [{"id": "a", "question": "q", "status": "passed"}]}, "needs a result"),
        ({"checks": [{"id": "a", "question": "q", "judged": "2026-11-07"}]}, "no judged date"),
        ({"checks": [{"id": "Has Spaces", "question": "q"}]}, "pattern"),
        ({"events": [{"date": "2027-02-12", "title": "t", "kind": "party"}]}, "kind"),
        ({"view": "strengthened"}, "Extra inputs"),  # the view is derived, never typed
    ],
)
def test_a_bad_file_names_its_path_and_the_problem(
    tmp_path: Path, change: dict[str, object], error: str
) -> None:
    path = write_note(tmp_path, {"thesis": "t", **change})
    with pytest.raises(ProviderError, match=error) as raised:
        parse_note("acme", path)
    assert str(path) in str(raised.value)


def test_the_provider_reads_the_company_file(tmp_path: Path) -> None:
    write_note(tmp_path, {"thesis": "t", "reviews": [review("2026-11-07", "mixed")]})
    (note,) = ResearchProvider(tmp_path).fetch(make_company())
    assert (note.slug, note.thesis, note.reviews[0].change) == ("acme", "t", "mixed")


def test_a_company_without_a_file_is_skipped(tmp_path: Path) -> None:
    with pytest.raises(MissingIdentifierError, match=r"research\.example"):
        ResearchProvider(tmp_path).fetch(make_company())


# ---------------------------------------------------------------- store and views
def test_the_view_is_carried_through_unchanged_rounds(loaded: Store) -> None:
    loaded.replace_research("acme", [example()])
    row = research_row(loaded)
    assert (row["view"], row["view_since"], row["last_review"], row["last_change"]) == (
        "weakened", date(2026, 11, 7), date(2026, 11, 17), "unchanged",
    )  # fmt: skip
    assert (row["reviews"], row["open_checks"], row["next_check_due"]) == (
        3, 2, date(2027, 2, 12),
    )  # fmt: skip


def test_the_view_is_open_until_a_review_moves_it(loaded: Store) -> None:
    loaded.replace_research("acme", [with_reviews(review("2026-10-10", "first review"))])
    assert research_row(loaded)["view"] == "open"


def test_a_reload_replaces_the_notes_and_their_dates(loaded: Store) -> None:
    loaded.replace_research("acme", [example()])
    loaded.replace_research("acme", [example().model_copy(update={"checks": (), "events": ()})])
    assert research_row(loaded)["open_checks"] == 0
    assert loaded.query("SELECT * FROM raw_calendar WHERE source = 'research'") == []


def test_a_confirmed_date_replaces_yahoos_estimate_nearby(loaded: Store) -> None:
    yahoo = [results_on(date(2027, 2, 4)), results_on(date(2026, 11, 5))]
    loaded.replace_upcoming_calendar("acme", "yahoo", yahoo, date(2026, 1, 1))
    loaded.replace_research("acme", [example()])
    rows = loaded.query("SELECT date, source FROM calendar WHERE kind = 'results' ORDER BY date")
    assert [(r["date"], r["source"]) for r in rows] == [
        (date(2026, 11, 5), "yahoo"),  # the past report, far from our February date
        (date(2027, 2, 12), "research"),
    ]


def test_deleting_a_company_drops_its_notes(loaded: Store) -> None:
    loaded.replace_research("acme", [example()])
    loaded.delete_company("acme")
    for table in ("raw_theses", "raw_reviews", "raw_checks", "raw_calendar"):
        assert loaded.query(f"SELECT * FROM {table}") == []  # noqa: S608


# ---------------------------------------------------------------- signals
def test_reviews_that_move_the_view_and_checks_falling_due_are_signals(loaded: Store) -> None:
    loaded.replace_research("acme", [example()])
    assert kinds(loaded) == [
        ("view_weakened", date(2026, 11, 7), False),
        ("check_due", date(2027, 2, 12), False),
        ("check_due", date(2027, 2, 12), False),
    ]


def test_a_report_after_the_last_review_asks_for_a_review(loaded: Store) -> None:
    # the latest close is 27 Oct 2026: a report on 20 Oct has happened, one on 28 Oct not yet
    loaded.replace_upcoming_calendar(
        "acme", "yahoo", [results_on(date(2026, 10, 20)), results_on(date(2026, 10, 28))],
        date(2026, 1, 1),
    )  # fmt: skip
    loaded.replace_research("acme", [with_reviews(review("2026-10-10", "first review"))])
    (due,) = loaded.query("SELECT * FROM signals WHERE kind = 'review_due'")
    assert (due["date"], due["standing"], due["value"]) == (date(2026, 10, 20), True, 2.0)
    assert due["title"] == (
        "Reported on 20 Oct 2026, after the last review (10 Oct 2026); 2 open checks to judge"
    )
    loaded.replace_research(
        "acme", [with_reviews(review("2026-10-10", "first review"), review("2026-10-21"))]
    )
    assert loaded.query("SELECT * FROM signals WHERE kind = 'review_due'") == []


def test_research_signals_come_through_the_tool(loaded: Store) -> None:
    loaded.replace_research("acme", [example()])
    rows = signals_of(loaded, SignalFilter(category="research", days=30, ahead=90), TODAY)
    assert [(r["kind"], r["date"]) for r in rows] == [
        ("check_due", "2027-02-12"), ("check_due", "2027-02-12"),
        ("view_weakened", "2026-11-07"),
    ]  # fmt: skip


# ---------------------------------------------------------------- tools
def test_research_lists_the_view_and_the_results_days_either_side(loaded: Store) -> None:
    loaded.replace_upcoming_calendar(
        "acme", "yahoo", [results_on(date(2026, 11, 5))], date(2026, 1, 1)
    )
    loaded.replace_research("acme", [example()])
    (row,) = research_of(loaded, None, TODAY)
    assert {k: row[k] for k in ("view", "view_since", "open_checks")} == {
        "view": "weakened", "view_since": "2026-11-07", "open_checks": 2,
    }  # fmt: skip
    assert (row["last_results"], row["next_results"]) == ("2026-11-05", "2027-02-12")
    assert research_of(loaded, ["euro-co"], TODAY) == []


def test_thesis_gives_the_checks_open_first_and_the_reviews_newest_first(loaded: Store) -> None:
    loaded.replace_research("acme", [example()])
    found = thesis_of(loaded, "acme", TODAY)
    assert found["view"] == "weakened"
    assert [c["id"] for c in rows(found["checks"])] == [
        "cash-conversion", "q4-orders", "q3-margin",
    ]  # fmt: skip
    reviews = rows(found["reviews"])
    assert [r["date"] for r in reviews] == ["2026-11-17", "2026-11-07", "2026-10-10"]
    assert [(e["date"], e["kind"]) for e in rows(found["upcoming"])] == [
        ("2027-02-12", "results"), ("2027-03-03", "event"),
    ]  # fmt: skip


def test_thesis_says_how_to_add_missing_notes(loaded: Store) -> None:
    with pytest.raises(ToolError, match=r"add research/<slug>\.yaml"):
        thesis_of(loaded, "acme", TODAY)
    with pytest.raises(ToolError, match="unknown slug"):
        thesis_of(loaded, "xyz", TODAY)
