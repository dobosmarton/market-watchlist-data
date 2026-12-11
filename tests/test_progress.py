from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from .conftest import growing_years, per_year

if TYPE_CHECKING:
    from wl.store import Row, Store


def progress(store: Store) -> Row:
    (row,) = store.query("SELECT * FROM progress WHERE slug = 'acme'")
    return row


def test_revenue_growth_is_the_latest_year_against_the_one_before(listed: Store) -> None:
    listed.replace_facts("acme", growing_years(revenue=[1e8, 1.5e8]))

    row = progress(listed)

    assert (row["fiscal_year"], row["prior_year"], row["revenue_growth_pct"]) == (
        2024, 2023, pytest.approx(50.0),
    )  # fmt: skip


def test_the_gross_margin_change_is_in_percentage_points(listed: Store) -> None:
    facts = [
        *per_year("Revenues", [1e8, 1e8]),
        *per_year("GrossProfit", [4e7, 5.5e7]),
        *per_year("OperatingIncomeLoss", [-1e8, -1e8]),
    ]
    listed.replace_facts("acme", facts)

    row = progress(listed)

    assert (row["gross_margin_pct"], row["gross_margin_change_pts"]) == (
        pytest.approx(55.0), pytest.approx(15.0),
    )  # fmt: skip


def test_the_incremental_margin_is_operating_profit_gained_per_unit_of_revenue_added(
    listed: Store,
) -> None:
    # revenue up 50m, the operating loss down 20m: 0.4 of each unit added reached profit
    listed.replace_facts("acme", growing_years(revenue=[1e8, 1.5e8], op_income=[-1e8, -8e7]))

    assert progress(listed)["incremental_margin"] == pytest.approx(0.4)


def test_falling_revenue_has_no_incremental_margin(listed: Store) -> None:
    listed.replace_facts("acme", growing_years(revenue=[1.5e8, 1e8], op_income=[-1e8, -8e7]))

    assert progress(listed)["incremental_margin"] is None


@pytest.mark.parametrize(
    ("fcf", "change"),
    [([-1e8, -5e7], -50.0), ([-1e8, -1.5e8], 50.0), ([-1e8, 2e7], -120.0)],
    ids=["halved", "half as much again", "turned positive"],
)
def test_the_burn_change_is_against_the_burn_a_year_before(
    listed: Store, fcf: list[float], change: float
) -> None:
    listed.replace_facts("acme", growing_years(revenue=[1e8, 1.5e8], fcf=fcf))

    assert progress(listed)["burn_change_pct"] == pytest.approx(change)


def test_without_a_burn_a_year_before_there_is_no_burn_change(listed: Store) -> None:
    listed.replace_facts("acme", growing_years(revenue=[1e8, 1.5e8], fcf=[1e7, -5e7]))

    assert progress(listed)["burn_change_pct"] is None


def test_a_single_fiscal_year_has_no_progress(loaded: Store) -> None:
    assert loaded.query("SELECT * FROM progress WHERE slug = 'acme'") == []


def test_fiscal_years_a_year_apart_have_no_progress(listed: Store) -> None:
    revenue = per_year("Revenues", [1e8, 1.2e8, 1.5e8])
    listed.replace_facts("acme", [revenue[0], revenue[2]])  # fiscal 2022 and 2024

    assert listed.query("SELECT * FROM progress WHERE slug = 'acme'") == []
