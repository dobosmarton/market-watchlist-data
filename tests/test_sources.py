from __future__ import annotations

import contextlib
import math
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pandas as pd
import pytest
import respx
from hypothesis import given
from hypothesis import strategies as st

from wl.config import load_watchlist
from wl.models import DateRange, PriceBar
from wl.sources import esef, fx, gleif, sec
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.manual import ManualProvider, WithManualYears
from wl.sources.prices import EuronextProvider, TwelveDataProvider, YahooProvider

from .conftest import fixture_bytes, make_company, us_fact

if TYPE_CHECKING:
    from wl.config import Company, Watchlist
    from wl.models import Fact

OCTOBER = DateRange(date(2026, 10, 1), date(2026, 10, 27))


# ---------------------------------------------------------------- FX
@respx.mock
def test_fx_range(client: httpx.Client) -> None:
    route = respx.get(url__startswith=fx.BASE_URL).mock(
        return_value=httpx.Response(200, content=fixture_bytes("frankfurter_range.json"))
    )
    window = DateRange(date(2026, 10, 26), date(2026, 10, 27))
    rates = fx.fetch_rates(client, window, {"EUR", "USD", "NOK"})
    assert route.calls.last.request.url.params["symbols"] == "NOK,USD"
    assert len(rates) == 8
    assert rates[0].date == date(2026, 10, 26)
    assert {r.base for r in rates} == {"EUR"}


def test_fx_nothing_to_fetch(client: httpx.Client) -> None:
    assert fx.fetch_rates(client, OCTOBER, {"EUR"}) == []


# ---------------------------------------------------------------- SEC
def test_sec_keeps_annual_and_quarterly_forms_and_known_taxonomies() -> None:
    facts = sec.parse_company_facts(make_company(), fixture_bytes("sec_companyfacts.json"), "u")
    assert {f.form for f in facts} == {"10-K", "10-Q"}  # the 8-K is dropped
    revenue = [f for f in facts if f.tag == "Revenues"]
    assert [f.value for f in revenue] == [1296745000, 1669626000, 430081000]
    cash = next(f for f in facts if f.tag == "CashAndCashEquivalentsAtCarryingValue")
    assert cash.period_start is None
    assert {f.taxonomy for f in facts} == {"us-gaap", "dei"}


@respx.mock
def test_sec_fetch_uses_padded_cik(client: httpx.Client) -> None:
    route = respx.get("https://data.sec.gov/api/xbrl/companyfacts/CIK0001234567.json").mock(
        return_value=httpx.Response(200, content=fixture_bytes("sec_companyfacts.json"))
    )
    facts = sec.SecProvider(client).fetch(make_company())
    assert route.called
    assert facts


def test_sec_without_cik_is_a_missing_identifier(client: httpx.Client) -> None:
    with pytest.raises(MissingIdentifierError, match="cik"):
        sec.SecProvider(client).fetch(make_company(cik=None))


# ---------------------------------------------------------------- ESEF
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2025-01-01T00:00:00", (None, date(2024, 12, 31))),
        ("2024-12-31", (None, date(2024, 12, 31))),
        (
            "2024-01-01T00:00:00/2025-01-01T00:00:00",
            (date(2024, 1, 1), date(2024, 12, 31)),
        ),
        ("2024-01-01T00:00:00/2024-12-31T12:00:00", (date(2024, 1, 1), date(2024, 12, 31))),
    ],
)
def test_oim_period(text: str, expected: tuple[date | None, date]) -> None:
    assert esef.parse_period(text) == expected


@given(st.dates(min_value=date(2000, 1, 2), max_value=date(2100, 1, 1)))
def test_oim_midnight_instant_is_previous_day(day: date) -> None:
    start, end = esef.parse_period(f"{day.isoformat()}T00:00:00")
    assert start is None
    assert (day - end).days == 1


@respx.mock
def test_esef_fetch(client: httpx.Client, watchlist: Watchlist) -> None:
    listing = respx.get(f"{esef.BASE}/api/filings").mock(
        return_value=httpx.Response(200, content=fixture_bytes("xbrl_filings.json"))
    )
    report = respx.get(url__regex=r".*/ESEF/NL/1/report\.json").mock(
        return_value=httpx.Response(200, content=fixture_bytes("oim_report.json"))
    )
    facts = esef.EsefProvider(client).fetch(watchlist.get("euro-co"))

    params = listing.calls.last.request.url.params
    assert params["filter[entity.identifier]"] == "EXAMPLE0LEI000000001"
    assert report.called  # the newer of the two 2024 filings
    by_tag = {f.tag: f for f in facts}
    assert set(by_tag) == {
        "Revenue",
        "ProfitLossFromOperatingActivities",
        "CashAndCashEquivalents",
        "WeightedAverageShares",
    }
    assert by_tag["Revenue"].value == 3_300_000_000  # consolidated, not the segment value
    assert by_tag["Revenue"].unit == "EUR"
    assert by_tag["WeightedAverageShares"].unit == "shares"
    assert by_tag["Revenue"].period_end == date(2024, 12, 31)
    assert by_tag["Revenue"].filed == date(2025, 4, 1)


@respx.mock
def test_esef_reads_only_the_annual_reports(client: httpx.Client, watchlist: Watchlist) -> None:
    # the newest filing is a half-year report; with a budget of one filing, the annual report
    # is still the one read
    respx.get(f"{esef.BASE}/api/filings").mock(
        return_value=httpx.Response(200, content=fixture_bytes("xbrl_filings_with_interim.json"))
    )
    interim = respx.get(url__regex=r".*/2025-06-30/ESEF/NL/0/report\.json")
    annual = respx.get(url__regex=r".*/2024-12-31/ESEF/NL/1/report\.json").mock(
        return_value=httpx.Response(200, content=fixture_bytes("oim_report.json"))
    )
    facts = esef.EsefProvider(client, max_filings=1).fetch(watchlist.get("euro-co"))
    assert (annual.called, interim.called, {f.period_end for f in facts}) == (
        True, False, {date(2024, 12, 31)},
    )  # fmt: skip


@respx.mock
def test_esef_without_an_annual_report_in_the_year_end_month_fails(
    client: httpx.Client, watchlist: Watchlist
) -> None:
    respx.get(f"{esef.BASE}/api/filings").mock(
        return_value=httpx.Response(200, content=fixture_bytes("xbrl_filings.json"))
    )
    june_year = watchlist.get("euro-co").model_copy(update={"fiscal_year_end_month": 6})
    with pytest.raises(ProviderError, match="fiscal_year_end_month 6"):
        esef.EsefProvider(client).fetch(june_year)


def test_esef_without_lei_is_a_missing_identifier(client: httpx.Client) -> None:
    with pytest.raises(MissingIdentifierError, match="lei"):
        esef.EsefProvider(client).fetch(make_company(financials="esef"))


# ---------------------------------------------------------------- manual
ROOT = Path(__file__).parent.parent
ACME_YEAR = """
currency: USD
money_unit: millions
shares_unit: millions
years:
  - period_end: 2024-12-31
    source_url: https://example.com/acme-2024.pdf
    revenue: 2000
    net_income: 100
    cash: 500
    shares_diluted: 100
    eps_diluted: 1.0
"""


def _manual(tmp_path: Path, text: str) -> ManualProvider:
    (tmp_path / "acme.yaml").write_text(text)
    return ManualProvider(tmp_path)


def test_manual_figures_become_scaled_facts(tmp_path: Path) -> None:
    facts = {f.tag: f for f in _manual(tmp_path, ACME_YEAR).fetch(make_company())}
    assert facts["revenue"].value == 2e9
    assert (facts["revenue"].period_start, facts["revenue"].unit) == (date(2024, 1, 1), "USD")
    assert (facts["cash"].period_start, facts["shares_diluted"].unit) == (None, "shares")
    assert (facts["eps_diluted"].value, facts["eps_diluted"].unit) == (1.0, "USD/shares")
    assert {f.taxonomy for f in facts.values()} == {"manual"}


def test_typed_equity_is_a_year_end_figure_and_gross_profit_the_years(tmp_path: Path) -> None:
    text = f"{ACME_YEAR}    gross_profit: 800\n    equity: 1500\n"
    facts = {f.tag: f for f in _manual(tmp_path, text).fetch(make_company())}
    assert (facts["gross_profit"].period_start, facts["equity"].period_start) == (
        date(2024, 1, 1), None,
    )  # fmt: skip


def test_manual_without_a_file_is_a_missing_identifier(tmp_path: Path) -> None:
    with pytest.raises(MissingIdentifierError, match=r"acme\.yaml"):
        ManualProvider(tmp_path).fetch(make_company())


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (("currency: USD", "currency: EUR"), "reporting_ccy"),
        (("2024-12-31", "2024-06-30"), "fiscal_year_end_month"),
        (("cash: 500", "cash_flow: 500"), "cash_flow"),
        (("    revenue: 2000\n", ""), "revenue"),
    ],
)
def test_manual_rejects_bad_files(tmp_path: Path, change: tuple[str, str], message: str) -> None:
    with pytest.raises(ProviderError, match=message):
        _manual(tmp_path, ACME_YEAR.replace(*change)).fetch(make_company())


ACME_HALVES = """
interim:
  - period_end: 2025-06-30
    months: 6
    source_url: https://example.com/acme-h1-2025.pdf
    revenue: 1500
    net_income: 80
    cash: 600
  - period_end: 2024-06-30
    months: 6
    source_url: https://example.com/acme-h1-2025.pdf
    revenue: 900
    net_income: 40
"""


def test_typed_interim_periods_become_year_to_date_facts(tmp_path: Path) -> None:
    facts = _manual(tmp_path, ACME_YEAR + ACME_HALVES).fetch(make_company())
    assert [
        (f.tag, f.period_start, f.value, f.fiscal_period, f.form)
        for f in facts
        if f.period_end == date(2025, 6, 30)
    ] == [
        ("revenue", date(2025, 1, 1), 1.5e9, "H1", "interim"),
        ("net_income", date(2025, 1, 1), 8e7, "H1", "interim"),
        ("cash", None, 6e8, "H1", "interim"),
    ]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (("2025-06-30\n    months: 6", "2025-06-30\n    months: 3"), "is not 3 months into"),
        (("2024-06-30", "2023-06-30"), "needs the same period a year earlier"),
        (("    cash: 600\n", "    cash: 600\n    shares_diluted: 100\n"), "shares_diluted"),
    ],
)
def test_manual_rejects_bad_interim_periods(
    tmp_path: Path, change: tuple[str, str], message: str
) -> None:
    with pytest.raises(ProviderError, match=message):
        _manual(tmp_path, ACME_YEAR + ACME_HALVES.replace(*change)).fetch(make_company())


ACME_ADJUSTMENTS = """
adjustments:
  - period_end: 2024-12-31
    source_url: https://example.com/acme-2024.pdf
    one_off_gains: 45
    note: gain on the sale of the widgets division, in other operating income
"""
ADJUSTMENTS_ONLY = "currency: USD\nmoney_unit: millions\nshares_unit: millions\n" + ACME_ADJUSTMENTS


def test_typed_adjustments_become_fiscal_year_facts(tmp_path: Path) -> None:
    (fact,) = _manual(tmp_path, ADJUSTMENTS_ONLY).fetch(make_company())
    assert (fact.tag, fact.period_start, fact.period_end, fact.value, fact.form) == (
        "one_off_gains",
        date(2024, 1, 1),
        date(2024, 12, 31),
        4.5e7,
        "manual",
    )


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (ADJUSTMENTS_ONLY.replace("2024-12-31", "2024-06-30"), "fiscal_year_end_month"),
        (ADJUSTMENTS_ONLY.replace("    note: gain on the sale", "    # gain on the sale"), "note"),
        (ADJUSTMENTS_ONLY.replace(ACME_ADJUSTMENTS, "\n"), "no years, interim periods or adjust"),
    ],
    ids=["outside the fiscal year end month", "without a note", "nothing typed"],
)
def test_manual_rejects_bad_adjustments(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(ProviderError, match=message):
        _manual(tmp_path, text).fetch(make_company())


class _Filed:
    def fetch(self, company: Company) -> list[Fact]:
        h1 = us_fact("Revenues", 1e9, start=date(2025, 1, 1), end=date(2025, 6, 30))
        return [h1.model_copy(update={"slug": company.slug, "form": "10-Q"})]


def test_typed_years_are_added_to_filed_facts_when_there_is_a_file(tmp_path: Path) -> None:
    provider = WithManualYears(_Filed(), ManualProvider(tmp_path))
    assert [f.source for f in provider.fetch(make_company())] == ["sec"]
    (tmp_path / "acme.yaml").write_text(ACME_YEAR)
    sources = {f.source for f in provider.fetch(make_company())}
    assert sources == {"sec", "manual"}


def test_example_manual_file_matches_the_example_watchlist() -> None:
    sap = load_watchlist(ROOT / "watchlist.example.yaml").get("sap")
    facts = ManualProvider(ROOT / "financials.example").fetch(sap)
    assert next(f.value for f in facts if f.tag == "revenue") == 36.8e9


# ---------------------------------------------------------------- prices
def _euro_listed(isin: str | None = "NL0000000018") -> Company:
    return make_company(isin=isin, mic="XAMS", ccy="EUR", prices="euronext")


EURONEXT_URL = "https://live.euronext.com/en/ajax/AwlHistoricalPrice/getFullDownloadAjax/"


@respx.mock
def test_euronext(client: httpx.Client) -> None:
    route = respx.get(f"{EURONEXT_URL}NL0000000018-XAMS").mock(
        return_value=httpx.Response(200, content=fixture_bytes("euronext_history.csv"))
    )
    bars = EuronextProvider(client, OCTOBER).fetch(_euro_listed())
    assert route.calls.last.request.url.params["startdate"] == "2026-10-01"
    assert (bars[0].date, bars[0].close, bars[0].volume) == (date(2026, 10, 30), 1412.8, 818682)
    assert {(b.ccy, b.source) for b in bars} == {("EUR", "euronext")}
    assert [b.date for b in bars][-1] == date(2026, 10, 28)  # the 25th was a holiday row
    assert len(bars) == 3


@respx.mock
@pytest.mark.parametrize(
    ("body", "message"),
    [(b'"Historical Data"\nDate;Open;High;Low;Last;Close\n', "no prices"), (b"<html>", "Date")],
)
def test_euronext_without_rows_is_an_error(client: httpx.Client, body: bytes, message: str) -> None:
    respx.get(url__startswith=EURONEXT_URL).mock(return_value=httpx.Response(200, content=body))
    with pytest.raises(ProviderError, match=message):
        EuronextProvider(client, OCTOBER).fetch(_euro_listed())


def test_euronext_without_isin_is_a_missing_identifier(client: httpx.Client) -> None:
    with pytest.raises(MissingIdentifierError):
        EuronextProvider(client, OCTOBER).fetch(_euro_listed(isin=None))


class _YahooTicker:
    """Stands in for yfinance's Ticker: three sessions, one missing its open, one its close."""

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol

    def history(self, **_: object) -> pd.DataFrame:
        index = pd.DatetimeIndex(["2026-10-28", "2026-10-29", "2026-10-30"], tz="Europe/Berlin")
        return pd.DataFrame(
            {
                "Open": [10.0, math.nan, 11.0],
                "High": [10.5, 10.8, 11.2],
                "Low": [9.8, 10.1, 10.9],
                "Close": [10.2, 10.6, math.nan],
                "Volume": [1200, 1500, 900],
            },
            index=index,
        )


@pytest.fixture
def yahoo_bars(monkeypatch: pytest.MonkeyPatch) -> list[PriceBar]:
    import yfinance  # noqa: PLC0415

    monkeypatch.setattr(yfinance, "Ticker", _YahooTicker)
    return YahooProvider(OCTOBER).fetch(make_company(ccy="EUR", prices="yahoo"))


def test_yahoo_drops_a_session_without_its_close(yahoo_bars: list[PriceBar]) -> None:
    assert [(b.date, b.close) for b in yahoo_bars] == [
        (date(2026, 10, 28), 10.2), (date(2026, 10, 29), 10.6),
    ]  # fmt: skip


def test_yahoo_keeps_a_missing_price_unknown_never_nan(yahoo_bars: list[PriceBar]) -> None:
    assert [(b.open, b.volume) for b in yahoo_bars] == [(10.0, 1200.0), (None, 1500.0)]


@respx.mock
def test_twelvedata(client: httpx.Client) -> None:
    route = respx.get(TwelveDataProvider.url).mock(
        return_value=httpx.Response(200, content=fixture_bytes("twelvedata_series.json"))
    )
    bars = TwelveDataProvider(client, "k", OCTOBER, sleep=lambda _: None).fetch(make_company())
    request = route.calls.last.request
    assert request.url.params["symbol"] == "ACME"
    assert "apikey" not in request.url.params
    assert request.headers["Authorization"] == "apikey k"
    assert [b.close for b in bars] == [204.5, 208.0]
    assert bars[0].ccy == "USD"


@respx.mock
@pytest.mark.parametrize("payload", [{"status": "ok", "values": []}, {"status": "error"}])
def test_twelvedata_waits_after_every_request(client: httpx.Client, payload: object) -> None:
    respx.get(TwelveDataProvider.url).mock(return_value=httpx.Response(200, json=payload))
    sleeps: list[float] = []
    provider = TwelveDataProvider(client, "k", OCTOBER, sleep=sleeps.append)
    with contextlib.suppress(ProviderError):
        provider.fetch(make_company())
    assert sleeps == [7.5]  # free plan: 8 requests a minute


@respx.mock
def test_twelvedata_error(client: httpx.Client) -> None:
    respx.get(TwelveDataProvider.url).mock(
        return_value=httpx.Response(200, json={"status": "error", "message": "plan limit"})
    )
    provider = TwelveDataProvider(client, "k", OCTOBER, sleep=lambda _: None)
    with pytest.raises(ProviderError, match="plan limit"):
        provider.fetch(make_company())


# ---------------------------------------------------------------- GLEIF and retries
@respx.mock
def test_gleif(client: httpx.Client) -> None:
    respx.get(gleif.URL).mock(
        side_effect=[
            httpx.Response(200, content=fixture_bytes("gleif.json")),
            httpx.Response(200, json={"data": []}),
        ]
    )
    assert gleif.lei_for_isin(client, "NL0000000018") == "EXAMPLE0LEI000000001"
    assert gleif.lei_for_isin(client, "NL0000000000") is None


@respx.mock
def test_transient_errors_are_retried(client: httpx.Client) -> None:
    route = respx.get(gleif.URL).mock(
        side_effect=[
            httpx.Response(503),
            httpx.Response(200, content=fixture_bytes("gleif.json")),
        ]
    )
    assert gleif.lei_for_isin(client, "NL0000000018") == "EXAMPLE0LEI000000001"
    assert route.call_count == 2


@respx.mock
def test_client_errors_are_not_retried(client: httpx.Client) -> None:
    route = respx.get(gleif.URL).mock(return_value=httpx.Response(404))
    with pytest.raises(httpx.HTTPStatusError):
        gleif.lei_for_isin(client, "NL0000000018")
    assert route.call_count == 1


# ---------------------------------------------------------------------- company lookup
@respx.mock
def test_sec_search_puts_the_exact_ticker_first(client: httpx.Client) -> None:
    respx.get(sec.TICKERS_URL).mock(
        return_value=httpx.Response(200, content=fixture_bytes("sec_company_tickers.json"))
    )
    submissions = respx.get(url__startswith="https://data.sec.gov/submissions/").mock(
        return_value=httpx.Response(200, content=fixture_bytes("sec_submissions.json"))
    )
    matches = sec.search_tickers(client, "aapl", detailed=1)
    assert [(m.ticker, m.cik, m.fiscal_year_end_month) for m in matches] == [("AAPL", 320193, 9)]
    by_name = sec.search_tickers(client, "apple", detailed=0)
    assert [m.ticker for m in by_name] == ["AAPL", "APLE"]
    assert submissions.call_count == 1
    assert submissions.calls.last.request.url.path == "/submissions/CIK0000320193.json"


@respx.mock
def test_sec_search_keeps_registrants_without_an_exchange(client: httpx.Client) -> None:
    respx.get(sec.TICKERS_URL).mock(
        return_value=httpx.Response(200, content=fixture_bytes("sec_company_tickers.json"))
    )
    (match,) = sec.search_tickers(client, "example holdings", detailed=0)
    assert (match.ticker, match.exchange) == ("EXMP", None)


@respx.mock
def test_gleif_search_returns_each_entity_once_with_its_isins(client: httpx.Client) -> None:
    respx.get(gleif.FUZZY_URL).mock(
        return_value=httpx.Response(200, content=fixture_bytes("gleif_fuzzy.json"))
    )
    lei = "529900D6BF99LW9R2E68"
    respx.get(f"{gleif.URL}/{lei}").mock(
        return_value=httpx.Response(200, content=fixture_bytes("gleif_record.json"))
    )
    isins = respx.get(f"{gleif.URL}/{lei}/isins").mock(
        return_value=httpx.Response(200, content=fixture_bytes("gleif_isins.json"))
    )
    (match,) = gleif.search_entities(client, "SAP SE")
    assert (match.lei, match.legal_name, match.country, match.status) == (
        lei, "SAP SE", "DE", "ACTIVE",
    )  # fmt: skip
    assert "DE0007164600" in match.isins
    assert isins.calls.last.request.url.params["page[size]"] == str(gleif.MAX_ISINS)
