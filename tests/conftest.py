from __future__ import annotations

import shutil
import warnings
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import yaml
from pydantic import SecretStr

from wl.config import Company, Listing, Sources, Watchlist
from wl.marts import build_marts
from wl.models import Fact, FxRate, PriceBar
from wl.settings import Settings
from wl.sources.industries import parse_industry
from wl.sources.research import parse_note
from wl.store import Store

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

# SQLMesh and its dependencies raise deprecation warnings while importing; warnings are errors
# in the tests, so import it once here with them silenced. Warnings at run time still fail.
with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    import sqlmesh  # noqa: F401  # pyright: ignore[reportUnusedImport]

ROOT = Path(__file__).parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
# the first half of ACME's fiscal 2025 and 2024, as its 10-Qs report them
H1_2025 = (date(2025, 1, 1), date(2025, 6, 30))
H1_2024 = (date(2024, 1, 1), date(2024, 6, 30))

type Fields = dict[str, object]


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def one(store: Store, sql: str) -> tuple[Any, ...]:
    """Return the first row of a query as a tuple."""
    rows = store.query(sql)
    assert rows
    return tuple(rows[0].values())


def make_company(  # noqa: PLR0913
    slug: str = "acme",
    *,
    ccy: str = "USD",
    reporting_ccy: str = "USD",
    prices: str = "twelvedata",
    financials: str = "sec",
    cik: int | None = 1234567,
    lei: str | None = None,
    isin: str | None = None,
    mic: str = "XNYS",
    ticker: str | None = None,
) -> Company:
    return Company.model_validate(
        {
            "slug": slug,
            "name": slug.upper(),
            "group": "Test",
            "cik": cik,
            "lei": lei,
            "isin": isin,
            "listing": Listing(mic=mic, ticker=ticker or slug.upper(), ccy=ccy, yahoo=slug.upper()),
            "reporting_ccy": reporting_ccy,
            "sources": Sources.model_validate({"prices": prices, "financials": financials}),
        }
    )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        export_dir=tmp_path / "exports",
        manual_dir=tmp_path / "financials",
        watchlist_path=tmp_path / "watchlist.yaml",  # never the real list
        sec_user_agent="wl-tests test@example.com",
        twelvedata_api_key=SecretStr("test-key"),
        _env_file=None,  # pyright: ignore[reportCallIssue]
    )


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    with httpx.Client() as c:
        yield c


@pytest.fixture(scope="session")
def built_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the marts once per session into a store file that each test copies."""
    template = Settings(
        data_dir=tmp_path_factory.mktemp("template") / "data",
        storage="duckdb",
        _env_file=None,  # pyright: ignore[reportCallIssue]
    )
    with Store.open(template):
        pass
    build_marts(template)
    return template.db_path


@pytest.fixture
def store(settings: Settings, built_db: Path) -> Iterator[Store]:
    """Copy the built store into this test's data dir (the same file name keeps the catalog)."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(built_db, settings.db_path)
    with Store.open(settings) as s:
        yield s


@pytest.fixture
def watchlist() -> Watchlist:
    return Watchlist(
        companies=(
            make_company("acme"),
            make_company(
                "euro-co", ccy="EUR", reporting_ccy="EUR", prices="yahoo", financials="esef",
                cik=None, lei="EXAMPLE0LEI000000001",
            ),
        )
    )  # fmt: skip


def us_fact(tag: str, value: float, *, start: date | None, end: date, unit: str = "USD") -> Fact:
    return Fact(
        slug="acme", taxonomy="us-gaap", tag=tag, unit=unit, period_start=start, period_end=end,
        value=value, form="10-K", filed=date(2025, 2, 20), source="sec", source_url="u",
    )  # fmt: skip


def manual_fact(concept: str, value: float, *, flow: bool = True) -> Fact:
    """Build a typed figure for ACME's fiscal 2024, as ``financials/acme.yaml`` gives it."""
    fact = us_fact(concept, value, start=date(2024, 1, 1) if flow else None, end=date(2024, 12, 31))
    return fact.model_copy(update={"taxonomy": "manual", "source": "manual", "form": "manual"})


def quarterly_fact(
    tag: str, value: float, *, start: date | None, end: date, unit: str = "USD"
) -> Fact:
    """Build a fact as ACME's half-year 10-Q, filed in August 2025, reports it."""
    fact = us_fact(tag, value, start=start, end=end, unit=unit)
    return fact.model_copy(update={"form": "10-Q", "filed": date(2025, 8, 1)})


def first_halves(tag: str, this_year: float, last_year: float) -> list[Fact]:
    """Build a flow's first half of 2025 and its comparative, as ACME's 10-Q gives them."""
    return [
        quarterly_fact(tag, this_year, start=H1_2025[0], end=H1_2025[1]),
        quarterly_fact(tag, last_year, start=H1_2024[0], end=H1_2024[1]),
    ]


def half_year(*, without_prior: str | None = None) -> list[Fact]:
    """ACME's 2025 half-year 10-Q: year to date, last year's comparatives, the balance sheet."""
    facts = [
        quarterly_fact("Revenues", 1.2e9, start=H1_2025[0], end=H1_2025[1]),
        quarterly_fact("Revenues", 0.9e9, start=H1_2024[0], end=H1_2024[1]),
        quarterly_fact("NetIncomeLoss", 8e7, start=H1_2025[0], end=H1_2025[1]),
        quarterly_fact("NetIncomeLoss", 4e7, start=H1_2024[0], end=H1_2024[1]),
        quarterly_fact("CashAndCashEquivalentsAtCarryingValue", 6e8, start=None, end=H1_2025[1]),
        quarterly_fact(
            "WeightedAverageNumberOfDilutedSharesOutstanding", 1.1e8,
            start=date(2025, 4, 1), end=H1_2025[1], unit="shares",
        ),
        # the prior year-end balance sheet repeated in the 10-Q must not replace the 10-K's
        quarterly_fact(
            "CashAndCashEquivalentsAtCarryingValue", 9e8, start=None, end=date(2024, 12, 31)
        ),
    ]  # fmt: skip
    return [f for f in facts if not (f.tag == without_prior and f.period_end == H1_2024[1])]


def fiscal_year(
    year: int, *, ebitda: float, shares: float, net_income: float = 100e6
) -> list[Fact]:
    """One ACME fiscal year: revenue 2bn, cash 500m, debt 1bn, and the figures given."""
    start, end = date(year, 1, 1), date(year, 12, 31)
    return [
        us_fact("Revenues", 2e9, start=start, end=end),
        us_fact("OperatingIncomeLoss", ebitda - 100e6, start=start, end=end),
        us_fact("DepreciationDepletionAndAmortization", 100e6, start=start, end=end),
        us_fact("NetIncomeLoss", net_income, start=start, end=end),
        us_fact("CashAndCashEquivalentsAtCarryingValue", 500e6, start=None, end=end),
        us_fact("LongTermDebtNoncurrent", 1e9, start=None, end=end),
        us_fact("WeightedAverageNumberOfDilutedSharesOutstanding", shares, start=start, end=end,
                unit="shares"),
    ]  # fmt: skip


def burning_year(  # noqa: PLR0913
    *,
    op_income: float = -200e6,
    cfo: float = -150e6,
    capex: float | None = 50e6,
    cash: float = 400e6,
    investments: float | None = None,
    revenue: float | None = None,
) -> list[Fact]:
    """ACME's fiscal 2024 as a company living on its cash: a loss, cash going out, no debt."""
    y0, y1 = date(2024, 1, 1), date(2024, 12, 31)
    facts = [
        us_fact("OperatingIncomeLoss", op_income, start=y0, end=y1),
        us_fact("NetIncomeLoss", op_income, start=y0, end=y1),  # anchors a year without sales
        us_fact("NetCashProvidedByUsedInOperatingActivities", cfo, start=y0, end=y1),
        us_fact("CashAndCashEquivalentsAtCarryingValue", cash, start=None, end=y1),
        us_fact(
            "WeightedAverageNumberOfDilutedSharesOutstanding", 100e6,
            start=y0, end=y1, unit="shares",
        ),
    ]  # fmt: skip
    if capex is not None:
        facts.append(us_fact("PaymentsToAcquirePropertyPlantAndEquipment", capex, start=y0, end=y1))
    if investments is not None:
        facts.append(us_fact("ShortTermInvestments", investments, start=None, end=y1))
    if revenue is not None:
        facts.append(us_fact("Revenues", revenue, start=y0, end=y1))
    return facts


def acme_facts(*, without: str | None = None) -> list[Fact]:
    """One complete fiscal year for ACME, optionally without one tag."""
    y0, y1 = date(2024, 1, 1), date(2024, 12, 31)
    facts = [
        us_fact("Revenues", 2_000_000_000, start=y0, end=y1),
        us_fact("OperatingIncomeLoss", 200_000_000, start=y0, end=y1),
        us_fact("NetIncomeLoss", 100_000_000, start=y0, end=y1),
        us_fact("NetCashProvidedByUsedInOperatingActivities", 500_000_000, start=y0, end=y1),
        us_fact("PaymentsToAcquirePropertyPlantAndEquipment", 100_000_000, start=y0, end=y1),
        us_fact("DepreciationDepletionAndAmortization", 100_000_000, start=y0, end=y1),
        us_fact("CashAndCashEquivalentsAtCarryingValue", 500_000_000, start=None, end=y1),
        us_fact("LongTermDebtNoncurrent", 1_000_000_000, start=None, end=y1),
        us_fact(
            "WeightedAverageNumberOfDilutedSharesOutstanding", 100_000_000,
            start=y0, end=y1, unit="shares",
        ),
        # a quarter and a foreign-currency value must be ignored
        us_fact("Revenues", 9e9, start=date(2024, 10, 1), end=y1),
        us_fact("Revenues", 9e9, start=y0, end=y1, unit="EUR"),
    ]  # fmt: skip
    return [fact for fact in facts if fact.tag != without]


LATEST_YEAR = 2024  # ACME's latest fiscal year, as acme_facts gives it


def per_year(tag: str, values: Sequence[float], *, unit: str = "USD") -> list[Fact]:
    """One flow fact a fiscal year of ACME's, oldest first, the last for its latest year."""
    first = LATEST_YEAR - len(values) + 1
    return [
        us_fact(tag, value, start=date(year, 1, 1), end=date(year, 12, 31), unit=unit)
        for year, value in enumerate(values, start=first)
    ]


def year_ends(tag: str, values: list[float]) -> list[Fact]:
    """One balance-sheet fact at each of ACME's fiscal year ends, oldest first."""
    first = LATEST_YEAR - len(values) + 1
    return [
        us_fact(tag, value, start=None, end=date(year, 12, 31))
        for year, value in enumerate(values, start=first)
    ]


def growing_years(
    *,
    revenue: Sequence[float],
    op_income: Sequence[float] = (-1e8, -1e8),
    fcf: Sequence[float] = (-1e8, -1e8),
) -> list[Fact]:
    """ACME's fiscal 2023 and 2024 growing at a loss, at a 60% gross margin and with no capex.

    fcf is the operating cash flow, which is free cash flow as nothing goes to capex.
    """
    return [
        *per_year("Revenues", revenue),
        *per_year("GrossProfit", [0.6 * value for value in revenue]),
        *per_year("OperatingIncomeLoss", op_income),
        *per_year("NetCashProvidedByUsedInOperatingActivities", fcf),
        *per_year("PaymentsToAcquirePropertyPlantAndEquipment", [0.0] * len(revenue)),
    ]


def weighted_shares(shares: float, year: int) -> Fact:
    """ACME's weighted average diluted share count over fiscal `year`."""
    return us_fact(
        "WeightedAverageNumberOfDilutedSharesOutstanding", shares,
        start=date(year, 1, 1), end=date(year, 12, 31), unit="shares",
    )  # fmt: skip


def acme_prior_year() -> list[Fact]:
    """ACME's fiscal 2023: revenue 1.6bn at a 25% operating margin, net income 50m."""
    y0, y1 = date(2023, 1, 1), date(2023, 12, 31)
    return [
        us_fact("Revenues", 1_600_000_000, start=y0, end=y1),
        us_fact("OperatingIncomeLoss", 400_000_000, start=y0, end=y1),
        us_fact("NetIncomeLoss", 50_000_000, start=y0, end=y1),
    ]


def with_notes(store: Store, view: str = "weakened") -> None:
    """Load ACME's example notes (one check passed) with the view moved to `view`.

    The view rests on the example review's event alone: its failed check is left out, so the
    one check judged is the one that passed.
    """
    example = parse_note("acme", ROOT / "research.example" / "acme.yaml")
    moved = example.reviews[1].model_copy(update={"change": view})
    passed = tuple(check for check in example.checks if check.status != "failed")
    store.replace_research(
        "acme",
        [example.model_copy(update={"reviews": (moved,), "checks": passed, "grounds": ()})],
    )


def with_industry(store: Store, tmp_path: Path, **fields: object) -> None:
    """Place ACME in an industry with three peers on EV/EBITDA, and the readings given."""
    content: Fields = {
        "name": "Widgets", "region": "Global", "metric": "ev_ebitda", "companies": ["acme"],
        "peers": [{"name": n, "yahoo": n} for n in ("A", "B", "C")], **fields,
    }  # fmt: skip
    path = tmp_path / "widgets.yaml"
    path.write_text(yaml.safe_dump(content), encoding="utf-8")
    store.replace_industries([parse_industry(path)])


@pytest.fixture
def listed(store: Store, watchlist: Watchlist) -> Store:
    """Sync the test companies (acme, euro-co) into the store, and nothing else."""
    store.sync_companies(watchlist.companies)
    return store


@pytest.fixture
def loaded(store: Store, watchlist: Watchlist) -> Store:
    """ACME with one fiscal year of facts, two price bars, and EUR/USD."""
    store.sync_companies(watchlist.companies)
    store.replace_facts("acme", acme_facts())
    store.upsert_prices([
        PriceBar(slug="acme", date=date(2026, 10, d), open=None, high=h, low=lo, close=c,
                 volume=None, ccy="USD", source="twelvedata")
        for d, h, lo, c in ((26, 60.0, 40.0, 45.0), (27, 52.0, 48.0, 50.0))
    ])  # fmt: skip
    store.upsert_fx(
        [FxRate(date=date(2026, 10, 27), base="EUR", quote="USD", rate=1.1, source="t")]
    )
    return store


@pytest.fixture
def served(loaded: Store, settings: Settings) -> Settings:
    """Close the loaded store so the MCP server and live changes can open it themselves."""
    loaded.__exit__(None, None, None)
    return settings
