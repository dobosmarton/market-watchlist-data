from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, cast

import duckdb
import pytest
import yaml
from mcp.server.mcpserver.exceptions import ToolError

from wl.mcp_server import SignalFilter, research_of, signals_of, thesis_of
from wl.models import CalendarEvent, ResearchNote, Review, ReviewGround
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.research import ResearchProvider, parse_note
from wl.store import Store

from .conftest import make_company

if TYPE_CHECKING:
    from wl.settings import Settings
    from wl.store import Row

    from .conftest import Fields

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


FIRST = review("2026-10-10", "first review")


def moved(change: str = "weakened", **grounds: object) -> dict[str, object]:
    """Return the round after the first, moving the view on these grounds."""
    return {
        **review("2026-11-07", change), "source_url": "https://example.com/q3", "grounds": grounds,
    }  # fmt: skip


def check(check_id: str, status: str = "failed", **fields: object) -> dict[str, object]:
    """Return a check added on the first round's day and, unless open, judged on the next."""
    judged = {} if status == "open" else {"result": "r", "judged": "2026-11-07"}
    return {
        "id": check_id, "question": "q", "added": "2026-10-10", "status": status, **judged,
        **fields,
    }  # fmt: skip


def grounded(*reviews: dict[str, object]) -> Fields:
    """Return a file with these reviews, by default a view moved on the failed q3-orders."""
    return {
        "thesis": "t",
        "reviews": list(reviews or (FIRST, moved(checks=["q3-orders"]))),
        "checks": [check("q3-orders")],
    }


def with_reviews(*reviews: dict[str, object]) -> ResearchNote:
    """Return the example note with these reviews instead of its own."""
    built = tuple(
        Review.model_validate(
            {"slug": "acme", "period": None, "source_url": None, "grounds_event": None, **r}
        )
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
    assert [(c.id, c.added, c.status) for c in note.checks] == [
        ("q4-orders", date(2026, 11, 7), "open"),
        ("cash-conversion", date(2026, 10, 10), "open"),
        ("q3-margin", date(2026, 10, 10), "passed"),
        ("q3-orders", date(2026, 10, 10), "failed"),
    ]
    cited = ReviewGround(slug="acme", date=date(2026, 11, 7), check_id="q3-orders")
    assert (note.reviews[1].grounds_event, note.grounds) == ("Order guide cut", (cited,))
    results, day = note.events
    assert (results.kind, results.confirmed, results.source) == ("results", True, "research")
    assert (day.kind, day.confirmed, day.url) == ("event", False, None)


def a_check(check_id: str, **fields: object) -> dict[str, object]:
    return {"id": check_id, "question": "q", "added": "2026-10-10", **fields}


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"reviews": [review("2026-11-07"), review("2026-10-10")]}, "oldest first"),
        ({"reviews": [review("2026-11-07"), review("2026-11-07")]}, "one a day"),
        ({"reviews": [review("2026-11-07", "better")]}, "change"),
        ({"checks": [a_check("a"), a_check("a", question="r")]}, "unique: a"),
        ({"checks": [a_check("a", status="passed")]}, "needs a result"),
        ({"checks": [a_check("a", judged="2026-11-07")]}, "no judged date"),
        ({"checks": [a_check("Has Spaces")]}, "pattern"),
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


@pytest.mark.parametrize(
    ("changed", "error"),
    [
        pytest.param(
            {"reviews": [FIRST, review("2026-11-07", "weakened")]},
            "review 2026-11-07: change weakened needs grounds",
            id="1-moved-without-grounds",
        ),
        pytest.param(
            {"reviews": [FIRST, moved()]},
            "review 2026-11-07: change weakened needs grounds",
            id="1-moved-on-empty-grounds",
        ),
        pytest.param(
            {"reviews": [FIRST, {**review("2026-11-07"), "grounds": {"event": "e"}}]},
            "review 2026-11-07: change unchanged takes no grounds",
            id="1-unchanged-with-grounds",
        ),
        pytest.param(
            {"reviews": [FIRST, moved(checks=["q9"])]},
            "review 2026-11-07: grounds check q9 is not in the file",
            id="2-unknown-check",
        ),
        pytest.param(
            {"checks": [check("q3-orders", "open")]},
            "review 2026-11-07: grounds check q3-orders is open",
            id="2-check-not-judged",
        ),
        pytest.param(
            {"checks": [check("q3-orders", added="2026-09-01", judged="2026-10-10")]},
            "review 2026-11-07: grounds check q3-orders was judged on 2026-10-10, not after the "
            "previous review",
            id="2-judged-by-the-previous-review",
        ),
        pytest.param(
            {"checks": [check("q3-orders", judged="2026-11-08")]},
            "review 2026-11-07: grounds check q3-orders was judged on 2026-11-08, not after the "
            "previous review",
            id="2-judged-after-this-review",
        ),
        pytest.param(
            {"reviews": [FIRST, moved(checks=["q3-orders", "q3-orders"])]},
            "review 2026-11-07: grounds name check q3-orders twice",
            id="2-cited-twice",
        ),
        pytest.param(
            {"checks": [check("q3-orders", added="2026-11-07")]},
            "review 2026-11-07: grounds check q3-orders was added on the day it was judged",
            id="3-added-the-day-it-was-judged",
        ),
        pytest.param(
            {"reviews": [FIRST, moved("strengthened", checks=["q3-orders"])]},
            "review 2026-11-07: a strengthened review cites the failed check q3-orders",
            id="4-strengthened-on-a-failed-check",
        ),
        pytest.param(
            {"checks": [check("q3-orders", "passed")]},
            "review 2026-11-07: a weakened review cites the passed check q3-orders",
            id="4-weakened-on-a-passed-check",
        ),
        pytest.param(
            {"reviews": [FIRST, moved(event="x" * 121)]},
            "review 2026-11-07: grounds.event is one line of at most 120 characters",
            id="5-event-too-long",
        ),
        pytest.param(
            {"reviews": [FIRST, moved(event="Guide cut\nand more")]},
            "review 2026-11-07: grounds.event is one line of at most 120 characters",
            id="5-event-on-two-lines",
        ),
        pytest.param(
            {"reviews": [FIRST, {**review("2026-11-07", "mixed"), "grounds": {"event": "e"}}]},
            "review 2026-11-07: grounds.event needs the review's source_url",
            id="5-event-without-a-source",
        ),
        pytest.param(
            {"checks": [check("q3-orders"), {"id": "q4-orders", "question": "q"}]},
            "check q4-orders: needs added",
            id="6-check-without-added",
        ),
        pytest.param(
            {"checks": [check("q3-orders"), check("q4-orders", "open", due="2026-10-01")]},
            "check q4-orders: added 2026-10-10 is after its due date",
            id="6-added-after-due",
        ),
        pytest.param(
            {"checks": [check("q3-orders"), check("q3-margin", "passed", added="2026-11-08")]},
            "check q3-margin: added 2026-11-08 is after the day it was judged",
            id="6-added-after-judged",
        ),
    ],
)
def test_a_file_breaking_a_grounds_rule_names_the_review_or_check(
    tmp_path: Path, changed: Fields, error: str
) -> None:
    path = write_note(tmp_path, {**grounded(), **changed})
    with pytest.raises(ProviderError, match=error):
        parse_note("acme", path)


@pytest.mark.parametrize(
    ("moving", "found"),
    [
        pytest.param(moved(checks=["q3-orders"]), (None, ("q3-orders",)), id="checks-alone"),
        pytest.param(moved(event="Order guide cut"), ("Order guide cut", ()), id="event-alone"),
    ],
)
def test_a_view_moved_on_checks_alone_or_an_event_alone_loads(
    tmp_path: Path, moving: Fields, found: tuple[object, ...]
) -> None:
    path = write_note(tmp_path, grounded(FIRST, moving))
    note = parse_note("acme", path)
    assert (note.reviews[1].grounds_event, tuple(g.check_id for g in note.grounds)) == found


def test_the_provider_reads_the_company_file(tmp_path: Path) -> None:
    write_note(tmp_path, grounded())
    (note,) = ResearchProvider(tmp_path).fetch(make_company())
    assert (note.slug, note.thesis, note.reviews[1].change) == ("acme", "t", "weakened")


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


def test_a_reload_keeps_only_the_new_grounds(loaded: Store) -> None:
    loaded.replace_research("acme", [example()])
    regrounded = (ReviewGround(slug="acme", date=date(2026, 11, 7), check_id="q3-margin"),)
    loaded.replace_research("acme", [example().model_copy(update={"grounds": regrounded})])
    found = loaded.query("SELECT slug, date, check_id FROM raw_review_grounds")
    assert found == [{"slug": "acme", "date": date(2026, 11, 7), "check_id": "q3-margin"}]


def test_a_store_made_before_grounds_gets_their_columns(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True)
    with duckdb.connect(str(settings.db_path)) as con:
        con.execute("CREATE TABLE raw_reviews (slug VARCHAR, date DATE, fetched_at TIMESTAMP)")
        con.execute("CREATE TABLE raw_checks (slug VARCHAR, id VARCHAR, fetched_at TIMESTAMP)")
    with Store.open(settings) as store:
        found = store.query(
            "SELECT table_name, column_name FROM duckdb_columns() "
            "WHERE column_name IN ('added', 'grounds_event') ORDER BY table_name"
        )
    assert [tuple(row.values()) for row in found] == [
        ("raw_checks", "added"), ("raw_reviews", "grounds_event"),
    ]  # fmt: skip


def grounded_on(event: str | None, *check_ids: str) -> ResearchNote:
    """Return the example note, its view weakened on 7 Nov 2026 on these grounds."""
    note = example()
    first, weakened, unchanged = note.reviews
    on = weakened.model_copy(update={"grounds_event": event})
    cited = tuple(ReviewGround(slug="acme", date=on.date, check_id=c) for c in check_ids)
    return note.model_copy(update={"reviews": (first, on, unchanged), "grounds": cited})


@pytest.mark.parametrize(
    ("event", "check_ids", "text"),
    [
        pytest.param(None, ["q3-orders"], "1 check judged (q3-orders failed)", id="a-check"),
        pytest.param(
            None,
            ["q3-orders", "q3-margin"],
            "2 checks judged (q3-orders failed, q3-margin passed)",
            id="checks",
        ),
        pytest.param("Order guide cut", [], "an event: Order guide cut", id="an-event"),
        pytest.param(
            "Order guide cut",
            ["q3-orders"],
            "1 check judged (q3-orders failed); and an event: Order guide cut",
            id="both",
        ),
    ],
)
def test_the_view_says_what_it_rests_on(
    loaded: Store, event: str | None, check_ids: list[str], text: str
) -> None:
    loaded.replace_research("acme", [grounded_on(event, *check_ids)])
    assert research_row(loaded)["view_grounds"] == text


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
    tables = ("raw_theses", "raw_reviews", "raw_checks", "raw_review_grounds", "raw_calendar")
    for table in tables:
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
        "cash-conversion", "q4-orders", "q3-margin", "q3-orders",
    ]  # fmt: skip
    reviews = rows(found["reviews"])
    assert [r["date"] for r in reviews] == ["2026-11-17", "2026-11-07", "2026-10-10"]
    assert [(e["date"], e["kind"]) for e in rows(found["upcoming"])] == [
        ("2027-02-12", "results"), ("2027-03-03", "event"),
    ]  # fmt: skip


def test_thesis_gives_each_reviews_grounds(loaded: Store) -> None:
    loaded.replace_research("acme", [example()])
    reviews = rows(thesis_of(loaded, "acme", TODAY)["reviews"])
    assert [r["grounds"] for r in reviews] == [
        None, {"checks": ["q3-orders"], "event": "Order guide cut"}, None,
    ]  # fmt: skip


def test_thesis_gives_the_day_each_check_was_added(loaded: Store) -> None:
    loaded.replace_research("acme", [example()])
    checks = rows(thesis_of(loaded, "acme", TODAY)["checks"])
    assert [(c["id"], c["added"]) for c in checks] == [
        ("cash-conversion", "2026-10-10"), ("q4-orders", "2026-11-07"),
        ("q3-margin", "2026-10-10"), ("q3-orders", "2026-10-10"),
    ]  # fmt: skip


def test_thesis_says_what_the_view_rests_on(loaded: Store) -> None:
    loaded.replace_research("acme", [example()])
    assert thesis_of(loaded, "acme", TODAY)["view_grounds"] == (
        "1 check judged (q3-orders failed); and an event: Order guide cut"
    )


def test_thesis_says_how_to_add_missing_notes(loaded: Store) -> None:
    with pytest.raises(ToolError, match=r"add research/<slug>\.yaml"):
        thesis_of(loaded, "acme", TODAY)
    with pytest.raises(ToolError, match="unknown slug"):
        thesis_of(loaded, "xyz", TODAY)
