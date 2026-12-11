from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import httpx
import pytest
import respx

from wl.http import TOOL_USER_AGENT, make_client, user_agent_for
from wl.signal_sources import (
    UNCOVERED,
    WITH_FILINGS,
    Skipped,
    Uncovered,
    filings_source,
    insiders_source,
)
from wl.sources import bafin, gleif, nasdaq_nordic, newsweb
from wl.sources.base import MissingIdentifierError, ProviderError

from .conftest import fixture_bytes, make_company

if TYPE_CHECKING:
    from wl.config import Company
    from wl.settings import Settings
    from wl.store import Store

SINCE = date(2025, 11, 15)
GERMAN = make_company("acme-ag", cik=None, isin="DE000ACME001", mic="XETR", ccy="EUR")
OSLO = make_company("oslo-co", cik=None, isin="NO0000000001", mic="XOSL", ccy="NOK")
COPENHAGEN = make_company(
    "cph-co", cik=None, isin="DK0000000001", mic="XCSE", ccy="DKK", lei="EXAMPLE0LEI000000002"
)
COPENHAGEN_NO_LEI = make_company("cph-co", cik=None, isin="DK0000000001", mic="XCSE", ccy="DKK")
AMSTERDAM = make_company("ams-co", cik=None, isin="NL0000000001", mic="XAMS", ccy="EUR")


def no_pause(_seconds: float) -> None:
    pass


# ---------------------------------------------------------------- which source
@pytest.mark.parametrize(
    ("company", "filings", "insiders"),
    [
        (make_company(), "sec", "sec"),
        (GERMAN, UNCOVERED, "bafin"),
        (OSLO, "newsweb", WITH_FILINGS),
        (COPENHAGEN, "nasdaq", WITH_FILINGS),
        (AMSTERDAM, UNCOVERED, UNCOVERED),
    ],
    ids=["sec-registrant", "german", "oslo", "copenhagen", "amsterdam"],
)
def test_sources_follow_the_identifiers(company: Company, filings: str, insiders: str) -> None:
    assert (filings_source(company), insiders_source(company)) == (filings, insiders)


def test_an_uncovered_listing_says_which_market_lacks_a_source() -> None:
    with pytest.raises(MissingIdentifierError, match="no free filings source for a XAMS listing"):
        Uncovered[object]("filings").fetch(AMSTERDAM)


def test_a_skipped_job_gives_its_reason() -> None:
    with pytest.raises(MissingIdentifierError, match="comes with the filings"):
        Skipped[object]("comes with the filings").fetch(OSLO)


# ---------------------------------------------------------------- BaFin
def test_bafin_rows_become_trades() -> None:
    trades = bafin.parse_dealings(
        "acme-ag", "DE000ACME001", fixture_bytes("bafin_dealings.csv"), SINCE
    )
    # the zero-priced "Sonstiges" row cannot be sized and the 2024 row is before SINCE
    assert [(t.person, t.code, t.acquired, t.trade_date) for t in trades] == [
        ("Roe, Richard", "S", False, date(2026, 11, 5)),
        ("Doe, Jane", "P", True, date(2026, 10, 30)),
        ("Poe, Sam", "P", True, date(2026, 8, 11)),
    ]
    sale, buy, usd = trades
    assert (sale.shares, sale.price, sale.ccy, sale.role) == (3000, 100, "EUR", "Supervisory board")
    assert (buy.shares, buy.filed, buy.role) == (
        pytest.approx(600),
        date(2026, 10, 30),
        "Management board",
    )
    assert (usd.ccy, usd.shares, usd.role) == ("USD", 200, "Closely associated person")
    assert (buy.security, buy.derivative, buy.planned, buy.source) == (
        "Share",
        False,
        False,
        "bafin",
    )
    assert buy.url == bafin.search_url("DE000ACME001")
    again = bafin.parse_dealings(
        "acme-ag", "DE000ACME001", fixture_bytes("bafin_dealings.csv"), SINCE
    )
    assert [t.id for t in again] == [t.id for t in trades]  # ids are stable across runs
    assert len({t.id for t in trades}) == 3


def test_bafin_page_instead_of_csv_is_an_error() -> None:
    with pytest.raises(ProviderError, match="CSV"):
        bafin.parse_dealings("acme-ag", "DE000ACME001", b"<html>Wartung</html>", SINCE)


@respx.mock
def test_bafin_fetch_asks_by_isin(client: httpx.Client) -> None:
    route = respx.get(bafin.URL).mock(
        return_value=httpx.Response(200, content=fixture_bytes("bafin_dealings.csv"))
    )
    assert len(bafin.BafinProvider(client, SINCE).fetch(GERMAN)) == 3
    assert route.calls.last.request.url.params["emittentIsin"] == "DE000ACME001"


def test_bafin_needs_a_german_isin(client: httpx.Client) -> None:
    with pytest.raises(MissingIdentifierError, match="German ISIN"):
        bafin.BafinProvider(client, SINCE).fetch(OSLO)


# ---------------------------------------------------------------- Oslo NewsWeb
def test_newsweb_messages_become_filings() -> None:
    filings, overflow = newsweb.parse_messages("oslo-co", fixture_bytes("newsweb_list.json"))
    assert not overflow
    first = filings[1]
    assert (first.id, first.date, first.form, first.title) == (
        "900003", date(2026, 11, 2), "MANAGERS\u2019 TRANSACTION", "TRADE BY PRIMARY INSIDER",
    )  # fmt: skip
    assert first.url == "https://newsweb.oslobors.no/message/900003"


@respx.mock
def test_newsweb_splits_a_window_that_overflows(client: httpx.Client) -> None:
    payload = json.loads(fixture_bytes("newsweb_list.json"))

    def answer(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        days = (date.fromisoformat(params["toDate"]) - date.fromisoformat(params["fromDate"])).days
        assert params["issuer"] == "OSLO-CO"
        return httpx.Response(200, json={"data": {**payload["data"], "overflow": days > 45}})

    route = respx.post(newsweb.LIST_URL).mock(side_effect=answer)
    since = datetime.now(UTC).date() - timedelta(days=60)
    pauses: list[float] = []
    filings = newsweb.NewswebProvider(client, since, pauses.append).fetch(OSLO)
    assert route.call_count == 3  # the 61 days overflow, so each half is asked for again
    assert len(filings) == 5  # the same messages in both halves are kept once
    assert pauses == [newsweb.PAUSE_S] * 3


def test_newsweb_asks_for_consecutive_windows_up_to_today() -> None:
    windows = list(newsweb.windows(date(2026, 1, 1), date(2026, 7, 1)))
    assert windows == [
        (date(2026, 1, 1), date(2026, 3, 31)),
        (date(2026, 4, 1), date(2026, 6, 29)),
        (date(2026, 6, 30), date(2026, 7, 1)),
    ]


def test_newsweb_needs_an_oslo_listing(client: httpx.Client) -> None:
    with pytest.raises(MissingIdentifierError, match="XOSL"):
        newsweb.NewswebProvider(client, SINCE, no_pause).fetch(COPENHAGEN)


# ---------------------------------------------------------------- Nasdaq Nordic
@respx.mock
def test_nasdaq_finds_the_issuer_by_its_gleif_name_and_pages_back_to_the_start(
    client: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    respx.get(f"{gleif.URL}/EXAMPLE0LEI000000002").mock(
        return_value=httpx.Response(200, content=fixture_bytes("gleif_cph_record.json"))
    )
    items = json.loads(fixture_bytes("nasdaq_news.json"))["results"]["item"]
    pages = iter([items[:0], items[:2], items[2:4]])  # the capitalised name finds nothing
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"results": {"item": next(pages)}})

    respx.get(nasdaq_nordic.URL).mock(side_effect=answer)
    monkeypatch.setattr(nasdaq_nordic, "PAGE", 2)
    since = date(2026, 10, 27)  # the last item (26 Oct) is older, so paging stops there
    filings = nasdaq_nordic.NasdaqNordicProvider(client, since, no_pause).fetch(COPENHAGEN)
    assert [f.id for f in filings] == ["7003", "7002", "7001"]
    assert [(r.url.params["company"], r.url.params["start"]) for r in seen] == [
        ("COPENHAGEN CO A/S", "0"), ("Copenhagen Co A/S", "0"), ("Copenhagen Co A/S", "2"),
    ]  # fmt: skip
    first = filings[0]
    assert (first.date, first.form, first.source) == (
        date(2026, 11, 5), "Managers' Transactions", "nasdaq",
    )  # fmt: skip


def test_nasdaq_needs_a_nordic_listing(client: httpx.Client) -> None:
    with pytest.raises(MissingIdentifierError, match="Nasdaq Nordic"):
        nasdaq_nordic.NasdaqNordicProvider(client, SINCE, no_pause).fetch(OSLO)


@respx.mock
def test_nasdaq_without_an_lei_looks_it_up_by_isin(client: httpx.Client) -> None:
    respx.get(gleif.URL, params={"filter[isin]": "DK0000000001"}).mock(
        return_value=httpx.Response(200, json={"data": []})
    )
    with pytest.raises(MissingIdentifierError, match="no LEI"):
        nasdaq_nordic.NasdaqNordicProvider(client, SINCE, no_pause).fetch(COPENHAGEN_NO_LEI)


# ---------------------------------------------------------------- signals
def test_exchange_announcements_and_bafin_trades_become_signals(loaded: Store) -> None:
    oslo, _ = newsweb.parse_messages("euro-co", fixture_bytes("newsweb_list.json"))
    copenhagen = nasdaq_nordic.parse_news("euro-co", fixture_bytes("nasdaq_news.json"))
    loaded.upsert_filings([*oslo, *copenhagen])
    loaded.upsert_insider_trades(
        bafin.parse_dealings("euro-co", "DE000ACME001", fixture_bytes("bafin_dealings.csv"), SINCE)
    )
    rows = loaded.query(
        "SELECT source, category, kind, title FROM signals WHERE slug = 'euro-co' "
        "AND category IN ('insider', 'filing') ORDER BY date DESC, kind"
    )
    assert [(r["source"], r["category"], r["kind"]) for r in rows] == [
        ("newsweb", "filing", "announcement"),
        ("nasdaq", "insider", "insider_notice"),
        ("bafin", "insider", "insider_sale"),
        ("newsweb", "insider", "insider_notice"),
        ("bafin", "insider", "insider_buy"),
        ("bafin", "insider", "insider_cluster"),  # Poe's buy 80 days before Doe's
        ("newsweb", "filing", "new_report"),
        ("nasdaq", "filing", "new_report"),
        ("nasdaq", "filing", "major_holder"),
        ("newsweb", "filing", "inside_information"),
        ("bafin", "insider", "insider_buy"),
    ]  # an invitation and a buy-back report are left out
    titles = {r["title"] for r in rows}
    assert (
        "Roe, Richard (Supervisory board) sold 3,000 shares (about EUR 300k) in November 2026"
        in titles
    )
    assert "Doe, Jane (Management board) bought 600 shares (about EUR 53k) at 88.10 EUR" in titles
    assert "Insider notice: TRADE BY PRIMARY INSIDER" in titles


@respx.mock
def test_the_client_sends_the_contact_address_to_sec_hosts_only(settings: Settings) -> None:
    sec = respx.get("https://data.sec.gov/x").mock(return_value=httpx.Response(200))
    other = respx.get("https://api.gleif.org/x").mock(return_value=httpx.Response(200))
    with make_client(settings) as client:
        client.get("https://data.sec.gov/x")
        client.get("https://api.gleif.org/x")
    assert sec.calls.last.request.headers["User-Agent"] == settings.sec_user_agent
    assert other.calls.last.request.headers["User-Agent"] == TOOL_USER_AGENT


@pytest.mark.parametrize(
    ("host", "user_agent"),
    [("sec.gov", "me"), ("www.sec.gov", "me"), ("notsec.gov", TOOL_USER_AGENT)],
)
def test_user_agent_for_each_host(host: str, user_agent: str) -> None:
    assert user_agent_for(host, "me") == user_agent
