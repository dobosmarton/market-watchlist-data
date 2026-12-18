from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, cast

import duckdb
import httpx
import pytest
import respx
import yaml

from wl.models import FxRate, IndustryBenchmark, ListingFigures
from wl.pipeline import BenchmarksJob, IndustriesJob, Job, PeersJob
from wl.sources import damodaran
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.industries import load_industries, parse_industry
from wl.sources.yahoo_figures import parse_figures
from wl.store import Store

if TYPE_CHECKING:
    from collections.abc import Sequence

    from wl.config import Watchlist
    from wl.models import IndustryFile
    from wl.settings import Settings
    from wl.store import Row

EXAMPLE = Path(__file__).parents[1] / "industries.example" / "widgets-eu.yaml"
TODAY = date(2026, 11, 28)
type Fields = dict[str, object]


def write_industry(directory: Path, key: str, **fields: object) -> Path:
    directory.mkdir(exist_ok=True)
    content = {"name": key, "region": "Europe", "metric": "ev_ebitda", **fields}
    path = directory / f"{key}.yaml"
    path.write_text(yaml.safe_dump(content), encoding="utf-8")
    return path


def figures(symbol: str, slug: str | None = None, **amounts: object) -> ListingFigures:
    """Figures in EUR: market cap 1,000, net debt 200 and the amounts given."""
    base: Fields = {
        "symbol": symbol, "slug": slug, "name": symbol, "as_of": TODAY, "ccy": "EUR",
        "fin_ccy": "EUR", "market_cap": 1000.0, "ebitda": 100.0, "debt": 300.0, "cash": 100.0,
        "net_income": 50.0, "revenue": 800.0, "change_52w": 0.1, "source": "yahoo",
    }  # fmt: skip
    return ListingFigures.model_validate({**base, **amounts})


def compared(store: Store) -> Row:
    (row,) = store.query("SELECT * FROM peer_valuation WHERE slug = 'euro-co'")
    return row


# ---------------------------------------------------------------- the files
def test_an_older_store_gets_the_new_peer_columns(settings: Settings) -> None:
    settings.data_dir.mkdir(parents=True)
    with duckdb.connect(str(settings.db_path)) as con:  # raw_peers before the report fields
        con.execute("CREATE TABLE raw_peers (industry VARCHAR, symbol VARCHAR, rep_cash DOUBLE)")
    with Store.open(settings) as store:
        rows = store.query(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'raw_peers'"
        )
    assert {"rep_short_term_investments", "rep_one_off_gains"} <= {r["column_name"] for r in rows}


def test_the_example_file_loads() -> None:
    file = parse_industry(EXAMPLE)
    industry = file.industry

    assert (industry.key, industry.metric, industry.region, industry.cyclical) == (
        "widgets-eu", "ev_ebitda", "Europe", False,
    )  # fmt: skip
    assert (industry.benchmark_industry, industry.benchmark_region) == ("Machinery", "Europe")
    assert (industry.long_term_level, industry.hype_level) == ("tailwind", "none")
    assert [m.slug for m in file.members] == ["euro-co"]
    gadget = file.peers[1]
    assert (gadget.rep_ccy, gadget.rep_ebitda, gadget.rep_associates) == ("GBP", 210e6, 40e6)
    assert (gadget.rep_short_term_investments, gadget.rep_one_off_gains) == (60e6, 15e6)
    assert [(p.symbol, p.value, p.excluded is not None) for p in file.peers] == [
        ("WID.DE", None, False), ("GAD.L", None, False), ("SPR.PA", 9.5, False),
        ("COG.HE", None, True),
    ]  # fmt: skip
    assert [(e.kind, e.seq) for e in file.evidence] == [("long_term", 0), ("hype", 0)]


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"metric": "ev_ebit"}, "metric"),
        ({"peers": [{"name": "A", "yahoo": "A"}, {"name": "B", "yahoo": "A"}]}, "listed twice: A"),
        ({"peers": [{"name": "A", "yahoo": "A", "value": 9.0}]}, "needs value_source_url"),
        ({"long_term": {"level": "booming", "summary": "s", "reviewed": "2026-11-28"}}, "level"),
        ({"hype": {"level": "peak", "summary": "s", "reviewed": "2026-11-28",
                   "evidence": [{"claim": "c", "date": "2026-11-01", "source_url": "x"}]}},
         "source_url"),
        ({"score": 80}, "Extra inputs"),
    ],
)  # fmt: skip
def test_a_bad_file_names_its_path_and_the_problem(
    tmp_path: Path, fields: Fields, error: str
) -> None:
    path = write_industry(tmp_path, "widgets", **fields)

    with pytest.raises(ProviderError, match=error) as raised:
        parse_industry(path)
    assert str(path) in str(raised.value)


def test_every_file_in_the_directory_loads(tmp_path: Path, watchlist: Watchlist) -> None:
    write_industry(tmp_path, "a", companies=["acme"])
    write_industry(tmp_path, "b", companies=["euro-co"])

    files = load_industries(tmp_path, watchlist)

    assert [f.industry.key for f in files] == ["a", "b"]


def test_a_company_in_two_industries_is_refused(tmp_path: Path, watchlist: Watchlist) -> None:
    write_industry(tmp_path, "a", companies=["acme"])
    write_industry(tmp_path, "c", companies=["acme"])

    with pytest.raises(ProviderError, match="acme is in two industries: a and c"):
        load_industries(tmp_path, watchlist)


def test_a_company_off_the_watchlist_is_refused(tmp_path: Path, watchlist: Watchlist) -> None:
    write_industry(tmp_path, "c", companies=["other-co"])

    with pytest.raises(ProviderError, match="'other-co' is not on the watchlist"):
        load_industries(tmp_path, watchlist)


def test_no_files_is_a_skip_that_names_the_example(tmp_path: Path, watchlist: Watchlist) -> None:
    with pytest.raises(MissingIdentifierError, match=r"industries\.example"):
        load_industries(tmp_path / "industries", watchlist)


def industries_job(directory: Path, store: Store) -> IndustriesJob:
    def load(listed: Watchlist) -> list[IndustryFile]:
        return load_industries(directory, listed)

    return IndustriesJob(load=load, write=store.replace_industries)


def with_widgets(directory: Path) -> None:
    """Write an industry of euro-co with one peer, A."""
    write_industry(directory, "widgets", companies=["euro-co"], peers=[{"name": "A", "yahoo": "A"}])


def test_the_industries_job_skips_without_files(
    tmp_path: Path, watchlist: Watchlist, loaded: Store
) -> None:
    report = industries_job(tmp_path, loaded).run(watchlist)

    assert report.skipped


def test_the_industries_job_loads_the_files(
    tmp_path: Path, watchlist: Watchlist, loaded: Store
) -> None:
    with_widgets(tmp_path)

    report = industries_job(tmp_path, loaded).run(watchlist)

    assert report.summary() == "industries: 3 rows, 1 ok"
    assert loaded.peer_symbols() == ["A"]


def test_a_file_that_does_not_load_leaves_the_rows_alone(
    tmp_path: Path, watchlist: Watchlist, loaded: Store
) -> None:
    job = industries_job(tmp_path, loaded)
    with_widgets(tmp_path)
    job.run(watchlist)
    write_industry(tmp_path, "widgets", companies=["other-co"])

    report = job.run(watchlist)

    assert report.failed
    assert loaded.peer_symbols() == ["A"]


def test_deleting_a_company_takes_it_out_of_its_industry(
    tmp_path: Path, watchlist: Watchlist, loaded: Store
) -> None:
    with_widgets(tmp_path)
    industries_job(tmp_path, loaded).run(watchlist)

    loaded.delete_company("euro-co")

    assert loaded.query("SELECT * FROM raw_industry_members") == []


# ---------------------------------------------------------------- Yahoo's amounts
def test_figures_keep_both_currencies_and_drop_what_is_missing() -> None:
    info: Fields = {
        "marketCap": 70_000_000_000, "currency": "NOK", "financialCurrency": "USD",
        "ebitda": 950_000_000, "totalDebt": 2.5e9, "totalCash": float("nan"),
        "netIncomeToCommon": True, "52WeekChange": -0.077, "shortName": "Car Ships",
    }  # fmt: skip

    found = parse_figures("CAR.OL", "acme", info, TODAY)

    assert (found.ccy, found.fin_ccy, found.market_cap, found.ebitda) == ("NOK", "USD", 7e10, 9.5e8)
    assert (found.cash, found.net_income, found.revenue) == (None, None, None)
    assert found.name == "Car Ships"


def test_a_minor_unit_currency_is_read_as_its_major_unit() -> None:
    info: Fields = {"marketCap": 32e9, "currency": "GBp", "financialCurrency": "GBP"}

    assert parse_figures("SSE.L", None, info, TODAY).ccy == "GBP"


def test_a_symbol_without_a_market_cap_is_refused() -> None:
    with pytest.raises(ProviderError, match="no market cap for NOPE"):
        parse_figures("NOPE", None, {"currency": "USD"}, TODAY)


def test_the_peers_job_fetches_every_symbol_once_and_the_rates_it_needs(
    watchlist: Watchlist,
) -> None:
    written: list[ListingFigures] = []
    asked: list[set[str]] = []

    def fetch(symbol: str, slug: str | None) -> ListingFigures:
        if symbol == "BAD":
            msg = "no market cap"
            raise ProviderError(msg)
        return figures(symbol, slug, ccy="NOK" if symbol == "ACME" else "EUR")

    def write(rows: Sequence[ListingFigures]) -> int:
        written.extend(rows)
        return len(rows)

    def fetch_rates(currencies: set[str]) -> list[FxRate]:
        asked.append(currencies)
        return []

    job = PeersJob(peer_symbols=lambda: ["BAD", "WID.DE", "ACME"], fetch=fetch, write=write,
                   fetch_rates=fetch_rates, write_rates=len)  # fmt: skip

    report = job.run(watchlist)

    assert (report.ok, report.failed) == (["ACME", "EURO-CO", "WID.DE"], {"BAD": "no market cap"})
    assert [(f.symbol, f.slug) for f in written] == [
        ("ACME", "acme"), ("EURO-CO", "euro-co"), ("WID.DE", None),
    ]  # fmt: skip
    assert asked == [{"NOK", "EUR"}]


# ---------------------------------------------------------------- aggregated averages
SHEET_EBITDA: list[list[object]] = [
    ["Date updated:", 46027.0],
    ["Industry Name", "Number of firms", "EV/EBITDAR&D", "EV/EBITDA", "EV/EBIT", "EV/EBIT (1-t)",
     "EV/EBITDAR&D", "EV/EBITDA"],
    ["Machinery", 210.0, 12.5, 15.0, 19.0, 25.0, 14.0, 17.4],
    ["Brokerage", 32.0, "NA", "NA", "NA", "NA", "NA", "NA"],
]  # fmt: skip
SHEET_PE: list[list[object]] = [
    # the heading wraps inside its cell; the reader compares headings with whitespace collapsed
    ["Industry Name", "Number of firms",
     "Aggregate Mkt Cap/ Trailing Net Income (only money\n making firms)"],
    ["Machinery", 210.0, 25.8],
]  # fmt: skip
SHEET_SALES: list[list[object]] = [
    ["Industry Name", "Number of firms", "Price/Sales", "Net Margin", "EV/Sales"],
    ["Machinery", 210.0, 2.1, 0.08, 2.3],
]  # fmt: skip


def test_the_three_sheets_merge_into_one_row_per_industry() -> None:
    machinery, brokerage = damodaran.merge("Europe", SHEET_EBITDA, SHEET_PE, SHEET_SALES)

    assert machinery == IndustryBenchmark(
        source="damodaran", region="Europe", industry="Machinery", as_of=date(2026, 1, 5),
        firms=210, ev_ebitda=15.0, pe=25.8, ev_sales=2.3,
    )  # fmt: skip
    assert (brokerage.ev_ebitda, brokerage.pe, brokerage.ev_sales) == (None, None, None)


@pytest.mark.parametrize(
    ("sheet", "error"),
    [([["Industry Name", "Firms"]], "no 'EV/EBITDA' column"), ([["x"]], "no 'Industry Name' row")],
)
def test_a_sheet_that_changed_shape_is_refused(sheet: list[list[object]], error: str) -> None:
    with pytest.raises(ProviderError, match=error):
        damodaran.column(sheet, "EV/EBITDA")


@respx.mock
def test_a_download_that_is_not_a_workbook_is_refused() -> None:
    respx.get(url__startswith=damodaran.BASE_URL).mock(
        return_value=httpx.Response(200, content=b"<html>")
    )

    with httpx.Client() as client, pytest.raises(ProviderError, match="cannot read the benchmark"):
        damodaran.fetch_benchmarks(client, "Europe")


def test_an_unknown_region_is_refused_before_any_download() -> None:
    with httpx.Client() as client, pytest.raises(ProviderError, match="unknown benchmark region"):
        damodaran.fetch_benchmarks(client, "Mars")


def test_the_benchmarks_job_fetches_only_regions_due(loaded: Store, watchlist: Watchlist) -> None:
    fetched: list[str] = []

    def fetch(region: str) -> list[IndustryBenchmark]:
        fetched.append(region)
        if region == "Japan":
            msg = "moved"
            raise ProviderError(msg)
        return damodaran.merge(region, SHEET_EBITDA, SHEET_PE, SHEET_SALES)

    regions = {"Europe": None, "US": date(2026, 11, 20), "Japan": date(2025, 1, 10)}
    job = BenchmarksJob(regions=lambda: regions, fetch=fetch, write=loaded.replace_benchmarks,
                        refresh_days=30, max_age_days=400, today=TODAY)  # fmt: skip

    report = job.run(watchlist)

    assert (report.job, report.ok) == (Job.BENCHMARKS, ["Europe"])
    assert report.failed == {"Japan": "moved"}
    assert report.skipped == {"US": "fetched within 30 days"}
    assert fetched == ["Europe", "Japan"]
    assert report.rows == 2


def europe_dated(updated: float, store: Store) -> BenchmarksJob:
    """Build the job for Europe alone, due, its file updated on Excel day `updated`."""
    sheet = [["Date updated:", updated], *SHEET_EBITDA[1:]]
    return BenchmarksJob(
        regions=lambda: {"Europe": None},
        fetch=lambda region: damodaran.merge(region, sheet, SHEET_PE, SHEET_SALES),
        write=store.replace_benchmarks, refresh_days=30, max_age_days=400, today=TODAY,
    )  # fmt: skip


# the Excel day a file was updated, and what the job reports: the regions ok, those failed
AGES: list[tuple[float, tuple[list[str], dict[str, str]]]] = [
    (46027.0, (["Europe"], {})),  # 5 Jan 2026, 327 days before TODAY
    (45662.0, ([], {"Europe": "averages dated 5 Jan 2025: no newer file found"})),
]


@pytest.mark.parametrize(("updated", "outcome"), AGES, ids=["fresh", "older than the limit"])
def test_a_region_whose_newest_averages_are_too_old_is_reported_as_failed(
    loaded: Store, watchlist: Watchlist, updated: float, outcome: tuple[list[str], dict[str, str]]
) -> None:
    report = europe_dated(updated, loaded).run(watchlist)

    assert (report.ok, report.failed) == outcome


def test_a_regions_old_averages_are_kept_until_a_newer_file_comes(
    loaded: Store, watchlist: Watchlist
) -> None:
    europe_dated(45662.0, loaded).run(watchlist)

    assert loaded.query("SELECT DISTINCT as_of FROM raw_industry_benchmarks") == [
        {"as_of": date(2025, 1, 5)}
    ]


# ---------------------------------------------------------------- the comparison
def peers_file(directory: Path, *peers: Fields) -> list[IndustryFile]:
    """Build the industry of euro-co with these peers, benchmarked against European machinery."""
    path = write_industry(
        directory, "widgets", companies=["euro-co"], peers=list(peers),
        benchmark={"industry": "Machinery", "region": "Europe"},
    )  # fmt: skip
    return [parse_industry(path)]


def trailing(store: Store) -> dict[str, float | None]:
    """Return the trailing multiples of the one listing stored, by metric."""
    rows = store.query("SELECT metric, value FROM listing_multiples WHERE basis = 'ttm'")
    return {str(row["metric"]): cast("float | None", row["value"]) for row in rows}


def with_nok_and_usd(store: Store) -> None:
    store.upsert_fx([FxRate(date=TODAY, base="EUR", quote=q, rate=r, source="t")
                     for q, r in (("NOK", 11.0), ("USD", 1.1))])  # fmt: skip


def test_a_cross_currency_multiple_is_worked_out_in_the_accounts_currency(loaded: Store) -> None:
    with_nok_and_usd(loaded)
    # 11,000 NOK of market cap is 1,100 USD; with 200 USD of net debt over 130 USD of EBITDA
    loaded.upsert_listing_figures([figures("CAR.OL", ccy="NOK", fin_ccy="USD", market_cap=11000.0,
                                           ebitda=130.0)])  # fmt: skip

    found = trailing(loaded)

    assert (found["ev_ebitda"], found["pe"]) == (pytest.approx(10.0), pytest.approx(22.0))


def test_a_listing_in_its_accounts_currency_needs_no_rate(loaded: Store) -> None:
    loaded.upsert_listing_figures([figures("2603.TW", ccy="TWD", fin_ccy="TWD")])

    assert trailing(loaded)["ev_ebitda"] == pytest.approx(12.0)  # no TWD rate stored, none needed


def test_a_loss_has_no_multiple(loaded: Store) -> None:
    loaded.upsert_listing_figures([figures("LOSS.DE", net_income=-5.0)])

    assert trailing(loaded)["pe"] is None


def test_an_industry_can_be_valued_on_price_to_net_cash(tmp_path: Path) -> None:
    path = write_industry(tmp_path, "reactors", metric="price_cash")

    assert parse_industry(path).industry.metric == "price_cash"


def test_price_to_net_cash_is_the_market_cap_over_cash_less_debt(loaded: Store) -> None:
    loaded.upsert_listing_figures([figures("CASH.DE", cash=500.0)])  # 1,000 over 500 - 300

    assert trailing(loaded)["price_cash"] == pytest.approx(5.0)


def test_a_listing_without_net_cash_has_no_price_to_net_cash(loaded: Store) -> None:
    loaded.upsert_listing_figures([figures("DEBT.DE")])  # 300 of debt against 100 of cash

    assert trailing(loaded)["price_cash"] is None


def test_a_peers_short_term_investments_count_as_its_cash(loaded: Store, tmp_path: Path) -> None:
    report = {
        "period_end": "2025-12-31", "ccy": "EUR", "unit": "units", "cash": 100.0, "debt": 300.0,
        "short_term_investments": 600.0, "source_url": "https://example.com/report",
    }  # fmt: skip
    loaded.replace_industries(peers_file(tmp_path, {"name": "A", "yahoo": "A", "reported": report}))
    loaded.upsert_listing_figures([figures("A")])

    (row,) = loaded.query(
        "SELECT value FROM listing_multiples WHERE basis = 'reported' AND metric = 'price_cash'"
    )

    assert row["value"] == pytest.approx(2.5)  # 1,000 over 100 + 600 - 300


def test_a_peers_market_cap_is_listed_in_euros(loaded: Store, tmp_path: Path) -> None:
    with_nok_and_usd(loaded)
    loaded.replace_industries(peers_file(tmp_path, {"name": "Car", "yahoo": "CAR.OL"}))
    loaded.upsert_listing_figures([figures("CAR.OL", ccy="NOK", market_cap=11000.0)])

    (row,) = loaded.query("SELECT market_cap_eur FROM peer_multiples")

    assert row["market_cap_eur"] == pytest.approx(1000.0)


def test_a_company_is_compared_with_its_peer_median(loaded: Store, tmp_path: Path) -> None:
    loaded.replace_industries(peers_file(
        tmp_path,
        {"name": "A", "yahoo": "A"}, {"name": "B", "yahoo": "B"}, {"name": "C", "yahoo": "C"},
        {"name": "D", "yahoo": "D", "value": 6.0, "value_source_url": "https://e.com/d",
         "value_as_of": "2026-06-30"},
        {"name": "E", "yahoo": "E", "exclude": "takeover"},
    ))  # fmt: skip
    # EV of 1,200 over EBITDA: the company 8x, peers 12x, 10x and a loss, D typed at 6x, E out
    loaded.upsert_listing_figures([
        figures("EURO-CO", "euro-co", ebitda=150.0), figures("A", ebitda=100.0),
        figures("B", ebitda=120.0), figures("C", ebitda=-5.0), figures("D", ebitda=600.0),
        figures("E", ebitda=1.0),
    ])  # fmt: skip

    row = compared(loaded)

    assert (row["metric"], row["value"], row["peers_used"], row["peer_median"]) == (
        "ev_ebitda", 8.0, 3, 10.0,
    )  # fmt: skip
    assert (row["basis"], row["relative_pct"]) == ("peers", pytest.approx(-20.0))


def test_with_too_few_peers_the_broad_average_stands_in(loaded: Store, tmp_path: Path) -> None:
    loaded.replace_industries(peers_file(tmp_path, {"name": "A", "yahoo": "A"}))
    loaded.upsert_listing_figures([figures("EURO-CO", "euro-co"), figures("A")])
    assert compared(loaded)["basis"] is None  # one peer and no average yet

    loaded.replace_benchmarks(
        "Europe", damodaran.merge("Europe", SHEET_EBITDA, SHEET_PE, SHEET_SALES)
    )
    row = compared(loaded)

    assert (row["basis"], row["benchmark"], row["peers_used"]) == ("broad", 15.0, 1)
    assert row["relative_pct"] == pytest.approx(-20.0)  # 12x against 15x
