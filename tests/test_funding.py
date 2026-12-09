from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import pytest

from .conftest import H1_2025, acme_facts, burning_year, first_halves, quarterly_fact

if TYPE_CHECKING:
    from wl.store import Row, Store

FY_2024 = date(2024, 12, 31)
OPERATING = "OperatingIncomeLoss"
CASH_FLOW = "NetCashProvidedByUsedInOperatingActivities"
CAPEX = "PaymentsToAcquirePropertyPlantAndEquipment"
NET_INCOME = "NetIncomeLoss"
# ACME's first halves of 2025 and 2024: the loss and the cash going out both grow
HALVES = {
    OPERATING: (-1.2e8, -1e8),
    CASH_FLOW: (-1e8, -7e7),
    CAPEX: (3e7, 2e7),
    NET_INCOME: (-1.2e8, -1e8),
}


def funding(store: Store) -> Row:
    (row,) = store.query("SELECT * FROM funding WHERE slug = 'acme'")
    return row


def with_half_year(store: Store, *flows: str) -> None:
    """ACME's loss-making fiscal 2024, then a 10-Q with these flows and 600m of cash."""
    filed = [fact for tag in flows for fact in first_halves(tag, *HALVES[tag])]
    cash = quarterly_fact("CashAndCashEquivalentsAtCarryingValue", 6e8, start=None, end=H1_2025[1])
    store.replace_facts("acme", [*burning_year(), *filed, cash])


# ---------------------------------------------------------------- who burns cash
def test_an_operating_loss_with_cash_going_out_burns_cash(listed: Store) -> None:
    listed.replace_facts("acme", burning_year())  # a 200m loss, 150m out, 50m of capex

    row = funding(listed)

    assert (row["burns_cash"], row["basis"], row["period_end"], row["cash_burn"]) == (
        True, "annual", FY_2024, 2e8,
    )  # fmt: skip
    assert row["runway_years"] == pytest.approx(2.0)  # 400m of cash


def test_a_profitable_company_does_not_burn_cash(listed: Store) -> None:
    listed.replace_facts("acme", acme_facts())

    row = funding(listed)

    assert (row["burns_cash"], row["cash_burn"], row["runway_years"]) == (False, None, None)


def test_a_loss_its_customers_pay_for_in_advance_does_not_burn_cash(listed: Store) -> None:
    listed.replace_facts("acme", burning_year(cfo=2e7))  # cash comes in despite the loss

    assert funding(listed)["burns_cash"] is False


# ---------------------------------------------------------------- how long the cash lasts
def test_the_runway_is_cash_and_short_term_investments_over_a_years_burn(listed: Store) -> None:
    listed.replace_facts("acme", burning_year(cash=3e8, investments=2e8))

    assert funding(listed)["runway_years"] == pytest.approx(2.5)  # 500m over 200m


def test_capex_never_tagged_counts_as_zero(listed: Store) -> None:
    listed.replace_facts("acme", burning_year(capex=None))

    row = funding(listed)

    assert (row["capex"], row["cash_burn"]) == (None, 1.5e8)
    assert row["runway_years"] == pytest.approx(4e8 / 1.5e8)


def test_the_runway_uses_the_cash_of_the_newest_balance_sheet(listed: Store) -> None:
    with_half_year(listed)  # the 10-Q gives the balance sheet only

    row = funding(listed)

    assert (row["basis"], row["balance_sheet_end"], row["cash"]) == ("annual", H1_2025[1], 6e8)
    assert row["runway_years"] == pytest.approx(3.0)  # 600m over the fiscal year's 200m


# ---------------------------------------------------------------- one period for every flow
def test_filed_interim_figures_give_the_trailing_burn(listed: Store) -> None:
    with_half_year(listed, OPERATING, CASH_FLOW, CAPEX, NET_INCOME)

    row = funding(listed)

    # each flow is the fiscal year plus this half less last year's: a 220m loss, 180m out of
    # operations and 60m of capex
    assert (row["basis"], row["period_end"], row["op_income"], row["cfo"], row["capex"]) == (
        "ttm", H1_2025[1], -2.2e8, -1.8e8, 6e7,
    )  # fmt: skip
    assert row["runway_years"] == pytest.approx(2.5)  # 600m over 240m


def test_a_trailing_cash_flow_never_meets_the_fiscal_years_operating_loss(
    listed: Store,
) -> None:
    with_half_year(listed, CASH_FLOW, CAPEX, NET_INCOME)  # no operating income in the 10-Q

    row = funding(listed)

    assert (row["basis"], row["op_income"], row["cfo"], row["cash_burn"]) == (
        "annual", -2e8, -1.5e8, 2e8,
    )  # fmt: skip


def test_capex_tagged_only_for_the_fiscal_year_keeps_the_burn_on_the_fiscal_year(
    listed: Store,
) -> None:
    with_half_year(listed, OPERATING, CASH_FLOW, NET_INCOME)

    row = funding(listed)

    assert (row["basis"], row["cfo"], row["capex"]) == ("annual", -1.5e8, 5e7)
