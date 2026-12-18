from __future__ import annotations

import math
from datetime import date, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar

import httpx
import pandas as pd
import pytest
import yaml

from wl.models import DateRange, ListingFigures, SeriesClose
from wl.pipeline import Job, MarketClosesJob, build_jobs
from wl.sources.base import ProviderError
from wl.sources.industries import parse_industry
from wl.sources.price_history import fetch_series_closes

from .conftest import make_company, one, with_industry, with_notes

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from wl.config import Watchlist
    from wl.settings import Settings
    from wl.store import Store

    from .conftest import Fields

EXAMPLE = Path(__file__).parents[1] / "industries.example" / "widgets-eu.yaml"
WINDOW = DateRange(date(2025, 11, 15), date(2026, 12, 18))
COPPER: Fields = {"symbol": "HG=F", "name": "Copper"}
FIRST_DAY = date(2025, 12, 1)
LAST_DAY = FIRST_DAY + timedelta(days=252)  # the newest of history()'s 253 closes


def write_industry(directory: Path, key: str, **fields: object) -> Path:
    content: Fields = {"name": key, "region": "Global", "metric": "ev_ebitda", **fields}
    path = directory / f"{key}.yaml"
    path.write_text(yaml.safe_dump(content), encoding="utf-8")
    return path


def with_miners(store: Store, directory: Path, *series: Fields, companies: Sequence[str]) -> None:
    """Place the companies in an industry of miners that names these series."""
    path = write_industry(directory, "miners", companies=list(companies), series=list(series))
    store.replace_industries([parse_industry(path)])


def history(
    symbol: str, last: float, *, month: float = 100.0, quarter: float = 100.0, year: float = 100.0
) -> list[SeriesClose]:
    """253 daily closes of 100, but the newest, the one 21 closes, 63 and 252 closes before it."""
    values = [100.0] * 253
    values[-1], values[-22], values[-64], values[-253] = last, month, quarter, year
    return [
        SeriesClose(symbol=symbol, date=FIRST_DAY + timedelta(days=n), close=value, ccy="USD",
                    source="yahoo")
        for n, value in enumerate(values)
    ]  # fmt: skip


def industry_signals(store: Store) -> list[tuple[object, ...]]:
    rows = store.query(
        "SELECT slug, title FROM signals WHERE category = 'industry' ORDER BY slug, title"
    )
    return [tuple(row.values()) for row in rows]


# ---------------------------------------------------------------- the industry files
@pytest.mark.parametrize(
    ("fields", "named"),
    [
        pytest.param({}, [], id="without series"),
        pytest.param({"series": [COPPER]}, [("miners", "HG=F", "Copper")], id="with a series"),
    ],
)
def test_an_industry_file_may_name_its_series(
    tmp_path: Path, fields: Fields, named: list[tuple[str, str, str]]
) -> None:
    file = parse_industry(write_industry(tmp_path, "miners", **fields))

    assert [(s.industry, s.symbol, s.name) for s in file.series] == named


def test_the_example_file_names_a_series() -> None:
    assert [s.symbol for s in parse_industry(EXAMPLE).series] == ["HG=F"]


@pytest.mark.parametrize(
    ("series", "error"),
    [
        pytest.param([COPPER, {"symbol": "HG=F", "name": "Copper again"}],
                     "series listed twice: HG=F", id="a symbol twice"),
        pytest.param([{"symbol": "", "name": "Copper"}], "symbol", id="no symbol"),
        pytest.param([{"symbol": "HG=F"}], "name", id="no name"),
    ],
)  # fmt: skip
def test_a_bad_series_is_refused(tmp_path: Path, series: list[Fields], error: str) -> None:
    path = write_industry(tmp_path, "miners", series=series)

    with pytest.raises(ProviderError, match=error):
        parse_industry(path)


def test_each_series_symbol_is_fetched_once(listed: Store, tmp_path: Path) -> None:
    wheat: Fields = {"symbol": "ZW=F", "name": "Wheat"}
    files = [
        parse_industry(write_industry(tmp_path, "copper-miners", series=[COPPER, wheat])),
        parse_industry(write_industry(tmp_path, "royalties", series=[COPPER])),
    ]
    listed.replace_industries(files)

    assert listed.series_symbols() == ["HG=F", "ZW=F"]


def test_an_industry_file_without_its_series_drops_them(listed: Store, tmp_path: Path) -> None:
    with_miners(listed, tmp_path, COPPER, companies=["acme"])

    with_miners(listed, tmp_path, companies=["acme"])

    assert listed.series_symbols() == []


# ---------------------------------------------------------------- the closes
class _DailyTicker:
    """Stands in for yfinance's Ticker: copper's daily closes in USD, one day without a close."""

    days: ClassVar[tuple[tuple[str, float], ...]] = (
        ("2026-12-15", 4.65), ("2026-12-16", math.nan), ("2026-12-17", 4.71),
    )  # fmt: skip
    history_metadata: ClassVar[Mapping[str, str]] = MappingProxyType({"currency": "USD"})

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self.splits = pd.Series([], index=pd.DatetimeIndex([]), dtype=float)

    def history(self, **_: object) -> pd.DataFrame:
        index = pd.DatetimeIndex([day for day, _ in self.days], tz="America/New_York")
        closes = [close for _, close in self.days]
        return pd.DataFrame({"Close": closes, "Adj Close": closes}, index=index)


def test_a_series_keeps_each_trading_days_close(monkeypatch: pytest.MonkeyPatch) -> None:
    import yfinance  # noqa: PLC0415

    monkeypatch.setattr(yfinance, "Ticker", _DailyTicker)

    found = fetch_series_closes("HG=F", WINDOW)

    assert [(c.date, c.close, c.ccy) for c in found] == [
        (date(2026, 12, 15), 4.65, "USD"), (date(2026, 12, 17), 4.71, "USD"),
    ]  # fmt: skip


def test_a_series_without_a_currency_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    import yfinance  # noqa: PLC0415

    class Unpriced(_DailyTicker):
        history_metadata: ClassVar[Mapping[str, str]] = MappingProxyType({})

    monkeypatch.setattr(yfinance, "Ticker", Unpriced)

    with pytest.raises(ProviderError, match="no currency for ZZ=F"):
        fetch_series_closes("ZZ=F", WINDOW)


def test_a_failing_symbol_does_not_stop_the_series_job(watchlist: Watchlist) -> None:
    written: dict[str, int] = {}

    def fetch(symbol: str) -> list[SeriesClose]:
        if symbol == "ZZ=F":
            msg = "Yahoo gives no prices for ZZ=F"
            raise ProviderError(msg)
        return history(symbol, 100.0)[:2]

    def write(symbol: str, closes: Sequence[SeriesClose]) -> int:
        written[symbol] = len(closes)
        return len(closes)

    job = MarketClosesJob[SeriesClose](
        symbols=lambda: ["HG=F", "ZZ=F", "ZW=F"], fetch=fetch, write=write, job=Job.SERIES
    )

    assert job.run(watchlist).lines() == [
        "series: 4 rows, 2 ok, 1 failed (ZZ=F)",
        "  failed  ZZ=F: Yahoo gives no prices for ZZ=F",
    ]


def test_the_series_job_stores_each_named_series_closes(
    listed: Store,
    settings: Settings,
    watchlist: Watchlist,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import yfinance  # noqa: PLC0415

    monkeypatch.setattr(yfinance, "Ticker", _DailyTicker)
    with_miners(listed, tmp_path, COPPER, companies=["acme"])

    with httpx.Client() as client:
        build_jobs(listed, client, settings)[Job.SERIES].run(watchlist)

    assert one(listed, "SELECT count(*), max(close) FROM raw_series_closes") == (2, 4.71)


# ---------------------------------------------------------------- the moves
@pytest.mark.parametrize(
    ("column", "change"),
    [("change_1m_pct", 16.2), ("change_3m_pct", 45.25), ("change_12m_pct", -17.0)],
    ids=["a month", "three months", "a year"],
)
def test_a_series_moves_over_1_3_and_12_months(
    listed: Store, tmp_path: Path, column: str, change: float
) -> None:
    with_miners(listed, tmp_path, COPPER, companies=["acme"])
    listed.replace_series_closes("HG=F", history("HG=F", 116.2, quarter=80.0, year=140.0))

    (row,) = listed.query(f"SELECT {column} AS change FROM series_moves")  # noqa: S608

    assert row["change"] == pytest.approx(change)


def test_the_last_close_is_the_newest(listed: Store, tmp_path: Path) -> None:
    with_miners(listed, tmp_path, COPPER, companies=["acme"])
    listed.replace_series_closes("HG=F", history("HG=F", 116.2))

    assert one(listed, "SELECT date, close FROM series_moves") == (LAST_DAY, 116.2)


def test_a_change_without_its_full_window_is_none(listed: Store, tmp_path: Path) -> None:
    with_miners(listed, tmp_path, COPPER, companies=["acme"])
    listed.replace_series_closes("HG=F", history("HG=F", 116.2)[-100:])

    assert one(listed, "SELECT change_12m_pct FROM series_moves") == (None,)


# ---------------------------------------------------------------- the signal
@pytest.mark.parametrize(
    ("last", "signalled"),
    [
        pytest.param(116.2, [("acme", "Copper +16.2% in a month (HG=F)")], id="up 16.2%"),
        pytest.param(115.0, [("acme", "Copper +15.0% in a month (HG=F)")], id="up 15%, the limit"),
        pytest.param(114.9, [], id="up 14.9%"),
        pytest.param(85.0, [("acme", "Copper -15.0% in a month (HG=F)")], id="down 15%"),
    ],
)
def test_a_series_move_past_the_months_limit_is_a_signal(
    listed: Store, tmp_path: Path, last: float, signalled: list[tuple[str, str]]
) -> None:
    with_miners(listed, tmp_path, COPPER, companies=["acme"])
    listed.replace_series_closes("HG=F", history("HG=F", last))

    assert industry_signals(listed) == signalled


def test_a_series_move_reaches_each_member_and_no_other_company(
    listed: Store, tmp_path: Path
) -> None:
    listed.sync_companies([make_company("acme"), make_company("euro-co"), make_company("other-co")])
    with_miners(listed, tmp_path, COPPER, companies=["acme", "euro-co"])
    listed.replace_series_closes("HG=F", history("HG=F", 120.0))

    assert [slug for slug, _ in industry_signals(listed)] == ["acme", "euro-co"]


def test_a_series_move_is_a_standing_row(listed: Store, tmp_path: Path) -> None:
    with_miners(listed, tmp_path, COPPER, companies=["acme"])
    listed.replace_series_closes("HG=F", history("HG=F", 120.0))

    assert one(listed, "SELECT date, value, standing FROM signals WHERE kind = 'series_move'") == (
        LAST_DAY, pytest.approx(20.0), True,
    )  # fmt: skip


# ---------------------------------------------------------------- the score
def listing(symbol: str, slug: str | None = None) -> ListingFigures:
    return ListingFigures(
        symbol=symbol, slug=slug, name=symbol, as_of=WINDOW.end, ccy="USD", fin_ccy="USD",
        market_cap=1000.0, ebitda=60.0, debt=300.0, cash=100.0, net_income=50.0, revenue=800.0,
        change_52w=0.0, source="yahoo",
    )  # fmt: skip


def test_series_leave_the_score_alone(loaded: Store, tmp_path: Path) -> None:
    with_notes(loaded, "strengthened")
    with_industry(loaded, tmp_path)
    loaded.upsert_listing_figures([listing("ACME", "acme"), *map(listing, "ABC")])
    before = one(loaded, "SELECT score, verdict, reasons FROM scores WHERE slug = 'acme'")
    with_industry(loaded, tmp_path, series=[COPPER])
    loaded.replace_series_closes("HG=F", history("HG=F", 160.0, quarter=50.0, year=300.0))

    assert one(loaded, "SELECT score, verdict, reasons FROM scores WHERE slug = 'acme'") == before
