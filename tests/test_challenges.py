from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
import yaml

from wl.mcp_server import SignalFilter, score_of, signals_of
from wl.models import Challenge, ChallengeOutcome, ResearchNote
from wl.sources.base import ProviderError
from wl.sources.research import parse_note

from .conftest import with_industry, with_notes
from .test_scores import figures, with_peers

if TYPE_CHECKING:
    from wl.store import Row, Store

EXAMPLE = Path(__file__).parents[1] / "research.example" / "acme.yaml"
BEFORE = date(2026, 12, 15)
CROSSED = date(2026, 12, 16)  # the day ACME's verdict moved from hold to buy
TODAY = date(2026, 12, 18)
PEERS_MOVE = 25 * 0.15 * 1.0 / 0.55  # the peers part from 0 to +1 at weight 0.15 of 0.55: +6.8
CHALLENGE_DUE = (
    "Verdict moved from hold to buy on 16 Dec 2026 (peers +6.8 points); no bear-case review since"
)


# ---------------------------------------------------------------- helpers
def log_day(store: Store, as_of: date, score: float, verdict: str | None, **parts: float) -> None:
    """Log ACME's score on a day as a refresh would, each part at its weight in WEIGHTS."""
    store.query(
        "INSERT INTO score_log (as_of, slug, score, verdict, gate, coverage_pct, held, buy_from, "
        "sell_to, logged_at, ruleset) "
        "VALUES (?, 'acme', ?, ?, NULL, 55, FALSE, 65, 35, now(), 'established')",
        [as_of, score, verdict],
    )
    for part, value in parts.items():
        store.query(
            "INSERT INTO score_part_log VALUES (?, 'acme', ?, ?, ?, NULL, 4, now())",
            [as_of, part, value, WEIGHTS[part]],
        )


WEIGHTS = {"thesis": 0.3, "peers": 0.15, "strength": 0.1, "history": 0.15}


def crossed_to_buy(store: Store) -> None:
    """ACME at hold on 15 Dec, at buy on 16 Dec after its peers part went from 0 to +1."""
    log_day(store, BEFORE, 62.0, "hold", thesis=1.0, peers=0.0, strength=0.5)
    log_day(store, CROSSED, 69.0, "buy", thesis=1.0, peers=1.0, strength=0.5)


def changes(store: Store) -> list[Row]:
    return store.query("SELECT * FROM verdict_changes ORDER BY as_of")


def challenged(on: date, outcome: ChallengeOutcome = "stands") -> Challenge:
    return Challenge(slug="acme", date=on, verdict="buy", outcome=outcome, note="The case.")


def with_challenges(store: Store, *challenges: Challenge) -> None:
    """Load ACME's example notes with these challenges instead of the example's."""
    note = parse_note("acme", EXAMPLE).model_copy(update={"challenges": challenges})
    store.replace_research("acme", [note])


def score_signals(store: Store) -> list[tuple[object, ...]]:
    rows = store.query(
        "SELECT kind, date, standing FROM signals WHERE category = 'score' ORDER BY kind"
    )
    return [tuple(row.values()) for row in rows]


def write_note(tmp_path: Path, **fields: object) -> Path:
    path = tmp_path / "acme.yaml"
    path.write_text(yaml.safe_dump({"thesis": "t", **fields}), encoding="utf-8")
    return path


def a_challenge(day: str, **fields: object) -> dict[str, object]:
    return {"date": day, "verdict": "buy", "outcome": "fragile", "note": "n", **fields}


def fragility(store: Store) -> dict[str, bool]:
    """Log today's scores as a refresh does, and say which of ACME's parts its verdict rests on."""
    store.log_scores()
    rows = store.query("SELECT part, crosses FROM score_fragility WHERE slug = 'acme'")
    return {str(row["part"]): bool(row["crosses"]) for row in rows}


# ---------------------------------------------------------------- verdict changes
def test_a_crossing_names_the_part_that_moved_the_score_most(loaded: Store) -> None:
    crossed_to_buy(loaded)

    (row,) = changes(loaded)

    assert (row["before_as_of"], row["before_verdict"], row["verdict"], row["moved_part"]) == (
        BEFORE, "hold", "buy", "peers",
    )  # fmt: skip
    assert row["moved_points"] == pytest.approx(PEERS_MOVE)


def test_a_part_absent_the_day_before_counts_from_zero(loaded: Store) -> None:
    log_day(loaded, BEFORE, 70.0, "buy", thesis=1.0, strength=0.5)
    # the history part comes in at -2, a part of weight 0.15 among 0.55
    log_day(loaded, CROSSED, 60.0, "hold", thesis=1.0, strength=0.5, history=-2.0)

    (row,) = changes(loaded)

    assert (row["moved_part"], row["moved_points"]) == (
        "history", pytest.approx(-25 * 0.15 * 2 / 0.55),
    )  # fmt: skip


def test_a_verdict_that_held_is_no_crossing(loaded: Store) -> None:
    log_day(loaded, BEFORE, 66.0, "buy", thesis=1.0, peers=0.0)
    log_day(loaded, CROSSED, 72.0, "buy", thesis=1.0, peers=1.0)

    assert changes(loaded) == []


def test_a_companys_first_logged_day_is_no_crossing(loaded: Store) -> None:
    log_day(loaded, CROSSED, 69.0, "buy", thesis=1.0, peers=1.0)

    assert changes(loaded) == []


def test_a_day_without_a_verdict_is_no_crossing(loaded: Store) -> None:
    log_day(loaded, BEFORE, 62.0, None, thesis=1.0)
    log_day(loaded, CROSSED, 69.0, "buy", thesis=1.0, peers=1.0)

    assert changes(loaded) == []


# ---------------------------------------------------------------- fragility
def test_a_buy_resting_on_one_part_crosses_without_it(loaded: Store, tmp_path: Path) -> None:
    with_notes(loaded, "strengthened")  # thesis +2: 27 of the score's 87.6 points over 50
    with_industry(loaded, tmp_path)
    with_peers(loaded, 20.0, 24.444, 30.0)  # buy from 75 (not settled)

    assert fragility(loaded) == {"thesis": True, "peers": False, "strength": False}


def test_a_verdict_that_survives_any_one_part_crosses_nowhere(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded, "open")  # thesis +0.5
    with_industry(loaded, tmp_path)
    with_peers(loaded, 15.0, 18.333, 22.0)  # at the median: a hold of 58

    assert fragility(loaded) == {"thesis": False, "peers": False, "strength": False}


def test_the_score_without_a_part_is_the_score_less_its_points(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded, "strengthened")
    with_industry(loaded, tmp_path)
    with_peers(loaded, 20.0, 24.444, 30.0)
    loaded.log_scores()

    (row,) = loaded.query(
        "SELECT f.score_without, s.score FROM score_fragility AS f JOIN scores AS s USING (slug) "
        "WHERE f.part = 'thesis'"
    )

    assert row["score_without"] == pytest.approx(float(str(row["score"])) - 25 * 0.3 * 2 / 0.55)


def test_fragility_is_kept_for_each_logged_day(loaded: Store) -> None:
    crossed_to_buy(loaded)

    rows = loaded.query(
        "SELECT as_of, crosses FROM score_fragility WHERE part = 'peers' ORDER BY as_of"
    )

    # on 16 Dec the buy of 69 rests on the peers part's 6.8 points; on 15 Dec it had none
    assert [(row["as_of"], row["crosses"]) for row in rows] == [(BEFORE, False), (CROSSED, True)]


# ---------------------------------------------------------------- peer sensitivity
def sensitivity(store: Store) -> Row:
    (row,) = store.query("SELECT * FROM peer_sensitivity WHERE slug = 'acme'")
    return row


def test_one_peer_left_out_gives_the_lowest_and_highest_median(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded)
    with_industry(loaded, tmp_path)
    with_peers(loaded, 20.0, 24.444, 30.0)  # pairs: 22.222, 25 and 27.222

    row = sensitivity(loaded)

    assert (row["peers"], row["median_low"], row["median_high"]) == (
        3, pytest.approx(22.222), pytest.approx(27.222),
    )  # fmt: skip


def test_the_peer_sensitivity_names_the_peer_behind_each_median(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded)
    with_industry(loaded, tmp_path)
    with_peers(loaded, 20.0, 24.444, 30.0)

    row = sensitivity(loaded)

    assert (row["low_without"], row["high_without"]) == ("C", "A")


def test_the_company_is_set_against_each_median(loaded: Store, tmp_path: Path) -> None:
    with_notes(loaded)
    with_industry(loaded, tmp_path)
    with_peers(loaded, 20.0, 24.444, 30.0)  # ACME at 18.333

    row = sensitivity(loaded)

    assert (row["relative_low_pct"], row["relative_high_pct"]) == (
        pytest.approx((18.333 / 22.222 - 1) * 100, abs=0.01),
        pytest.approx((18.333 / 27.222 - 1) * 100, abs=0.01),
    )


def test_an_excluded_peer_is_never_left_out(loaded: Store, tmp_path: Path) -> None:
    with_notes(loaded)
    peers = [{"name": n, "yahoo": n} for n in "ABC"]
    with_industry(loaded, tmp_path, peers=[*peers, {"name": "D", "yahoo": "D", "exclude": "x"}])
    with_peers(loaded, 20.0, 24.444, 30.0)
    loaded.upsert_listing_figures([figures("D", 10.0)])

    assert sensitivity(loaded)["median_high"] == pytest.approx(27.222)


def test_a_company_on_the_aggregated_average_has_no_peer_sensitivity(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded)
    with_industry(loaded, tmp_path)
    with_peers(loaded, 20.0, 24.444, 30.0, company=9.0)  # untrusted: no peer comparison

    assert loaded.query("SELECT * FROM peer_sensitivity") == []


# ---------------------------------------------------------------- the research file
def test_the_example_file_has_a_challenge() -> None:
    note = parse_note("acme", EXAMPLE)

    assert [(c.date, c.verdict, c.outcome) for c in note.challenges] == [
        (date(2026, 11, 10), "sell", "stands"),
    ]


@pytest.mark.parametrize(
    ("challenges", "error"),
    [
        pytest.param([a_challenge("2026-12-18", outcome="wrong")], "outcome", id="outcome"),
        pytest.param([a_challenge("2026-12-18", verdict="strong buy")], "verdict", id="verdict"),
        pytest.param([a_challenge("2026-12-18", note="")], "note", id="no-note"),
        pytest.param(
            [a_challenge("2026-12-18"), a_challenge("2026-12-18")], "one a day", id="two-a-day"
        ),
        pytest.param(
            [a_challenge("2026-12-18"), a_challenge("2026-12-17")], "oldest first", id="order"
        ),
    ],
)
def test_a_bad_challenge_names_the_problem(
    tmp_path: Path, challenges: list[dict[str, object]], error: str
) -> None:
    path = write_note(tmp_path, challenges=challenges)

    with pytest.raises(ProviderError, match=error):
        parse_note("acme", path)


def test_a_reload_replaces_the_challenges(loaded: Store) -> None:
    with_challenges(loaded, challenged(date(2026, 12, 17)), challenged(date(2026, 12, 18)))
    with_challenges(loaded, challenged(date(2026, 12, 19), "fragile"))

    found = loaded.query("SELECT slug, date, verdict, outcome, note FROM raw_challenges")

    assert found == [
        {"slug": "acme", "date": date(2026, 12, 19), "verdict": "buy", "outcome": "fragile",
         "note": "The case."},
    ]  # fmt: skip


def test_deleting_a_company_drops_its_challenges(loaded: Store) -> None:
    with_challenges(loaded, challenged(CROSSED))

    loaded.delete_company("acme")

    assert loaded.query("SELECT * FROM raw_challenges") == []


# ---------------------------------------------------------------- signals
def test_a_crossing_stands_as_challenge_due(loaded: Store) -> None:
    crossed_to_buy(loaded)

    assert score_signals(loaded) == [("challenge_due", CROSSED, True)]


def test_challenge_due_says_what_moved(loaded: Store) -> None:
    crossed_to_buy(loaded)

    (row,) = loaded.query("SELECT title FROM signals WHERE kind = 'challenge_due'")

    assert row["title"] == CHALLENGE_DUE


@pytest.mark.parametrize(
    ("on", "kinds"),
    [
        pytest.param(BEFORE, [("challenge_due", CROSSED, True)], id="before-the-crossing"),
        pytest.param(CROSSED, [], id="on-its-day"),
        pytest.param(TODAY, [], id="after-it"),
    ],
)
def test_a_challenge_dated_on_or_after_the_crossing_clears_it(
    loaded: Store, on: date, kinds: list[tuple[object, ...]]
) -> None:
    crossed_to_buy(loaded)
    with_challenges(loaded, challenged(on))

    assert score_signals(loaded) == kinds


def test_only_the_latest_crossing_waits_for_a_challenge(loaded: Store) -> None:
    crossed_to_buy(loaded)
    with_challenges(loaded, challenged(CROSSED))
    log_day(loaded, TODAY, 60.0, "hold", thesis=1.0, peers=0.0, strength=0.5)

    assert score_signals(loaded) == [("challenge_due", TODAY, True)]


@pytest.mark.parametrize(
    ("outcome", "kinds"),
    [
        pytest.param("fragile", [("verdict_fragile", CROSSED, True)], id="fragile"),
        pytest.param("artefact", [("verdict_fragile", CROSSED, True)], id="artefact"),
        pytest.param("stands", [], id="stands"),
    ],
)
def test_a_challenge_that_finds_the_verdict_fragile_keeps_it_in_view(
    loaded: Store, outcome: ChallengeOutcome, kinds: list[tuple[object, ...]]
) -> None:
    crossed_to_buy(loaded)
    with_challenges(loaded, challenged(TODAY, outcome))

    assert score_signals(loaded) == kinds


def test_the_latest_challenge_decides(loaded: Store) -> None:
    crossed_to_buy(loaded)
    with_challenges(loaded, challenged(CROSSED, "fragile"), challenged(TODAY, "stands"))

    assert score_signals(loaded) == []


def test_verdict_fragile_gives_the_outcome_and_the_note(loaded: Store) -> None:
    crossed_to_buy(loaded)
    with_challenges(loaded, challenged(TODAY, "artefact"))

    (row,) = loaded.query("SELECT title FROM signals WHERE kind = 'verdict_fragile'")

    assert row["title"] == (
        "The bear-case review of 18 Dec 2026 found the buy an artefact: The case."
    )


def test_both_signals_come_through_the_tool(loaded: Store) -> None:
    crossed_to_buy(loaded)
    euro_co = ResearchNote(
        slug="euro-co", thesis="t", reviews=(), grounds=(), checks=(), events=(),
        challenges=(challenged(TODAY, "fragile").model_copy(update={"slug": "euro-co"}),),
    )  # fmt: skip
    loaded.replace_research("euro-co", [euro_co])
    loaded.query(
        "INSERT INTO score_log SELECT as_of, 'euro-co', score, verdict, gate, coverage_pct, held, "
        "buy_from, sell_to, logged_at, ruleset FROM score_log WHERE slug = 'acme'"
    )

    rows = signals_of(loaded, SignalFilter(category="score", days=1, ahead=0), TODAY)

    assert [(r["slug"], r["kind"]) for r in rows] == [
        ("acme", "challenge_due"), ("euro-co", "verdict_fragile"),
    ]  # fmt: skip


# ---------------------------------------------------------------- the score tool
def test_the_score_tool_shows_how_fragile_the_score_is(loaded: Store, tmp_path: Path) -> None:
    with_notes(loaded, "strengthened")
    with_industry(loaded, tmp_path)
    with_peers(loaded, 20.0, 24.444, 30.0)
    loaded.log_scores()

    detail = score_of(loaded, "acme")

    fragile = cast("list[Row]", detail["fragility"])
    assert [(row["part"], row["crosses"]) for row in fragile] == [
        ("thesis", True), ("peers", False), ("strength", False),
    ]  # fmt: skip


def test_the_score_tool_shows_how_far_one_peer_moves_the_median(
    loaded: Store, tmp_path: Path
) -> None:
    with_notes(loaded, "strengthened")
    with_industry(loaded, tmp_path)
    with_peers(loaded, 20.0, 24.444, 30.0)

    detail = score_of(loaded, "acme")

    assert cast("Row", detail["peer_sensitivity"])["high_without"] == "A"
