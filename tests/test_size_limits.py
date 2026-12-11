from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import pytest

from wl.models import Capital, Ledger
from wl.sources.trades import TradeEntry, to_trades

from .conftest import acme_facts, growing_years

if TYPE_CHECKING:
    from wl.config import Watchlist
    from wl.models import Fact
    from wl.store import Row, Store

PRE_REVENUE = growing_years(revenue=(1e7, 2e7))  # a small bet
ESTABLISHED = acme_facts()  # a position


def bought(store: Store, watchlist: Watchlist, *, shares: float, capital: float | None) -> None:
    """Hold ACME bought on 27 Oct 2026 at 44 USD a share, 40 EUR at that day's 1.1."""
    trade = TradeEntry(
        id="t1", slug="acme", date=date(2026, 10, 27), side="buy", shares=shares, price=44.0
    )
    stated = None if capital is None else Capital(capital_eur=capital)
    store.replace_ledger(Ledger(trades=to_trades([trade], watchlist), capital=stated))


def size_signals(store: Store) -> dict[str, object]:
    rows = store.query("SELECT kind, title FROM signals WHERE kind LIKE 'small_bet%'")
    return {str(row["kind"]): row["title"] for row in rows}


def size_limits(store: Store) -> Row:
    (row,) = store.query("SELECT * FROM size_limits")
    return row


def test_a_position_states_its_bet_and_its_share_of_the_capital(
    loaded: Store, watchlist: Watchlist
) -> None:
    loaded.replace_facts("acme", PRE_REVENUE)
    bought(loaded, watchlist, shares=10, capital=10_000)
    (held,) = loaded.query("SELECT bet, capital_pct FROM positions")
    assert (held["bet"], held["capital_pct"]) == ("small bet", pytest.approx(4.0))  # 400 EUR


def test_the_size_limits_say_where_the_small_bets_stand(
    loaded: Store, watchlist: Watchlist
) -> None:
    loaded.replace_facts("acme", PRE_REVENUE)
    bought(loaded, watchlist, shares=10, capital=10_000)
    row = size_limits(loaded)
    assert (row["capital_eur"], row["small_bet_limit_pct"], row["small_bets_limit_pct"]) == (
        10_000, 2.0, 20.0,
    )  # fmt: skip
    assert (row["small_bets"], row["small_bets_cost_eur"], row["small_bets_pct"]) == (
        1, pytest.approx(400.0), pytest.approx(4.0),
    )  # fmt: skip


@pytest.mark.parametrize(
    ("facts", "capital", "titles"),
    [
        (PRE_REVENUE, 10_000, {
            "small_bet_over_limit":
                "A small bet costing 4.0% of the capital, above the 2% limit for one",
        }),
        (PRE_REVENUE, 20_000, {}),  # 2.0%: at the limit, not over it
        (ESTABLISHED, 10_000, {}),  # a position has no size limit
        (PRE_REVENUE, None, {}),  # no capital stated: nothing to check against
        (PRE_REVENUE, 1_500, {
            "small_bet_over_limit":
                "A small bet costing 26.7% of the capital, above the 2% limit for one",
            "small_bets_over_cap": (
                "Small bets together costing 26.7% of the capital (1 of them), above the 20% cap"
            ),
        }),
    ],
)  # fmt: skip
def test_a_small_bet_bought_past_its_limits_is_a_signal(
    loaded: Store,
    watchlist: Watchlist,
    facts: list[Fact],
    capital: float | None,
    titles: dict[str, str],
) -> None:
    loaded.replace_facts("acme", facts)
    bought(loaded, watchlist, shares=10, capital=capital)  # 400 EUR
    assert size_signals(loaded) == titles


def test_without_capital_or_small_bets_the_limits_still_stand(loaded: Store) -> None:
    row = size_limits(loaded)
    assert (row["capital_eur"], row["small_bets"], row["small_bets_pct"]) == (None, 0, None)
