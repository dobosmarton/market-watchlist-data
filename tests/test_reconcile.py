from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, cast

import anyio
import pytest
from mcp import Client

from wl import watchlist_file
from wl.config import Watchlist
from wl.mcp_server import build_server
from wl.reconcile import (
    BrokerHolding,
    BrokerRecords,
    BrokerTrade,
    FieldGap,
    Instrument,
    TradesReport,
    Unfound,
    company_of,
    compare,
    compare_holdings,
    compare_trades,
    compare_watchlist,
)
from wl.sources.trades import TradeEntry

from .conftest import make_company

if TYPE_CHECKING:
    from pathlib import Path

    from mcp.types import CallToolResult

    from wl.settings import Settings

ACME_ISIN = "US0000000001"
COMPANIES = (
    make_company("acme", isin=ACME_ISIN),
    make_company("euro-co", ccy="EUR", isin=None, mic="XAMS"),
    make_company("twin", isin=None, mic="XNAS"),
)
WATCHLIST = Watchlist(companies=COMPANIES)
ACME = Instrument(isin=ACME_ISIN, ticker="ACME")


def ours(
    trade_id: str, day: str, side: str = "buy", shares: float = 2, **more: object
) -> TradeEntry:
    fields = {"id": trade_id, "slug": "acme", "date": day, "side": side, "shares": shares}
    return TradeEntry.model_validate({"price": 40.0, **fields, **more})


def theirs(
    trade_id: str, day: str, side: str = "buy", shares: float = 2, **more: object
) -> BrokerTrade:
    fields = {"id": trade_id, "date": day, "side": side, "shares": shares, "instrument": ACME}
    return BrokerTrade.model_validate({"price": 40.0, "ccy": "USD", **fields, **more})


def trades_report(
    broker: list[BrokerTrade], file: list[TradeEntry], since: date | None = None
) -> TradesReport:
    return compare_trades(broker, file, COMPANIES, since)


# ---------------------------------------------------------------- instruments
def test_an_instrument_is_found_by_isin_then_by_ticker() -> None:
    assert company_of(Instrument(isin=ACME_ISIN.lower(), ticker="OTHER"), COMPANIES) == COMPANIES[0]
    assert company_of(Instrument(ticker=" euro-co ", mic="xams"), COMPANIES) == COMPANIES[1]
    assert company_of(Instrument(isin="NL0000000002", ticker="EURO-CO"), COMPANIES) == COMPANIES[1]


@pytest.mark.parametrize(
    ("instrument", "reason"),
    [
        # a company whose ISIN differs is another security, whatever its ticker
        (Instrument(isin="GB0000000003", ticker="ACME"),
         "no company with ISIN GB0000000003 or ticker ACME"),
        (Instrument(isin="GB0000000003"), "no company with ISIN GB0000000003"),
        (Instrument(ticker="EURO-CO", mic="XNYS"), "no company with ticker EURO-CO"),
        (Instrument(name="Acme Corp"), "no ISIN and no ticker given"),
    ],
)  # fmt: skip
def test_an_instrument_that_is_none_of_ours_says_why(instrument: Instrument, reason: str) -> None:
    assert company_of(instrument, COMPANIES) == Unfound(reason)


def test_a_ticker_two_companies_share_matches_none() -> None:
    twin_two = make_company("twin-two", isin=None, mic="XLON", ticker="TWIN")
    companies = (*COMPANIES, twin_two)
    assert company_of(Instrument(ticker="TWIN"), companies) == Unfound(
        "ticker TWIN matches twin, twin-two; give its ISIN or exchange"
    )
    assert company_of(Instrument(ticker="TWIN", mic="XLON"), companies) == twin_two


# ---------------------------------------------------------------- trades
def test_a_broker_trade_with_a_listed_id_is_known() -> None:
    report = trades_report([theirs("OR-1", "2026-11-02")], [ours("OR-1", "2026-11-02")])
    assert (report.matched, report.missing, report.differs, report.only_in_file) == (1, (), (), ())


def test_a_typed_trade_matches_by_company_day_side_and_shares() -> None:
    file = [
        ours("acme-20261102-1", "2026-11-02", shares=5),
        ours("acme-20261102-2", "2026-11-02", shares=2),
        ours("acme-20261102-3", "2026-11-02", side="sell", shares=2),
    ]
    report = trades_report([theirs("OR-9", "2026-11-02", shares=2)], file)
    assert report.matched == 1
    assert report.missing == ()
    assert [entry.id for entry in report.only_in_file] == ["acme-20261102-1", "acme-20261102-3"]


def test_a_trade_the_file_lacks_is_missing_and_ready_to_add() -> None:
    late = theirs("OR-2", "2026-11-05", fee=1.0, eur_rate=1.1)
    early = theirs("OR-1", "2026-11-01")
    report = trades_report([late, early], [])
    assert [entry.id for entry in report.missing] == ["OR-1", "OR-2"]
    assert report.missing[1] == TradeEntry(
        id="OR-2", slug="acme", date=date(2026, 11, 5), side="buy", shares=2, price=40.0,
        fee=1.0, eur_rate=1.1,
    )  # fmt: skip
    assert report.since == date(2026, 11, 1)


def test_an_order_filled_in_parts_gets_one_id_per_part() -> None:
    parts = [theirs("OR-1", "2026-11-01", shares=1), theirs("OR-1", "2026-11-01", shares=3)]
    assert [e.id for e in trades_report(parts, []).missing] == ["OR-1", "OR-1-2"]
    filed = [ours("OR-1", "2026-11-01", shares=1), ours("OR-1-2", "2026-11-01", shares=3)]
    assert trades_report(parts, filed).matched == 2


def test_a_matched_trade_with_another_price_differs() -> None:
    broker = [theirs("OR-1", "2026-11-02", price=41.0, fee=1.0), theirs("OR-2", "2026-11-03")]
    file = [ours("OR-1", "2026-11-02", price=40.001), ours("OR-2", "2026-11-03", price=40.003)]
    (gap,) = trades_report(broker, file).differs  # 40.003 against 40.0 is rounding
    assert (gap.id, gap.broker_id, gap.slug) == ("OR-1", "OR-1", "acme")
    assert gap.gaps == (
        FieldGap(field="price", ours=40.001, broker=41.0),
        FieldGap(field="fee", ours=0.0, broker=1.0),
    )


def test_a_matched_trade_with_another_share_count_differs() -> None:
    (gap,) = trades_report(
        [theirs("OR-1", "2026-11-02", shares=3)], [ours("OR-1", "2026-11-02")]
    ).differs
    assert gap.gaps == (FieldGap(field="shares", ours=2.0, broker=3.0),)


def test_a_trade_a_day_apart_is_the_same_trade_with_another_date() -> None:
    report = trades_report([theirs("OR-1", "2026-11-03")], [ours("x", "2026-11-02")])
    (gap,) = report.differs
    assert gap.gaps == (FieldGap(field="date", ours=date(2026, 11, 2), broker=date(2026, 11, 3)),)
    two_days = trades_report(
        [theirs("OR-1", "2026-11-04")], [ours("x", "2026-11-02")], since=date(2026, 11, 1)
    )
    assert (len(two_days.missing), len(two_days.only_in_file)) == (1, 1)


def test_a_listed_id_in_another_currency_or_side_differs() -> None:
    broker = [theirs("OR-1", "2026-11-02", side="sell", ccy="eur")]
    (gap,) = trades_report(broker, [ours("OR-1", "2026-11-02")]).differs
    assert gap.gaps == (
        FieldGap(field="side", ours="buy", broker="sell"),
        FieldGap(field="ccy", ours="USD", broker="EUR"),
    )


def test_a_file_trade_the_broker_lacks_is_listed() -> None:
    file = [ours("OR-1", "2026-11-02"), ours("OR-5", "2026-11-04")]
    report = trades_report([theirs("OR-1", "2026-11-02")], file)
    assert [entry.id for entry in report.only_in_file] == ["OR-5"]


def test_trades_before_the_brokers_first_day_are_not_judged() -> None:
    file = [ours("old", "2025-03-01"), ours("OR-1", "2026-11-02")]
    report = trades_report([theirs("OR-1", "2026-11-02")], file)
    assert report.only_in_file == ()
    since = trades_report([theirs("OR-1", "2026-11-02")], file, since=date(2025, 1, 1))
    assert [entry.id for entry in since.only_in_file] == ["old"]
    assert trades_report([], file).only_in_file == ()  # no records, no first day
    assert len(trades_report([], file, since=date(2026, 1, 1)).only_in_file) == 1


def test_a_trade_in_another_currency_than_the_listing_is_set_aside() -> None:
    gbx = theirs("OR-1", "2026-11-02", ccy="GBX")
    stranger = theirs("OR-2", "2026-11-02", instrument=Instrument(ticker="ZZZ"))
    report = trades_report([gbx, stranger], [])
    (other,) = report.other_currency
    assert (other.trade.id, other.slug, other.listing_ccy) == ("OR-1", "acme", "USD")
    (unknown,) = report.unknown
    assert (unknown.trade.id, unknown.reason) == ("OR-2", "no company with ticker ZZZ")
    assert report.missing == ()


# ---------------------------------------------------------------- holdings and the list
def test_holdings_are_compared_with_what_the_trades_add_up_to() -> None:
    file = [ours("OR-1", "2026-11-02", shares=10), ours("OR-2", "2026-11-03", "sell", shares=4)]
    missing = [ours("OR-3", "2026-11-04", shares=1)]
    holdings = [
        BrokerHolding(instrument=ACME, shares=7.0000001),
        BrokerHolding(instrument=Instrument(ticker="EURO-CO"), shares=3),
        BrokerHolding(instrument=Instrument(ticker="ZZZ"), shares=1),
    ]
    report = compare_holdings(holdings, file, missing, COMPANIES)
    assert [(g.slug, g.broker, g.ours, g.with_missing) for g in report.differs] == [
        ("euro-co", 3.0, 0.0, 0.0)
    ]
    assert [u.reason for u in report.unknown] == ["no company with ticker ZZZ"]
    sold_elsewhere = compare_holdings([], file, [], COMPANIES)
    assert [(g.slug, g.broker, g.ours) for g in sold_elsewhere.differs] == [("acme", 0.0, 6.0)]


def test_the_watchlist_is_compared_both_ways() -> None:
    report = compare_watchlist([ACME, Instrument(ticker="ZZZ", name="Zed")], COMPANIES)
    assert [(u.instrument.name, u.reason) for u in report.not_on_watchlist] == [
        ("Zed", "no company with ticker ZZZ")
    ]
    assert [(c.slug, c.ticker, c.mic) for c in report.not_in_list] == [
        ("euro-co", "EURO-CO", "XAMS"),
        ("twin", "TWIN", "XNAS"),
    ]


def test_only_the_records_given_are_compared() -> None:
    result = compare(WATCHLIST, [], BrokerRecords(watchlist=[ACME]))
    assert (result.trades, result.holdings) == (None, None)
    assert result.watchlist is not None
    records = BrokerRecords(trades=[theirs("OR-1", "2026-11-02")], holdings=[])
    both = compare(WATCHLIST, [], records)
    assert both.holdings is not None
    assert [(g.slug, g.with_missing) for g in both.holdings.differs] == [("acme", 2.0)]


# ---------------------------------------------------------------- the tool
def call(settings: Settings, arguments: dict[str, object]) -> CallToolResult:
    async def run() -> CallToolResult:
        async with Client(build_server(settings)) as client:
            return await client.call_tool("reconcile", arguments)

    return anyio.run(run)


def test_reconcile_changes_no_file(served: Settings, tmp_path: Path) -> None:
    rendered = ("".join(watchlist_file.render(c)) for c in COMPANIES)
    served.watchlist_path.write_text("companies:\n" + "\n".join(rendered))
    settings = served.model_copy(update={"trades_path": tmp_path / "trades.yaml"})
    settings.trades_path.write_text(
        "trades:\n  - id: OR-1\n    slug: acme\n    date: 2026-11-02\n    side: buy\n"
        "    shares: 2\n    price: 40\n"
    )
    before = (settings.watchlist_path.read_text(), settings.trades_path.read_text())
    broker = [theirs(f"OR-{n}", f"2026-11-0{n + 1}").model_dump(mode="json") for n in (1, 2)]
    result = call(settings, {"trades": broker, "watchlist": [{"ticker": "ACME"}]})
    content = result.structured_content
    assert content is not None
    trades = cast("dict[str, object]", content["trades"])
    assert trades["matched"] == 1
    assert [
        cast("dict[str, object]", e)["id"] for e in cast("list[object]", trades["missing"])
    ] == ["OR-2"]
    assert "holdings" not in content
    assert (settings.watchlist_path.read_text(), settings.trades_path.read_text()) == before
    settings.trades_path.write_text("trades: [")
    assert call(settings, {}).is_error
    settings.watchlist_path.unlink()
    assert "not found" in str(call(settings, {}).content)
