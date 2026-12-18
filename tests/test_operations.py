"""The scheduled runs: the late pass for closes posted late, the closing line and `wl status`."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from wl import cli, pipeline
from wl.models import PriceBar
from wl.pipeline import Job, RunReport, closing_line, last_weekday_before, run_late_prices
from wl.store import Freshness, Store

if TYPE_CHECKING:
    from wl.config import Company, Watchlist
    from wl.settings import Settings
    from wl.sources.base import Provider

TODAY = date(2026, 12, 17)  # a Thursday
YESTERDAY = date(2026, 12, 16)


def close(slug: str, day: date) -> PriceBar:
    return PriceBar(
        slug=slug, date=day, open=None, high=None, low=None, close=10.0, volume=None,
        ccy="EUR", source="fake",
    )  # fmt: skip


def with_closes(settings: Settings, watchlist: Watchlist, *closes: PriceBar) -> None:
    """Write the list and these closes into the test's store file, then close it."""
    with Store.open(settings) as store:
        store.sync_companies(watchlist.companies)
        store.upsert_prices(closes)


class _Counting:
    """A price provider that records which companies it was asked for."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def fetch(self, company: Company) -> list[PriceBar]:
        self.asked.append(company.slug)
        return [close(company.slug, YESTERDAY)]


def _counting_providers(monkeypatch: pytest.MonkeyPatch, provider: _Counting) -> list[str]:
    """Serve every price source from ``provider``; skip the build; return the builds asked."""
    built: list[str] = []

    def providers(*_args: object) -> dict[str, Provider[PriceBar]]:
        return {"twelvedata": provider, "yahoo": provider}

    def build(_settings: Settings) -> None:
        built.append("marts")

    def log(_settings: Settings) -> int:
        return 0

    monkeypatch.setattr(pipeline, "_price_providers", providers)
    monkeypatch.setattr(pipeline, "build_marts", build)
    monkeypatch.setattr(pipeline, "log_scores", log)
    return built


def _command_line_on(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, watchlist: Watchlist
) -> None:
    """Point `wl` at the test's settings and list, and leave the tests' logging alone."""

    def load(_settings: Settings) -> Watchlist:
        return watchlist

    monkeypatch.setattr(cli, "Settings", lambda: settings)
    monkeypatch.setattr(cli, "_load_watchlist", load)
    monkeypatch.setattr(cli, "configure_logging", lambda: None)


# ---------------------------------------------------------------- the late pass
@pytest.mark.parametrize(
    "closes",
    [
        (close("acme", date(2026, 12, 15)), close("acme", YESTERDAY),
         close("euro-co", date(2026, 12, 15))),
        (close("acme", YESTERDAY),),
    ],
    ids=["an older newest close", "no close at all"],
)  # fmt: skip
def test_a_company_without_the_expected_close_is_stale(
    listed: Store, closes: tuple[PriceBar, ...]
) -> None:
    listed.upsert_prices(closes)

    assert listed.stale_price_slugs(YESTERDAY) == {"euro-co"}


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (TODAY, YESTERDAY),
        (date(2026, 12, 21), date(2026, 12, 18)),
        (date(2026, 12, 20), date(2026, 12, 18)),
        (date(2026, 12, 19), date(2026, 12, 18)),
    ],
    ids=["thursday", "monday", "sunday", "saturday"],
)
def test_the_expected_close_is_the_last_weekday_before_today(today: date, expected: date) -> None:
    assert last_weekday_before(today) == expected


def test_the_late_pass_fetches_only_the_stale_companys_closes(
    settings: Settings, watchlist: Watchlist, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_closes(settings, watchlist, close("acme", YESTERDAY), close("euro-co", date(2026, 12, 15)))
    provider = _Counting()
    _counting_providers(monkeypatch, provider)

    run_late_prices(settings, watchlist, TODAY)

    assert provider.asked == ["euro-co"]


def test_the_late_pass_reports_the_prices_job(
    settings: Settings, watchlist: Watchlist, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_closes(settings, watchlist, close("acme", YESTERDAY))
    _counting_providers(monkeypatch, _Counting())

    reports = run_late_prices(settings, watchlist, TODAY)

    assert [(r.job, r.ok, r.rows) for r in reports] == [(Job.PRICES, ["euro-co"], 1)]


def test_the_late_pass_with_every_close_in_fetches_and_builds_nothing(
    settings: Settings, watchlist: Watchlist, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_closes(settings, watchlist, close("acme", YESTERDAY), close("euro-co", YESTERDAY))
    provider = _Counting()
    built = _counting_providers(monkeypatch, provider)

    reports = run_late_prices(settings, watchlist, TODAY)

    assert (reports, provider.asked, built) == ([], [], [])


def test_wl_refresh_prices_stale_says_every_close_is_in_and_builds_nothing(
    settings: Settings, watchlist: Watchlist, monkeypatch: pytest.MonkeyPatch
) -> None:
    today = datetime.now(UTC).date()  # the command reads the clock itself
    with_closes(settings, watchlist, close("acme", today), close("euro-co", today))
    built = _counting_providers(monkeypatch, _Counting())
    _command_line_on(monkeypatch, settings, watchlist)

    result = CliRunner().invoke(cli.app, ["refresh", "prices", "--stale"])

    assert (result.output.splitlines()[0], built) == ("every close is in", [])


def test_the_stale_option_goes_with_prices_only(
    settings: Settings, watchlist: Watchlist, monkeypatch: pytest.MonkeyPatch
) -> None:
    _command_line_on(monkeypatch, settings, watchlist)

    # the raised error, not its rendering: Typer draws it in a box wrapped at the terminal's width
    result = CliRunner().invoke(cli.app, ["refresh", "fx", "--stale"], standalone_mode=False)

    assert str(result.exception) == "--stale goes with prices only: wl refresh prices --stale"


# ---------------------------------------------------------------- the closing line
def test_the_closing_line_counts_the_jobs_and_those_that_failed() -> None:
    reports = [
        RunReport(Job.FX, ok=["EUR"]),
        RunReport(Job.PRICES, ok=["acme"], failed={"euro-co": "down"}),
        RunReport(Job.PEERS, failed={"WID.DE": "no market cap"}),
    ]

    assert closing_line(reports, datetime(2026, 12, 17, 6, 42, 10, tzinfo=UTC)) == (
        "refresh finished 2026-12-17 06:42 UTC: 3 jobs, 2 failed"
    )


def test_the_closing_line_of_one_job_says_job() -> None:
    reports = [RunReport(Job.PRICES, ok=["euro-co"])]

    assert closing_line(reports, datetime(2026, 12, 17, 12, 1, tzinfo=UTC)) == (
        "refresh finished 2026-12-17 12:01 UTC: 1 job, 0 failed"
    )


# ---------------------------------------------------------------- wl status
def test_freshness_gives_each_raw_tables_newest_fetch(
    settings: Settings, watchlist: Watchlist
) -> None:
    with_closes(settings, watchlist, close("acme", YESTERDAY))
    with Store.open(settings, read_only=True) as store:
        fetched = store.freshness().fetched

    assert (fetched["raw_prices"] is not None, fetched["raw_fx"]) == (True, None)


def test_freshness_counts_the_companies_with_the_newest_close(
    settings: Settings, watchlist: Watchlist
) -> None:
    with_closes(
        settings, watchlist,
        close("acme", date(2026, 12, 15)), close("acme", YESTERDAY),
        close("euro-co", date(2026, 12, 15)),
    )  # fmt: skip
    with Store.open(settings, read_only=True) as store:
        fresh = store.freshness()

    assert (fresh.price_date, fresh.priced, fresh.companies) == (YESTERDAY, 1, 2)


def test_status_prints_each_table_and_the_newest_close() -> None:
    fetched = {"raw_fx": datetime(2026, 12, 17, 6, 3, 59, tzinfo=UTC), "raw_insider_trades": None}
    fresh = Freshness(fetched=fetched, price_date=YESTERDAY, priced=1, companies=2)

    assert fresh.lines() == [
        "raw_fx              2026-12-17 06:03 UTC",
        "raw_insider_trades  never",
        "newest close 2026-12-16: 1 of 2 companies",
    ]


def test_status_on_a_store_without_closes_says_so() -> None:
    fresh = Freshness(fetched={}, price_date=None, priced=0, companies=2)

    assert fresh.lines() == ["no closes yet for the 2 companies on the list"]
