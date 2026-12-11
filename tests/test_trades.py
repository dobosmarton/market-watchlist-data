from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, cast

import anyio
import pytest
import yaml
from mcp import Client

from wl import live, pipeline, trades_file, watchlist_file
from wl.mcp_server import (
    SignalFilter,
    build_server,
    positions_of,
    signals_of,
    thesis_of,
    trades_of,
)
from wl.models import CalendarEvent, Capital, FxRate, Ledger
from wl.pipeline import TradesJob
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.research import parse_note
from wl.sources.trades import NewTrade, TradeEntry, load_ledger, parse_entries, to_trades
from wl.store import Store

if TYPE_CHECKING:
    from mcp.types import CallToolResult

    from wl.config import Watchlist
    from wl.settings import Settings
    from wl.store import Row

ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / "trades.example.yaml"
TODAY = date(2026, 11, 18)


type Fields = dict[str, object]


def entry(
    trade_id: str, day: str, side: str, shares: float, price: float, **more: object
) -> Fields:
    """Build a file entry for an ACME trade."""
    trade = {"id": trade_id, "slug": "acme", "date": day, "side": side, "shares": shares}
    return {**trade, "price": price, **more}


def entries(*trades: dict[str, object]) -> list[TradeEntry]:
    return [TradeEntry.model_validate(trade) for trade in trades]


def hold(store: Store, watchlist: Watchlist, *trades: dict[str, object]) -> None:
    store.replace_ledger(Ledger(trades=to_trades(entries(*trades), watchlist)))


def load_example(store: Store, watchlist: Watchlist) -> None:
    """Load the example file: buy 10 at 45, sell 4 at 50, a fee of 1 each; capital 20,000."""
    store.replace_ledger(load_ledger(EXAMPLE, watchlist))


def write_trades(path: Path, *trades: dict[str, object]) -> Path:
    path.write_text(yaml.safe_dump({"trades": list(trades)}), encoding="utf-8")
    return path


def ledger(store: Store) -> list[tuple[object, ...]]:
    rows = store.query(
        "SELECT holding, shares_after, round(cost_basis, 6), round(realised, 6) FROM trades "
        "ORDER BY seq"
    )
    return [tuple(row.values()) for row in rows]


def position(store: Store) -> Row:
    (row,) = store.query("SELECT * FROM positions WHERE slug = 'acme'")
    return row


def position_kinds(store: Store) -> list[tuple[object, ...]]:
    rows = store.query(
        "SELECT kind, date, standing FROM signals WHERE category = 'position' ORDER BY date, kind"
    )
    return [tuple(row.values()) for row in rows]


def rows(value: object) -> list[Row]:
    assert isinstance(value, list)
    return cast("list[Row]", value)


# ---------------------------------------------------------------- the file
def test_the_example_file_loads(watchlist: Watchlist) -> None:
    example = load_ledger(EXAMPLE, watchlist)
    assert example.capital == Capital(capital_eur=20_000)
    buy, sell = example.trades
    assert (buy.id, buy.seq, buy.side, buy.shares, buy.price, buy.fee) == (
        "OR-EXAMPLE1", 0, "buy", 10, 45.0, 1.0,
    )  # fmt: skip
    assert (buy.ccy, buy.eur_rate, buy.note) == ("USD", None, "First position after the Q3 review")
    assert (sell.seq, sell.side, sell.shares, sell.date) == (1, "sell", 4, date(2026, 10, 27))


@pytest.mark.parametrize(
    ("trades", "error"),
    [
        ([entry("a", "2026-10-26", "buy", 1, 10), entry("a", "2026-10-27", "buy", 1, 10)],
         "duplicate trade ids: a"),
        ([entry("a", "2026-10-27", "buy", 1, 10), entry("b", "2026-10-26", "buy", 1, 10)],
         "oldest first"),
        ([entry("a", "2026-10-26", "hold", 1, 10)], "side"),
        ([entry("a", "2026-10-26", "buy", 0, 10)], "greater than 0"),
        ([entry("a", "2026-10-26", "buy", 1, 10, fee=-1)], "greater than or equal to 0"),
        ([entry("a", "2026-10-26", "buy", 1, 10, ccy="USD")], "Extra inputs"),
        ([entry("a", "2026-10-26", "buy", 1, 10, slug="other-co")],
         "'other-co', which is not on the watchlist"),
        ([entry("a", "2026-10-26", "buy", 1, 10), entry("b", "2026-10-27", "sell", 2, 10)],
         "trade b sells 2 acme with 1 held"),
    ],
)  # fmt: skip
def test_a_bad_file_names_its_path_and_the_problem(
    tmp_path: Path, watchlist: Watchlist, trades: list[dict[str, object]], error: str
) -> None:
    path = write_trades(tmp_path / "trades.yaml", *trades)
    with pytest.raises(ProviderError, match=error) as raised:
        load_ledger(path, watchlist)
    assert str(path) in str(raised.value)


def test_a_capital_of_nothing_is_refused(tmp_path: Path, watchlist: Watchlist) -> None:
    path = tmp_path / "trades.yaml"
    path.write_text("capital_eur: 0\ntrades:\n")
    with pytest.raises(ProviderError, match="capital_eur\n  Input should be greater than 0"):
        load_ledger(path, watchlist)


def test_no_file_is_a_skip_that_names_the_example(tmp_path: Path, watchlist: Watchlist) -> None:
    with pytest.raises(MissingIdentifierError, match=r"trades\.example\.yaml"):
        load_ledger(tmp_path / "trades.yaml", watchlist)


def test_the_capital_is_stored_with_the_trades_and_goes_with_them(
    tmp_path: Path, watchlist: Watchlist, loaded: Store
) -> None:
    path = tmp_path / "trades.yaml"
    job = TradesJob(load=lambda listed: load_ledger(path, listed), write=loaded.replace_ledger)
    path.write_text("capital_eur: 15000\n")
    job.run(watchlist)
    assert loaded.query("SELECT capital_eur FROM main.raw_capital") == [{"capital_eur": 15_000}]
    path.write_text("trades:\n")
    job.run(watchlist)
    assert loaded.query("SELECT capital_eur FROM main.raw_capital") == []


def test_an_empty_file_has_no_trades(tmp_path: Path, watchlist: Watchlist) -> None:
    path = tmp_path / "trades.yaml"
    path.write_text("# nothing yet\ntrades:\n")
    assert load_ledger(path, watchlist) == Ledger(trades=())


def test_the_job_reports_ok_skipped_and_failed(
    tmp_path: Path, watchlist: Watchlist, loaded: Store
) -> None:
    path = tmp_path / "trades.yaml"
    job = TradesJob(load=lambda listed: load_ledger(path, listed), write=loaded.replace_ledger)
    assert job.run(watchlist).lines() == [
        "trades: 0 rows, 0 ok, 1 skipped",
        f"  skipped trades: no {path} (see trades.example.yaml)",
    ]
    write_trades(path, entry("a", "2026-10-26", "buy", 2, 45))
    assert job.run(watchlist).summary() == "trades: 1 rows, 1 ok"
    assert position(loaded)["shares"] == 2
    write_trades(path, entry("a", "2026-10-26", "sell", 2, 45))
    failed = job.run(watchlist)
    assert failed.summary() == "trades: 0 rows, 0 ok, 1 failed (trades)"
    assert position(loaded)["shares"] == 2  # a file that does not load leaves the rows alone


# ---------------------------------------------------------------- ledger and positions
def test_cost_is_average_cost_and_a_sell_realises_its_share(
    loaded: Store, watchlist: Watchlist
) -> None:
    hold(
        loaded, watchlist,
        entry("a", "2026-10-20", "buy", 10, 10),    # cost 100
        entry("b", "2026-10-21", "buy", 10, 20),    # cost 200, basis 300, average 15
        entry("c", "2026-10-22", "sell", 5, 30),    # takes a quarter of the basis out
        entry("d", "2026-10-23", "sell", 15, 30),   # sells out
        entry("e", "2026-10-24", "buy", 2, 40),     # a new holding, with its own cost
    )  # fmt: skip
    assert ledger(loaded) == [
        (1, 10.0, 100.0, None),
        (1, 20.0, 300.0, None),
        (1, 15.0, 225.0, 75.0),     # 150 for shares that cost 75
        (1, 0.0, 0.0, 225.0),       # 450 for shares that cost 225
        (2, 2.0, 80.0, None),
    ]  # fmt: skip
    held = position(loaded)
    assert (held["shares"], held["avg_cost"], held["cost"]) == (2.0, 40.0, 80.0)
    assert (held["opened"], held["realised"]) == (date(2026, 10, 24), 300.0)


def test_fees_are_part_of_the_cost_and_come_off_the_proceeds(
    loaded: Store, watchlist: Watchlist
) -> None:
    loaded.upsert_fx(
        [FxRate(date=date(2026, 10, 26), base="EUR", quote="USD", rate=1.25, source="t")]
    )
    load_example(loaded, watchlist)
    assert ledger(loaded) == [(1, 10.0, 451.0, None), (1, 6.0, 270.6, 18.6)]
    held = position(loaded)
    assert (held["shares"], held["ccy"], held["price"], held["price_date"]) == (
        6.0, "USD", 50.0, date(2026, 10, 27),
    )  # fmt: skip
    assert held["avg_cost"] == pytest.approx(45.1)
    assert (held["value"], held["gain"]) == (300.0, pytest.approx(29.4))
    assert held["gain_pct"] == pytest.approx(29.4 / 270.6 * 100)
    assert held["weight_pct"] == pytest.approx(100.0)


def test_eur_amounts_use_the_rate_of_each_trade_day(loaded: Store, watchlist: Watchlist) -> None:
    loaded.upsert_fx(
        [FxRate(date=date(2026, 10, 23), base="EUR", quote="USD", rate=1.25, source="t")]
    )
    # the buy is on a Monday: Friday's rate applies; the sell has its own day's rate (1.1)
    load_example(loaded, watchlist)
    buy, sell = loaded.query("SELECT * FROM trades ORDER BY seq")
    assert (buy["eur_rate"], sell["eur_rate"]) == (1.25, 1.1)
    assert buy["cost_basis_eur"] == pytest.approx(451 / 1.25)
    assert sell["cost_basis_eur"] == pytest.approx(451 / 1.25 * 0.6)
    assert sell["realised_eur"] == pytest.approx(199 / 1.1 - 451 / 1.25 * 0.4)
    held = position(loaded)
    assert held["value_eur"] == pytest.approx(300 / 1.1)  # at the latest rate
    assert held["gain_eur"] == pytest.approx(300 / 1.1 - 451 / 1.25 * 0.6)
    gains = cast("tuple[float, float]", (held["gain_eur_pct"], held["gain_pct"]))
    assert gains[0] > gains[1]  # the dollar gained against the euro


def test_a_typed_rate_wins_and_euro_trades_need_none(loaded: Store, watchlist: Watchlist) -> None:
    hold(
        loaded,
        watchlist,
        entry("a", "2026-10-27", "buy", 1, 44, eur_rate=1.2),
        entry("b", "2026-10-27", "buy", 1, 10, slug="euro-co"),
        entry("c", "2026-10-27", "buy", 1, 44),
    )
    typed, euro, ecb = loaded.query("SELECT eur_rate, cost_basis_eur FROM trades ORDER BY seq")
    assert (typed["eur_rate"], euro["eur_rate"], ecb["eur_rate"]) == (1.2, 1.0, 1.1)
    assert euro["cost_basis_eur"] == 10.0


def test_a_trade_before_the_stored_rates_has_no_eur_cost(
    loaded: Store, watchlist: Watchlist
) -> None:
    hold(loaded, watchlist, entry("a", "2026-10-20", "buy", 1, 44))
    held = position(loaded)
    assert (held["cost"], held["cost_eur"], held["gain_eur"]) == (44.0, None, None)


def test_removing_a_company_drops_its_trades(loaded: Store, watchlist: Watchlist) -> None:
    hold(loaded, watchlist, entry("a", "2026-10-26", "buy", 1, 44))
    loaded.delete_company("acme")
    assert loaded.query("SELECT * FROM raw_trades") == []


# ---------------------------------------------------------------- signals
def test_every_signal_of_a_holding_is_marked_held(loaded: Store, watchlist: Watchlist) -> None:
    event = CalendarEvent(
        slug="acme", source="yahoo", kind="results", date=date(2026, 11, 20), title="Results",
        confirmed=False, url=None,
    )  # fmt: skip
    loaded.replace_upcoming_calendar("acme", "yahoo", [event], TODAY)
    dates = SignalFilter(category="calendar")
    assert [row["held"] for row in signals_of(loaded, dates, TODAY)] == [False]
    hold(loaded, watchlist, entry("a", "2026-10-26", "buy", 2, 48))
    (row,) = signals_of(loaded, dates, TODAY)
    assert row["held"] is True
    assert signals_of(loaded, SignalFilter(category="calendar", held=False), TODAY) == []
    assert signals_of(loaded, SignalFilter(held=True), TODAY)[0]["slug"] == "acme"


def test_a_review_or_check_on_a_holding_is_a_position_signal(
    loaded: Store, watchlist: Watchlist
) -> None:
    # the example notes: first review 10 Oct, weakened 7 Nov, unchanged 17 Nov
    note = parse_note("acme", ROOT / "research.example" / "acme.yaml")
    failed = note.checks[0].model_copy(
        update={"status": "failed", "result": "Orders fell.", "judged": date(2026, 11, 7)}
    )
    loaded.replace_research("acme", [note.model_copy(update={"checks": (failed,)})])
    assert position_kinds(loaded) == []  # nothing held
    hold(loaded, watchlist, entry("a", "2026-10-26", "buy", 2, 48))
    assert position_kinds(loaded) == [
        ("holding_check_failed", date(2026, 11, 7), False),
        ("holding_weakened", date(2026, 11, 7), False),
    ]
    (check, review) = loaded.query(
        "SELECT title, value FROM signals WHERE category = 'position' ORDER BY kind"
    )
    assert str(check["title"]).startswith("Held while a check failed: ")
    assert str(check["title"]).endswith("Result: Orders fell.")
    assert (str(review["title"])[:32], review["value"]) == ("Held while the thesis weakened: ", 2.0)
    # bought after the review: it was not a holding when the thesis moved
    hold(loaded, watchlist, entry("a", "2026-11-09", "buy", 2, 48))
    assert position_kinds(loaded) == []


@pytest.mark.parametrize(
    ("paid", "kind", "title"),
    [
        (30.0, "holding_up", "Holding +66.7% against its cost of 30.00 USD a share (+"),
        (70.0, "holding_down", "Holding -28.6% against its cost of 70.00 USD a share (-"),
        (48.0, None, ""),
    ],
)
def test_a_holding_far_from_its_cost_is_a_standing_signal(
    loaded: Store, watchlist: Watchlist, paid: float, kind: str | None, title: str
) -> None:
    hold(loaded, watchlist, entry("a", "2026-10-27", "buy", 3, paid))
    found = loaded.query(
        "SELECT kind, title, date, standing FROM signals WHERE category = 'position'"
    )
    if kind is None:
        assert found == []
        return
    (row,) = found
    assert (row["kind"], row["date"], row["standing"]) == (kind, date(2026, 10, 27), True)
    assert str(row["title"]).startswith(title)


# ---------------------------------------------------------------- tools
def test_positions_tool_lists_holdings_with_our_view_and_a_total(
    loaded: Store, watchlist: Watchlist
) -> None:
    assert positions_of(loaded, TODAY)["positions"] == []
    loaded.replace_research("acme", [parse_note("acme", ROOT / "research.example" / "acme.yaml")])
    load_example(loaded, watchlist)
    result = positions_of(loaded, TODAY)
    (held,) = rows(result["positions"])
    assert (held["slug"], held["shares"], held["view"], held["open_checks"]) == (
        "acme", 6.0, "weakened", 2,
    )  # fmt: skip
    assert held["next_results"] == "2027-02-12"
    total = cast("Row", result["total_eur"])
    assert (total["positions"], total["value_eur"]) == (1, 272.73)
    assert total["realised_eur"] is None  # the buy predates the stored rates: no EUR cost
    assert cast("Row", thesis_of(loaded, "acme", TODAY)["position"])["shares"] == 6.0


def test_trades_tool_lists_the_ledger(loaded: Store, watchlist: Watchlist) -> None:
    load_example(loaded, watchlist)
    buy, sell = trades_of(loaded, "acme")
    assert (buy["id"], buy["shares_after"], buy["realised"]) == ("OR-EXAMPLE1", 10.0, None)
    assert (sell["id"], sell["shares_after"], sell["realised"]) == ("OR-EXAMPLE2", 6.0, 18.6)
    assert trades_of(loaded, "euro-co") == []
    assert len(trades_of(loaded, None)) == 2


# ---------------------------------------------------------------- editing the file
def test_add_creates_the_file_and_keeps_what_is_there(tmp_path: Path) -> None:
    path = tmp_path / "trades.yaml"
    (first, second) = entries(
        entry("OR-1", "2026-10-26", "buy", 2, 41.4, fee=0.1),
        entry("OR-2", "2026-10-27", "sell", 0.5, 50, note="Trimmed: a test"),
    )
    assert trades_file.add(path, [first]) is None
    assert path.read_text().endswith(
        "trades:\n  - id: OR-1\n    slug: acme\n    date: '2026-10-26'\n    side: buy\n"
        "    shares: 2.0\n    price: 41.4\n    fee: 0.1\n"
    )
    path.write_text(path.read_text() + "  # a comment of ours\n")
    before = trades_file.add(path, [second])
    assert before is not None
    assert "# a comment of ours" in path.read_text()
    assert trades_file.read(path) == (first, second)
    assert path.with_name("trades.yaml.bak").read_text() == before


def test_a_file_of_comments_only_gets_the_list_opened(tmp_path: Path) -> None:
    path = tmp_path / "trades.yaml"
    path.write_text("# our trades")
    (first,) = entries(entry("OR-1", "2026-10-26", "buy", 2, 41.4))
    trades_file.add(path, [first])
    assert path.read_text().startswith("# our trades\ntrades:\n  - id: OR-1\n")


def ids_in(path: Path) -> list[str]:
    return [trade.id for trade in trades_file.read(path)]


def test_a_backdated_trade_is_filed_at_its_place(tmp_path: Path) -> None:
    path = tmp_path / "trades.yaml"
    path.write_text(EXAMPLE.read_text())  # OR-EXAMPLE1 on 26 Oct, OR-EXAMPLE2 on 27 Oct
    (between,) = entries(entry("OR-3", "2026-10-26", "buy", 1, 44))
    trades_file.add(path, [between])
    assert ids_in(path) == ["OR-EXAMPLE1", "OR-3", "OR-EXAMPLE2"]
    text = path.read_text()
    # it goes after the trade before it, ahead of the blank line that leads to the next one
    assert "Q3 review   # optional\n  - id: OR-3\n" in text
    assert "    price: 44.0\n\n  - id: OR-EXAMPLE2" in text
    assert "# optional: the rate you actually got" in text


def test_trades_of_one_day_keep_the_order_given(tmp_path: Path) -> None:
    path = tmp_path / "trades.yaml"
    path.write_text(EXAMPLE.read_text())
    late, early, same_day, again = entries(
        entry("OR-4", "2026-10-28", "buy", 1, 50),
        entry("OR-5", "2026-10-26", "buy", 1, 44),
        entry("OR-6", "2026-10-27", "buy", 1, 49),
        entry("OR-7", "2026-10-26", "buy", 1, 45),
    )
    trades_file.add(path, [late, early, same_day, again])
    assert ids_in(path) == ["OR-EXAMPLE1", "OR-5", "OR-7", "OR-EXAMPLE2", "OR-6", "OR-4"]
    assert trades_file.merge(trades_file.read(EXAMPLE), [late, early, same_day, again]) == (
        trades_file.read(path)
    )


def test_a_trade_older_than_all_goes_first_and_keeps_the_files_comments(
    tmp_path: Path,
) -> None:
    path = tmp_path / "trades.yaml"
    path.write_text(EXAMPLE.read_text())
    (oldest,) = entries(entry("OR-0", "2026-10-01", "buy", 1, 40))
    trades_file.add(path, [oldest])
    assert ids_in(path) == ["OR-0", "OR-EXAMPLE1", "OR-EXAMPLE2"]
    text = path.read_text()
    assert text.startswith(EXAMPLE.read_text().split("trades:\n")[0] + "trades:\n  - id: OR-0\n")
    assert text.count("#") == EXAMPLE.read_text().count("#")


def test_a_file_with_only_the_capital_gets_its_trades_list_opened(
    tmp_path: Path, watchlist: Watchlist
) -> None:
    path = tmp_path / "trades.yaml"
    path.write_text("# ours\ncapital_eur: 15000\n")
    (first,) = entries(entry("OR-1", "2026-10-26", "buy", 1, 40))
    trades_file.add(path, [first])
    assert path.read_text().startswith("# ours\ncapital_eur: 15000\ntrades:\n  - id: OR-1\n")
    assert load_ledger(path, watchlist).capital == Capital(capital_eur=15_000)


def test_remove_takes_one_trade_out_and_restore_puts_it_back(tmp_path: Path) -> None:
    path = tmp_path / "trades.yaml"
    path.write_text(EXAMPLE.read_text())
    before = trades_file.remove(path, "OR-EXAMPLE1")
    assert [trade.id for trade in trades_file.read(path)] == ["OR-EXAMPLE2"]
    assert "# optional: the rate you actually got" in path.read_text()  # comments survive
    trades_file.restore(path, before)
    assert path.read_text() == EXAMPLE.read_text()
    trades_file.restore(path, None)
    assert not path.exists()


def test_edits_that_cannot_work_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "trades.yaml"
    with pytest.raises(trades_file.TradesEditError, match="not found"):
        trades_file.remove(path, "OR-1")
    path.write_text(EXAMPLE.read_text())
    with pytest.raises(trades_file.TradesEditError, match="known: OR-EXAMPLE1, OR-EXAMPLE2"):
        trades_file.remove(path, "OR-9")
    (again,) = entries(entry("OR-EXAMPLE1", "2026-10-28", "buy", 1, 1))
    with pytest.raises(trades_file.TradesEditError, match="duplicate trade ids"):
        trades_file.add(path, [again])
    path.write_text(
        "trades: [{id: a, slug: acme, date: 2026-10-26, side: buy, shares: 1, price: 1}]"
    )
    with pytest.raises(trades_file.TradesEditError, match="each trade must begin with"):
        trades_file.remove(path, "a")
    path.write_text("trades: [")
    with pytest.raises(trades_file.TradesEditError):
        trades_file.read(path)
    assert parse_entries("") == ()


# ---------------------------------------------------------------- live changes
def _no_rebuild(_settings: Settings) -> None:
    pass


@pytest.fixture
def listed(served: Settings, watchlist: Watchlist, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Write the test watchlist, set a trades path beside it and skip the marts rebuild."""
    rendered = ("".join(watchlist_file.render(c)) for c in watchlist.companies)
    served.watchlist_path.write_text("companies:\n" + "\n".join(rendered))
    monkeypatch.setattr(pipeline, "build_marts", _no_rebuild)  # the marts are views
    return served.model_copy(update={"trades_path": served.watchlist_path.with_name("trades.yaml")})


def held_shares(settings: Settings) -> list[tuple[object, ...]]:
    with Store.open(settings, read_only=True) as store:
        return [tuple(r.values()) for r in store.query("SELECT slug, shares FROM positions")]


def bought(**changes: object) -> NewTrade:
    trade = {"slug": "acme", "side": "buy", "shares": 2, "price": 41.4}
    return NewTrade.model_validate({**trade, **changes})


def test_add_trade_writes_the_file_and_shows_the_position(listed: Settings) -> None:
    filed = live.add_trade(listed, bought(id="OR-1", fee=0.1), TODAY)
    assert filed == live.TradesFiled(trade_ids=("OR-1",), report=["trades: 1 rows, 1 ok"])
    assert held_shares(listed) == [("acme", 2.0)]
    (trade,) = trades_file.read(listed.trades_path)
    assert (trade.date, trade.fee) == (TODAY, 0.1)
    assert live.add_trade(listed, bought(shares=1), TODAY).trade_ids == ("acme-20261118-1",)
    assert live.add_trade(listed, bought(shares=1), TODAY).trade_ids == ("acme-20261118-2",)
    assert held_shares(listed) == [("acme", 4.0)]


@pytest.mark.parametrize(
    ("trade", "error"),
    [
        ({"slug": "other-co"}, "not on the watchlist"),
        ({"side": "sell", "shares": 3}, "sells 3 acme with 2 held"),
        ({"side": "sell", "shares": 1, "date": "2026-11-01"}, "sells 1 acme with 0 held"),
        ({"id": "OR-1"}, "a trade with id 'OR-1' is already listed"),
    ],
)
def test_a_trade_that_does_not_fit_leaves_the_file_alone(
    listed: Settings, trade: dict[str, object], error: str
) -> None:
    live.add_trade(listed, bought(id="OR-1", date="2026-11-10"), TODAY)
    before = listed.trades_path.read_text()
    with pytest.raises(live.ChangeRefusedError, match=error):
        live.add_trade(listed, bought(**trade), TODAY)
    assert listed.trades_path.read_text() == before


def test_a_backdated_trade_is_filed_and_counted(listed: Settings) -> None:
    live.add_trade(listed, bought(id="OR-2", date="2026-11-10"), TODAY)
    live.add_trade(listed, bought(id="OR-1", date="2026-11-01", shares=1), TODAY)
    assert ids_in(listed.trades_path) == ["OR-1", "OR-2"]
    assert held_shares(listed) == [("acme", 3.0)]


def test_several_trades_are_filed_all_or_none(listed: Settings) -> None:
    live.add_trade(listed, bought(id="OR-1", date="2026-11-10"), TODAY)
    before = listed.trades_path.read_text()
    batch = [bought(id="OR-2", date="2026-11-12"), bought(id="OR-3", slug="other-co")]
    with pytest.raises(live.ChangeRefusedError, match="not on the watchlist"):
        live.add_trades(listed, batch, TODAY)
    assert listed.trades_path.read_text() == before
    twice = [bought(id="OR-2"), bought(id="OR-2", shares=1)]
    with pytest.raises(live.ChangeRefusedError, match="'OR-2' is already listed"):
        live.add_trades(listed, twice, TODAY)
    with pytest.raises(live.ChangeRefusedError, match="no trades given"):
        live.add_trades(listed, [], TODAY)
    assert listed.trades_path.read_text() == before


def test_several_trades_reload_the_file_once(
    listed: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    loads: list[Path] = []

    def counted(path: Path, watchlist: Watchlist) -> Ledger:
        loads.append(path)
        return load_ledger(path, watchlist)

    monkeypatch.setattr(pipeline.trades_source, "load_ledger", counted)
    batch = [bought(date="2026-11-02"), bought(date="2026-11-01", shares=1), bought(shares=3)]
    filed = live.add_trades(listed, batch, TODAY)
    assert filed.trade_ids == ("acme-20261102-1", "acme-20261101-1", "acme-20261118-1")
    assert filed.report == ["trades: 3 rows, 1 ok"]
    assert ids_in(listed.trades_path) == ["acme-20261101-1", "acme-20261102-1", "acme-20261118-1"]
    assert len(loads) == 1
    assert held_shares(listed) == [("acme", 6.0)]


def test_a_backdated_sell_that_oversells_later_is_refused(listed: Settings) -> None:
    live.add_trade(listed, bought(id="OR-1", date="2026-11-01"), TODAY)
    live.add_trade(listed, NewTrade(slug="acme", side="sell", shares=2, price=50, id="OR-2"), TODAY)
    before = listed.trades_path.read_text()
    early_sell = NewTrade(slug="acme", side="sell", shares=1, price=48, date=date(2026, 11, 5))
    with pytest.raises(live.ChangeRefusedError, match="trade OR-2 sells 2 acme with 1 held"):
        live.add_trade(listed, early_sell, TODAY)
    assert listed.trades_path.read_text() == before


def test_remove_trade_reloads_and_refuses_to_leave_an_oversell(listed: Settings) -> None:
    live.add_trade(listed, bought(id="OR-1"), TODAY)
    live.add_trade(listed, NewTrade(slug="acme", side="sell", shares=2, price=50, id="OR-2"), TODAY)
    assert held_shares(listed) == []
    with pytest.raises(live.ChangeRefusedError, match="removing OR-1 leaves the trades"):
        live.remove_trade(listed, "OR-1")
    assert live.remove_trade(listed, "OR-2") == ["trades: 1 rows, 1 ok"]
    assert held_shares(listed) == [("acme", 2.0)]
    with pytest.raises(trades_file.TradesEditError, match="no trade with id 'OR-9'"):
        live.remove_trade(listed, "OR-9")


def test_a_file_that_stops_loading_is_put_back(
    listed: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    live.add_trade(listed, bought(id="OR-1"), TODAY)
    before = listed.trades_path.read_text()

    def broken(path: Path, watchlist: Watchlist) -> Ledger:
        if "OR-2" in path.read_text():
            msg = "cannot read it"
            raise ProviderError(msg)
        return load_ledger(path, watchlist)

    monkeypatch.setattr(pipeline.trades_source, "load_ledger", broken)
    with pytest.raises(live.ChangeRefusedError, match="cannot read it"):
        live.add_trade(listed, bought(id="OR-2"), TODAY)
    assert listed.trades_path.read_text() == before
    assert held_shares(listed) == [("acme", 2.0)]


def call(settings: Settings, name: str, arguments: dict[str, object]) -> CallToolResult:
    async def run() -> CallToolResult:
        async with Client(build_server(settings)) as client:
            return await client.call_tool(name, arguments)

    return anyio.run(run)


def test_the_trade_tools_record_and_take_back_a_trade(listed: Settings) -> None:
    trade = {"slug": "acme", "side": "buy", "shares": 2, "price": 41.4, "fee": 0.1, "id": "OR-1",
             "date": "2026-10-27"}  # fmt: skip
    added = call(listed, "add_trade", {"trade": trade}).structured_content
    assert added is not None
    assert (added["trade"], added["report"]) == ("OR-1", ["trades: 1 rows, 1 ok"])
    held = cast("Row", added["position"])
    assert (held["shares"], held["cost"], held["value"]) == (2.0, 82.9, 100.0)
    listing = call(listed, "positions", {}).structured_content
    assert listing is not None
    assert [row["slug"] for row in rows(listing["positions"])] == ["acme"]
    assert cast("Row", listing["total_eur"])["realised_eur"] == 0.0  # nothing sold yet
    ledger_rows = call(listed, "trades", {"slug": "acme"}).structured_content
    assert ledger_rows is not None
    assert [row["id"] for row in rows(ledger_rows["result"])] == ["OR-1"]
    refused = call(
        listed, "add_trade", {"trade": {**trade, "id": "OR-2", "side": "sell", "shares": 5}}
    )
    assert refused.is_error
    assert "sells 5 acme with 2 held" in str(refused.content)
    removed = call(listed, "remove_trade", {"id": "OR-1"}).structured_content
    assert removed == {"removed": "OR-1", "report": ["trades: 0 rows, 0 ok"]}
    assert "no trade with id 'OR-1'" in str(call(listed, "remove_trade", {"id": "OR-1"}).content)


def test_the_add_trades_tool_returns_each_position(listed: Settings) -> None:
    trades = [
        {"slug": "acme", "side": "buy", "shares": 2, "price": 41.4, "id": "OR-1",
         "date": "2026-10-27"},
        {"slug": "euro-co", "side": "buy", "shares": 1, "price": 10, "id": "OR-2",
         "date": "2026-10-26"},
    ]  # fmt: skip
    added = call(listed, "add_trades", {"trades": trades}).structured_content
    assert added is not None
    assert (added["trades"], added["report"]) == (["OR-1", "OR-2"], ["trades: 2 rows, 2 ok"])
    positions = cast("dict[str, Row]", added["positions"])
    assert sorted(positions) == ["acme", "euro-co"]
    assert positions["acme"]["shares"] == 2.0
    assert ids_in(listed.trades_path) == ["OR-2", "OR-1"]
    refused = call(listed, "add_trades", {"trades": [{**trades[0], "id": "OR-3", "shares": -1}]})
    assert refused.is_error
