from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from .conftest import per_year, year_ends

if TYPE_CHECKING:
    from wl.models import Fact
    from wl.store import Row, Store


def quality(store: Store) -> Row:
    (row,) = store.query("SELECT * FROM quality WHERE slug = 'acme'")
    return row


def strength(store: Store) -> Row:
    (row,) = store.query("SELECT * FROM strength WHERE slug = 'acme'")
    return row


def returns(op_income: list[float], equity: list[float]) -> list[Fact]:
    """ACME's years, oldest first: revenue, operating profit and equity, no debt and no cash."""
    return [
        *per_year("Revenues", [1e9] * len(op_income)),
        *per_year("OperatingIncomeLoss", op_income),
        *year_ends("StockholdersEquity", equity),
        *year_ends("CashAndCashEquivalentsAtCarryingValue", [0.0] * len(equity)),
    ]


def profit_and_cash_flow(*, net_income: list[float], sbc: list[float]) -> list[Fact]:
    """ACME's years, oldest first: revenue 1bn, operating cash flow 150m, no capex."""
    count = len(net_income)
    return [
        *per_year("Revenues", [1e9] * count),
        *per_year("NetIncomeLoss", net_income),
        *per_year("NetCashProvidedByUsedInOperatingActivities", [1.5e8] * count),
        *per_year("PaymentsToAcquirePropertyPlantAndEquipment", [0.0] * count),
        *per_year("ShareBasedCompensation", sbc),
    ]


# ---------------------------------------------------------------- quality
def test_return_on_capital_is_the_median_of_the_last_five_years(listed: Store) -> None:
    # 90% six years ago, then 5, 10, 20, 30 and 40% on 1bn of capital
    listed.replace_facts("acme", returns([9e8, 5e7, 1e8, 2e8, 3e8, 4e8], [1e9] * 6))
    row = quality(listed)
    assert (row["roc_pct"], row["roc_years"]) == (pytest.approx(20.0), 5)


def test_each_earlier_year_is_measured_on_the_years_up_to_it(listed: Store) -> None:
    listed.replace_facts("acme", returns([9e8, 5e7, 1e8, 2e8, 3e8, 4e8], [1e9] * 6))
    rows = listed.query(
        "SELECT roc_pct, latest FROM quality_history WHERE slug = 'acme' ORDER BY period_end"
    )
    assert [(row["roc_pct"], row["latest"]) for row in rows] == [
        (90.0, False), (47.5, False), (10.0, False), (15.0, False), (20.0, False),
        (20.0, True),  # the one quality shows
    ]  # fmt: skip


def test_a_year_without_positive_capital_has_no_return_on_capital(listed: Store) -> None:
    listed.replace_facts("acme", returns([1e8, 1e8, 1e8], [1e9, -5e8, 1e9]))
    row = quality(listed)
    assert (row["roc_pct"], row["roc_years"]) == (pytest.approx(10.0), 2)


@pytest.mark.parametrize(
    ("net_income", "conversion"),
    [([1e8, 1e8, 1e8], pytest.approx(1.5)), ([1e8, -5e7, 1e8], None)],
    ids=["a profit each year", "a loss in one of them"],
)
def test_cash_conversion_needs_a_profit_in_each_of_the_three_years(
    listed: Store, net_income: list[float], conversion: object
) -> None:
    listed.replace_facts("acme", profit_and_cash_flow(net_income=net_income, sbc=[1e7] * 3))
    assert quality(listed)["cash_conversion"] == conversion


@pytest.mark.parametrize(
    ("sbc", "margin"),
    [([1e7, 1e7, 1e7], pytest.approx(14.0)), ([1e7, 1e7], None)],
    ids=["filed each year", "filed in two of three"],
)
def test_free_cash_flow_after_share_based_pay_needs_it_filed_each_year(
    listed: Store, sbc: list[float], margin: object
) -> None:
    listed.replace_facts("acme", profit_and_cash_flow(net_income=[1e8] * 3, sbc=sbc))
    assert quality(listed)["fcf_after_sbc_margin_pct"] == margin


# ---------------------------------------------------------------- strength
INTEREST = per_year("InterestExpense", [1e7, 2e7])  # fiscal 2023 and 2024


@pytest.mark.parametrize(
    ("interest", "cover"),
    [(INTEREST, pytest.approx(5.0)), (INTEREST[:1], None)],
    ids=["filed in the latest year", "filed only the year before"],
)
def test_interest_cover_is_the_latest_years_alone(
    listed: Store, interest: list[Fact], cover: object
) -> None:
    flows = [*per_year("Revenues", [1e9] * 2), *per_year("OperatingIncomeLoss", [1e8] * 2)]
    listed.replace_facts("acme", [*flows, *interest])
    assert strength(listed)["interest_cover"] == cover
