from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import pytest

from .conftest import acme_facts, growing_years, per_year, quarterly_fact, us_fact, year_ends

if TYPE_CHECKING:
    from collections.abc import Sequence

    from wl.models import Fact
    from wl.store import Row, Store

H1_END = date(2025, 6, 30)
REVENUE_HALVES = (1.3e9, 0.9e9, 0.7e9)  # 2.4bn over the twelve months to June, 1.8bn before


def fiscal_2023(*, op_income: float = 1.6e8, cfo: float = 4e8) -> list[Fact]:
    """ACME's fiscal 2023, the year before acme_facts()'s: revenue 1.6bn at a 10% margin."""
    start, end = date(2023, 1, 1), date(2023, 12, 31)
    return [
        us_fact("Revenues", 1.6e9, start=start, end=end),
        us_fact("OperatingIncomeLoss", op_income, start=start, end=end),
        us_fact("NetCashProvidedByUsedInOperatingActivities", cfo, start=start, end=end),
    ]


def halves_back_from_2025(tag: str, values: Sequence[float]) -> list[Fact]:
    """Build a flow's first half of 2025, then of each year before, as ACME's 10-Qs give them."""
    return [
        quarterly_fact(tag, value, start=date(2025 - back, 1, 1), end=date(2025 - back, 6, 30))
        for back, value in enumerate(values)
    ]


def second_quarters(tag: str, this_year: float, last_year: float) -> list[Fact]:
    """Build a flow's second quarters of 2025 and 2024, as ACME's half-year 10-Q gives them."""
    return [
        quarterly_fact(tag, this_year, start=date(2025, 4, 1), end=H1_END),
        quarterly_fact(tag, last_year, start=date(2024, 4, 1), end=date(2024, 6, 30)),
    ]


def with_years(store: Store, *facts: Fact) -> Store:
    """Load ACME's fiscal 2023 and 2024, and the interim facts given."""
    store.replace_facts("acme", [*acme_facts(), *fiscal_2023(), *facts])
    return store


def year_on_year(store: Store, concept: str) -> Row:
    (row,) = store.query(
        "SELECT * FROM year_on_year WHERE slug = 'acme' AND concept = ?", [concept]
    )
    return row


def fundamental(store: Store, day: date) -> list[tuple[object, ...]]:
    """ACME's fundamental signals dated `day`: kind and title."""
    rows = store.query(
        "SELECT kind, title FROM signals "
        "WHERE slug = 'acme' AND category = 'fundamental' AND date = ? ORDER BY kind",
        [day],
    )
    return [(row["kind"], row["title"]) for row in rows]


# ---------------------------------------------------------------- the mart
def test_the_twelve_months_are_compared_with_the_twelve_months_a_year_before(
    listed: Store,
) -> None:
    row = year_on_year(
        with_years(listed, *halves_back_from_2025("Revenues", REVENUE_HALVES)), "revenue"
    )
    # 2.0bn + 1.3bn - 0.9bn against 1.6bn + 0.9bn - 0.7bn
    compared = (row["period_end"], row["prior_end"], row["value"], row["prior_value"])
    assert (row["basis"], *compared) == ("ttm", H1_END, date(2024, 6, 30), 2.4e9, 1.8e9)


def test_without_the_half_two_years_before_the_fiscal_years_are_compared(listed: Store) -> None:
    row = year_on_year(
        with_years(listed, *halves_back_from_2025("Revenues", REVENUE_HALVES[:2])), "revenue"
    )
    assert (row["basis"], row["period_end"], row["value"], row["prior_value"]) == (
        "annual", date(2024, 12, 31), 2e9, 1.6e9,
    )  # fmt: skip


def test_the_latest_quarter_is_compared_with_the_same_quarter_a_year_before(
    listed: Store,
) -> None:
    store = with_years(listed, *second_quarters("Revenues", 8e8, 5e8))
    row = year_on_year(store, "revenue")
    assert (row["quarter_end"], row["quarter_value"], row["prior_quarter_value"]) == (
        H1_END, 8e8, 5e8,
    )  # fmt: skip


def test_one_fiscal_year_has_nothing_to_compare(listed: Store) -> None:
    listed.replace_facts("acme", acme_facts())
    assert listed.query("SELECT * FROM year_on_year") == []


# ---------------------------------------------------------------- signals
def test_trailing_revenue_is_compared_with_the_twelve_months_a_year_before(
    listed: Store,
) -> None:
    store = with_years(listed, *halves_back_from_2025("Revenues", REVENUE_HALVES))
    # not against fiscal 2024's 2.0bn (+20%): those twelve months overlap these
    assert fundamental(store, H1_END) == [(
        "revenue_growing",
        "Revenue over the twelve months to 30 Jun 2025 +33.3% on the twelve months before",
    )]  # fmt: skip


def test_the_trailing_margin_is_compared_with_the_twelve_months_a_year_before(
    listed: Store,
) -> None:
    store = with_years(
        listed,
        *halves_back_from_2025("Revenues", REVENUE_HALVES),
        # 370m on 2.4bn against 180m on 1.8bn
        *halves_back_from_2025("OperatingIncomeLoss", (2.6e8, 0.9e8, 0.7e8)),
    )
    assert ("margin_up", (
        "Operating margin over the twelve months to 30 Jun 2025 +5.4 points on the twelve months "
        "before, to 15.4%"
    )) in fundamental(store, H1_END)  # fmt: skip


@pytest.mark.parametrize(
    ("quarter", "expected"),
    [
        (8e8, [("revenue_accelerating", (
            "Revenue in the quarter to 30 Jun 2025 +60.0% on the same quarter a year before, "
            "against +33.3% over the twelve months"
        ))]),
        (4e8, [("revenue_slowing", (
            "Revenue in the quarter to 30 Jun 2025 -20.0% on the same quarter a year before, "
            "against +33.3% over the twelve months"
        ))]),
        (7e8, []),  # +40% is 5% faster than the twelve months' +33.3%: within the limit
    ],
)  # fmt: skip
def test_a_quarter_growing_well_apart_from_the_twelve_months_is_a_signal(
    listed: Store, quarter: float, expected: list[tuple[object, ...]]
) -> None:
    store = with_years(
        listed,
        *halves_back_from_2025("Revenues", REVENUE_HALVES),
        *second_quarters("Revenues", quarter, 5e8),
    )
    signals = fundamental(store, H1_END)
    assert [row for row in signals if row[0] != "revenue_growing"] == expected


@pytest.mark.parametrize(
    ("fiscal_2023_facts", "kind", "title"),
    [
        (fiscal_2023(op_income=-1e8), "turned_profitable", (
            "Operating profit of 200.0m USD over the twelve months to 31 Dec 2024, after a loss "
            "of 100.0m the twelve months before"
        )),
        (fiscal_2023(cfo=-5e7), "cash_flow_positive", (
            "Operating cash flow of 500.0m USD over the twelve months to 31 Dec 2024, after an "
            "outflow of 50.0m the twelve months before"
        )),
    ],
)  # fmt: skip
def test_a_year_in_profit_or_cash_after_one_without_is_a_breakout(
    listed: Store, fiscal_2023_facts: list[Fact], kind: str, title: str
) -> None:
    listed.replace_facts("acme", [*acme_facts(), *fiscal_2023_facts])
    assert (kind, title) in fundamental(listed, date(2024, 12, 31))


@pytest.mark.parametrize(
    ("cash_flow", "expected"),
    [
        ((-1e8, -5e7), [("burn_falling", (
            "Cash burn over the twelve months to 31 Dec 2024 -50% on the twelve months before, "
            "to 50.0m USD"
        ))]),
        ((-5e7, -1e8), [("burn_rising", (
            "Cash burn over the twelve months to 31 Dec 2024 +100% on the twelve months before, "
            "to 100.0m USD"
        ))]),
        ((-1e8, -9e7), []),  # down a tenth: within the limit
    ],
)  # fmt: skip
def test_a_burn_moving_a_quarter_or_more_on_the_year_before_is_a_signal(
    loaded: Store, cash_flow: tuple[float, float], expected: list[tuple[object, ...]]
) -> None:
    loaded.replace_facts("acme", [
        *growing_years(revenue=(1e8, 1.5e8), fcf=cash_flow),
        *year_ends("CashAndCashEquivalentsAtCarryingValue", [4e8]),
    ])  # fmt: skip
    signals = fundamental(loaded, date(2024, 12, 31))
    assert [row for row in signals if str(row[0]).startswith("burn_")] == expected


def test_a_burn_without_capex_filed_counts_none(listed: Store) -> None:
    cash_flow = "NetCashProvidedByUsedInOperatingActivities"
    listed.replace_facts("acme", [
        *per_year("Revenues", [1e8, 1.5e8]),
        *per_year("OperatingIncomeLoss", [-1e8, -8e7]),
        *per_year(cash_flow, [-1e8, -8e7]),
        # 80m + 20m - 40m against 100m + 40m - 50m
        *halves_back_from_2025(cash_flow, (-2e7, -4e7, -5e7)),
    ])  # fmt: skip
    assert ("burn_falling", (
        "Cash burn over the twelve months to 30 Jun 2025 -33% on the twelve months before, "
        "to 60.0m USD"
    )) in fundamental(listed, H1_END)  # fmt: skip


@pytest.mark.parametrize(
    ("facts", "kinds"),
    [
        (acme_facts() + fiscal_2023(), ["revenue_growing"]),  # established, +25%
        (growing_years(revenue=(1.6e9, 2e9)), []),  # emerging, +25%
        (growing_years(revenue=(1.25e9, 2e9)), ["revenue_growing"]),  # emerging, +60%
        (growing_years(revenue=(1e7, 2e7)), []),  # pre-revenue, +100%
    ],
)
def test_the_revenue_thresholds_follow_the_kind_of_company(
    loaded: Store, facts: list[Fact], kinds: list[str]
) -> None:
    loaded.replace_facts("acme", facts)
    signals = fundamental(loaded, date(2024, 12, 31))
    assert [kind for kind, _ in signals if str(kind).startswith("revenue_")] == kinds
