from __future__ import annotations

from datetime import date
from functools import partial
from typing import TYPE_CHECKING

import httpx
import pytest
import respx

from wl.config import Company, Watchlist
from wl.http import TOOL_USER_AGENT, make_client
from wl.models import CalendarEvent, ListingFigures, Trial
from wl.pipeline import Job, build_jobs, write_trials
from wl.sources import clinicaltrials
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.clinicaltrials import ClinicalTrialsProvider, led_by, parse_page, registry_date

from .conftest import fixture_bytes, make_company, one, with_industry, with_notes

if TYPE_CHECKING:
    from pathlib import Path

    from wl.settings import Settings
    from wl.store import Store

    from .conftest import Fields

SPONSOR = "Acme Biosciences, Inc."
TODAY = date(2026, 12, 18)
FIRST = date(2026, 11, 23)  # the day the registry posted the first version of ACME's trial
LATER = date(2026, 12, 10)  # and the next one
STUDY = "https://clinicaltrials.gov/study/NCT09000001"


def biotech(sponsor: str | None = SPONSOR) -> Company:
    return make_company("acme").model_copy(update={"trials_sponsor": sponsor})


def trial(**changes: object) -> Trial:
    """ACME's phase 2 trial as the registry first posts it: recruiting, completion estimated."""
    fields: Fields = {
        "slug": "acme", "nct_id": "NCT09000001", "title": "A Study of AC-101 in Widget Syndrome",
        "phase": "Phase 2", "status": "RECRUITING", "primary_completion": date(2028, 4, 30),
        "primary_completion_actual": False, "completion": date(2028, 10, 31),
        "results_posted": None, "last_update": FIRST, "source": "clinicaltrials",
    }  # fmt: skip
    return Trial.model_validate(fields | changes)


def page(name: str) -> httpx.Response:
    return httpx.Response(200, content=fixture_bytes(name))


def mock_registry() -> respx.Route:
    """Serve the two fixture pages: the second for its token, the first otherwise."""
    respx.get(url__startswith=clinicaltrials.STUDIES_URL, params={"pageToken": "page-2"}).mock(
        return_value=page("clinicaltrials_page2.json")
    )
    return respx.get(url__startswith=clinicaltrials.STUDIES_URL).mock(
        return_value=page("clinicaltrials_page1.json")
    )


def kinds(store: Store) -> list[str]:
    rows = store.query("SELECT kind FROM signals WHERE category = 'trial' ORDER BY kind")
    return [str(row["kind"]) for row in rows]


def calendar_days(store: Store) -> list[object]:
    rows = store.query("SELECT date FROM raw_calendar WHERE source = 'clinicaltrials' ORDER BY 1")
    return [row["date"] for row in rows]


# ---------------------------------------------------------------- the registry
@respx.mock
def test_the_pages_are_followed_until_no_token_is_left() -> None:
    mock_registry()

    with httpx.Client() as client:
        found = ClinicalTrialsProvider(client).fetch(biotech())

    assert [t.nct_id for t in found] == ["NCT09000001", "NCT09000003", "NCT09000004", "NCT09000005"]


def test_a_study_led_by_a_subsidiary_is_dropped() -> None:
    studies, _ = parse_page("acme", fixture_bytes("clinicaltrials_page1.json"))

    assert [t.nct_id for t in led_by(SPONSOR, studies)] == ["NCT09000001", "NCT09000003"]


def test_the_sponsors_name_is_compared_without_case() -> None:
    studies, _ = parse_page("acme", fixture_bytes("clinicaltrials_page2.json"))

    assert [t.nct_id for t in led_by(SPONSOR, studies)] == ["NCT09000004", "NCT09000005"]


def test_a_study_is_read_into_a_trial() -> None:
    studies, _ = parse_page("acme", fixture_bytes("clinicaltrials_page1.json"))

    assert studies[2].trial == Trial(
        slug="acme", nct_id="NCT09000003", title="A Dose-finding Study of AC-55 in Gadget Disease",
        phase="Phase 1/2", status="COMPLETED", primary_completion=date(2025, 4, 12),
        primary_completion_actual=True, completion=date(2025, 4, 12),
        results_posted=date(2026, 5, 1), last_update=date(2026, 5, 1), source="clinicaltrials",
    )  # fmt: skip


def test_a_study_without_phases_has_none() -> None:
    studies, _ = parse_page("acme", fixture_bytes("clinicaltrials_page2.json"))

    assert studies[0].trial.phase is None


@pytest.mark.parametrize(
    ("text", "day"),
    [
        pytest.param("2026-11-23", date(2026, 11, 23), id="a day"),
        pytest.param("2030-04", date(2030, 4, 30), id="a month: its last day"),
        pytest.param("2028-02", date(2028, 2, 29), id="a leap February"),
    ],
)
def test_a_registry_date_may_give_the_month_only(text: str, day: date) -> None:
    assert registry_date(text) == day


def test_a_date_in_another_shape_is_refused() -> None:
    with pytest.raises(ProviderError, match="2030"):
        registry_date("2030")


def test_an_answer_in_another_shape_is_refused() -> None:
    with pytest.raises(ProviderError, match=r"ClinicalTrials\.gov"):
        parse_page("acme", b'{"studies": [{"protocolSection": {}}]}')


def test_a_company_without_a_trials_sponsor_is_skipped() -> None:
    with httpx.Client() as client, pytest.raises(MissingIdentifierError, match="trials_sponsor"):
        ClinicalTrialsProvider(client).fetch(biotech(None))


@respx.mock
def test_a_sponsor_no_study_names_exactly_is_a_skip_that_names_the_registrys() -> None:
    mock_registry()

    with httpx.Client() as client, pytest.raises(MissingIdentifierError, match=SPONSOR):
        ClinicalTrialsProvider(client).fetch(biotech("Acme"))


@respx.mock
def test_a_registry_that_never_stops_paging_is_a_failure() -> None:
    respx.get(url__startswith=clinicaltrials.STUDIES_URL).mock(
        return_value=page("clinicaltrials_page1.json")
    )

    with httpx.Client() as client, pytest.raises(ProviderError, match="pages"):
        ClinicalTrialsProvider(client).fetch(biotech())


@respx.mock
def test_the_registry_is_sent_the_tools_name(settings: Settings) -> None:
    route = respx.get(
        url__startswith=clinicaltrials.STUDIES_URL, headers={"User-Agent": TOOL_USER_AGENT}
    ).mock(return_value=page("clinicaltrials_page2.json"))

    with make_client(settings) as client:
        ClinicalTrialsProvider(client).fetch(biotech())

    assert route.called


# ---------------------------------------------------------------- the versions stored
def test_a_second_version_is_stored_beside_the_first(listed: Store) -> None:
    listed.add_trials("acme", [trial()])
    listed.add_trials("acme", [trial(last_update=LATER, status="ACTIVE_NOT_RECRUITING")])

    assert one(listed, "SELECT count(*) FROM raw_trials") == (2,)


def test_a_version_stored_before_is_not_stored_again(listed: Store) -> None:
    listed.add_trials("acme", [trial()])

    assert listed.add_trials("acme", [trial(), trial(nct_id="NCT09000009")]) == 1


def test_the_trials_mart_marks_each_trials_latest_version(listed: Store) -> None:
    listed.add_trials("acme", [trial()])
    listed.add_trials("acme", [trial(last_update=LATER, status="ACTIVE_NOT_RECRUITING")])

    assert one(listed, "SELECT status, prior_status FROM trials WHERE latest") == (
        "ACTIVE_NOT_RECRUITING", "RECRUITING",
    )  # fmt: skip


def test_deleting_a_company_drops_its_trials(listed: Store) -> None:
    listed.add_trials("acme", [trial()])

    listed.delete_company("acme")

    assert listed.query("SELECT * FROM raw_trials") == []


# ---------------------------------------------------------------- signals
NEXT_VERSIONS = [
    pytest.param({"status": "ACTIVE_NOT_RECRUITING"}, ["trial_status"], id="status changed"),
    pytest.param(
        {"primary_completion": date(2028, 6, 30)}, ["trial_date_moved"], id="moved 61 days"
    ),
    pytest.param(
        {"primary_completion": date(2028, 5, 31)}, ["trial_date_moved"], id="moved 31 days"
    ),
    pytest.param({"primary_completion": date(2028, 5, 30)}, [], id="moved 30 days"),
    pytest.param({"primary_completion": date(2028, 3, 31)}, [], id="moved 30 days sooner"),
    pytest.param({"results_posted": LATER}, ["trial_results_posted"], id="results posted"),
    pytest.param({"title": "A Study of AC-101 in Adults"}, [], id="the title alone"),
]  # fmt: skip


@pytest.mark.parametrize(("change", "signalled"), NEXT_VERSIONS)
def test_a_new_version_signals_what_changed(
    listed: Store, change: Fields, signalled: list[str]
) -> None:
    listed.add_trials("acme", [trial()])
    listed.add_trials("acme", [trial(last_update=LATER, **change)])

    assert kinds(listed) == signalled


def test_a_trials_first_version_gives_no_signal(listed: Store) -> None:
    listed.add_trials("acme", [trial(status="COMPLETED", results_posted=FIRST)])

    assert kinds(listed) == []


def test_a_change_stays_a_signal_after_a_later_version(listed: Store) -> None:
    listed.add_trials("acme", [trial()])
    listed.add_trials("acme", [trial(last_update=LATER, status="COMPLETED")])
    listed.add_trials("acme", [trial(last_update=TODAY, status="COMPLETED")])

    assert one(listed, "SELECT date FROM signals WHERE kind = 'trial_status'") == (LATER,)


def test_a_moved_date_names_both_dates(listed: Store) -> None:
    listed.add_trials("acme", [trial()])
    listed.add_trials("acme", [trial(last_update=LATER, primary_completion=date(2028, 6, 30))])

    assert one(listed, "SELECT title, value, url FROM signals WHERE category = 'trial'") == (
        ("Trial NCT09000001: primary completion moved from 30 Apr 2028 to 30 Jun 2028 "
         "(A Study of AC-101 in Widget Syndrome)"), 61.0, STUDY,
    )  # fmt: skip


def test_a_status_change_names_both_statuses(listed: Store) -> None:
    listed.add_trials("acme", [trial()])
    listed.add_trials("acme", [trial(last_update=LATER, status="ACTIVE_NOT_RECRUITING")])

    assert one(listed, "SELECT title FROM signals WHERE category = 'trial'") == (
        (
            "Trial NCT09000001: active not recruiting, was recruiting "
            "(A Study of AC-101 in Widget Syndrome)"
        ),
    )


# ---------------------------------------------------------------- the calendar
def test_an_estimated_primary_completion_ahead_is_an_event() -> None:
    assert clinicaltrials.upcoming([trial()], TODAY) == [
        CalendarEvent(
            slug="acme", source="clinicaltrials", kind="event", date=date(2028, 4, 30),
            title="Primary completion (estimate): A Study of AC-101 in Widget Syndrome",
            confirmed=False, url=STUDY,
        )
    ]  # fmt: skip


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"primary_completion_actual": True}, id="an actual date"),
        pytest.param({"primary_completion": date(2026, 12, 17)}, id="a date passed"),
        pytest.param({"primary_completion": None}, id="no date"),
        pytest.param({"status": "WITHDRAWN"}, id="a withdrawn trial"),
        pytest.param({"status": "COMPLETED"}, id="a completed trial"),
    ],
)
def test_only_a_running_trials_estimate_ahead_is_an_event(change: Fields) -> None:
    assert clinicaltrials.upcoming([trial(**change)], TODAY) == []


def test_trials_ending_on_the_same_day_share_one_event() -> None:
    other = trial(nct_id="NCT09000007", title="A Study of AC-102")

    (event,) = clinicaltrials.upcoming([other, trial()], TODAY)

    assert (event.title, event.url) == (
        "Primary completion (estimate): A Study of AC-101 in Widget Syndrome; A Study of AC-102",
        STUDY,
    )


def test_the_calendar_event_moves_when_the_estimate_moves(listed: Store) -> None:
    write = partial(write_trials, listed, TODAY)
    write(biotech(), [trial()])

    write(biotech(), [trial(last_update=LATER, primary_completion=date(2028, 9, 30))])

    assert calendar_days(listed) == [date(2028, 9, 30)]


@respx.mock
def test_the_trials_job_stores_the_versions_and_the_events_ahead(
    listed: Store, settings: Settings
) -> None:
    mock_registry()
    watchlist = Watchlist(companies=(biotech(), make_company("euro-co", cik=None)))

    with httpx.Client() as client:
        report = build_jobs(listed, client, settings)[Job.TRIALS].run(watchlist)

    # four trials and the two running ones' estimates (the withdrawn one has none)
    assert report.lines() == [
        "trials: 6 rows, 1 ok, 1 skipped",
        "  skipped euro-co: no trials_sponsor in watchlist.yaml",
    ]


# ---------------------------------------------------------------- the score
def listing(symbol: str, slug: str | None = None) -> ListingFigures:
    return ListingFigures(
        symbol=symbol, slug=slug, name=symbol, as_of=TODAY, ccy="USD", fin_ccy="USD",
        market_cap=1000.0, ebitda=60.0, debt=300.0, cash=100.0, net_income=50.0, revenue=800.0,
        change_52w=0.0, source="yahoo",
    )  # fmt: skip


def test_trials_leave_the_score_alone(loaded: Store, tmp_path: Path) -> None:
    with_notes(loaded, "strengthened")
    with_industry(loaded, tmp_path)
    loaded.upsert_listing_figures([listing("ACME", "acme"), *map(listing, "ABC")])
    before = one(loaded, "SELECT score, verdict, reasons FROM scores WHERE slug = 'acme'")
    write_trials(loaded, TODAY, biotech(), [trial()])
    loaded.add_trials("acme", [trial(last_update=LATER, status="TERMINATED", results_posted=LATER)])

    assert one(loaded, "SELECT score, verdict, reasons FROM scores WHERE slug = 'acme'") == before
