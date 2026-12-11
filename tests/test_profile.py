from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import pytest

from .conftest import LATEST_YEAR, burning_year, make_company, per_year

if TYPE_CHECKING:
    from wl.models import Fact
    from wl.store import Row, Store

LOSS, PROFIT = -1e8, 1e8
CASH_OUT, CASH_IN = -5e7, 5e7


def profile(store: Store, slug: str = "acme") -> Row:
    (row,) = store.query("SELECT * FROM profile WHERE slug = ?", [slug])
    return row


def years(*profits: float, revenue: float = 2e9, line: str = "OperatingIncomeLoss") -> list[Fact]:
    """ACME's revenue each year, and each year's profit on `line`."""
    return [*per_year("Revenues", [revenue] * len(profits)), *per_year(line, list(profits))]


def cash_flows(*flows: float) -> list[Fact]:
    """ACME's operating cash flow each year, with nil capex."""
    return [
        *per_year("NetCashProvidedByUsedInOperatingActivities", list(flows)),
        *per_year("PaymentsToAcquirePropertyPlantAndEquipment", [0.0] * len(flows)),
    ]


@pytest.mark.parametrize(
    ("profits", "screen"),
    [
        ((PROFIT, LOSS, PROFIT), "established"),
        ((PROFIT,), "established"),
        ((LOSS, LOSS, PROFIT), "emerging"),
        ((PROFIT, LOSS), "emerging"),
        ((PROFIT, PROFIT, LOSS, LOSS), "emerging"),
    ],
    ids=[
        "two of three years", "its only year, as a spin-off's", "a single good year of three",
        "half of two years", "a profit four years ago no longer counts",
    ],
)  # fmt: skip
def test_a_profit_in_most_of_the_last_three_years_makes_it_established(
    loaded: Store, profits: tuple[float, ...], screen: str
) -> None:
    loaded.replace_facts("acme", years(*profits))
    assert profile(loaded)["screen"] == screen


def test_a_profit_in_each_of_the_last_three_years_makes_it_settled(listed: Store) -> None:
    listed.replace_facts("acme", years(PROFIT, PROFIT, PROFIT))
    assert profile(listed)["settled"] is True


@pytest.mark.parametrize(
    "profits", [(LOSS, PROFIT, PROFIT), (PROFIT, PROFIT)], ids=["a loss in one", "two years"]
)
def test_a_loss_or_a_record_shorter_than_three_years_is_not_settled(
    listed: Store, profits: tuple[float, ...]
) -> None:
    listed.replace_facts("acme", years(*profits))
    assert profile(listed)["settled"] is False


@pytest.mark.parametrize(
    ("flows", "screen"),
    [((CASH_IN, CASH_OUT, CASH_IN), "established"), ((CASH_OUT, CASH_OUT, CASH_IN), "emerging")],
    ids=["funds itself in two of three years", "in only one of three"],
)
def test_a_loss_maker_that_funds_itself_is_established(
    loaded: Store, flows: tuple[float, ...], screen: str
) -> None:
    # losses from paying in shares, while operations bring in more cash than capex takes
    loaded.replace_facts("acme", [*years(LOSS, LOSS, LOSS), *cash_flows(*flows)])
    assert profile(loaded)["screen"] == screen


def test_a_filer_without_an_operating_profit_line_is_screened_on_net_income(
    loaded: Store,
) -> None:
    loaded.replace_facts("acme", years(PROFIT, PROFIT, line="NetIncomeLoss"))  # as a bank files
    assert profile(loaded)["screen"] == "established"


@pytest.mark.parametrize(
    ("revenue", "screen"),
    [(56e6, "emerging"), (54e6, "pre_revenue")],
    ids=["USD 56m is EUR 51m", "USD 54m is EUR 49m"],
)
def test_without_profits_revenue_of_eur_50m_makes_it_emerging(
    loaded: Store, revenue: float, screen: str
) -> None:
    loaded.replace_facts("acme", years(LOSS, LOSS, LOSS, revenue=revenue))
    assert profile(loaded)["screen"] == screen


def test_a_company_living_on_its_cash_is_pre_revenue_and_burns_cash(loaded: Store) -> None:
    loaded.replace_facts("acme", burning_year())  # no revenue, a loss, cash going out
    row = profile(loaded)
    assert (row["screen"], row["revenue"], row["burns_cash"]) == ("pre_revenue", None, True)


def test_the_profile_gives_the_figures_behind_the_screen(loaded: Store) -> None:
    loaded.replace_facts("acme", years(LOSS, PROFIT, revenue=2.2e9))
    row = profile(loaded)
    assert (row["years"], row["profitable_years"], row["positive_fcf_years"]) == (2, 1, 0)
    assert row["fiscal_year_end"] == date(LATEST_YEAR, 12, 31)
    assert (row["ccy"], row["revenue"], row["revenue_eur"]) == ("USD", 2.2e9, pytest.approx(2e9))


def test_the_watchlists_strategy_overrides_the_screen(loaded: Store) -> None:
    turnaround = make_company().model_copy(update={"strategy": "established"})
    loaded.sync_companies([turnaround])
    loaded.replace_facts("acme", years(LOSS, LOSS, PROFIT))
    row = profile(loaded)
    assert (row["strategy"], row["screen"], row["set_in_watchlist"]) == (
        "established", "emerging", True,
    )  # fmt: skip


def test_without_an_override_the_strategy_is_the_screen(loaded: Store) -> None:
    loaded.replace_facts("acme", years(PROFIT, PROFIT))
    row = profile(loaded)
    assert (row["strategy"], row["set_in_watchlist"]) == ("established", False)


def test_a_company_without_a_fiscal_year_has_no_screen(loaded: Store) -> None:
    row = profile(loaded, "euro-co")
    assert (row["strategy"], row["screen"], row["years"]) == (None, None, None)
