from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import pytest

from wl.models import MonthlyClose, PriceHistory, Split

from .conftest import us_fact

if TYPE_CHECKING:
    from wl.models import Fact
    from wl.store import Row, Store

LATEST_YEAR = 2024
BASIC = "WeightedAverageNumberOfSharesOutstandingBasic"
DILUTED = "WeightedAverageNumberOfDilutedSharesOutstanding"


def dilution(store: Store) -> Row:
    (row,) = store.query("SELECT * FROM dilution WHERE slug = 'acme'")
    return row


def counts(*shares: float) -> list[Fact]:
    """ACME's fiscal years to its latest, oldest first: revenue and the weighted share count."""
    first = LATEST_YEAR - len(shares) + 1
    return [
        us_fact(tag, value, start=date(year, 1, 1), end=date(year, 12, 31), unit=unit)
        for year, count in enumerate(shares, start=first)
        for tag, value, unit in (
            ("Revenues", 2e9, "USD"), (BASIC, count, "shares"), (DILUTED, count, "shares"),
        )
    ]  # fmt: skip


def listed_since(store: Store, day: date) -> None:
    """Give ACME a price history that starts on `day`, its first monthly close."""
    close = MonthlyClose(slug="acme", date=day, close=10.0, adj_close=10.0, ccy="USD", source="t")
    store.replace_price_history("acme", [PriceHistory(slug="acme", closes=(close,), splits=())])


def with_split(store: Store, day: date, ratio: float) -> None:
    """Give ACME a split on `day` (new shares per old share) and no closes."""
    split = Split(slug="acme", date=day, ratio=ratio, source="t")
    store.replace_price_history("acme", [PriceHistory(slug="acme", closes=(), splits=(split,))])


def test_the_share_count_grows_over_the_last_year_and_a_year_over_three(listed: Store) -> None:
    listed.replace_facts("acme", counts(100e6, 110e6, 121e6, 133.1e6))
    row = dilution(listed)
    assert row["growth_1y_pct"] == pytest.approx(10.0)
    assert row["growth_3y_pct"] == pytest.approx(10.0)


@pytest.mark.parametrize(
    ("shares", "growth"),
    [((100e6, 200e6, 200e6, 210e6), 28.06), ((100e6, 100e6, 100e6, 150e6), 50.0)],
    ids=["issued three years back", "issued last year"],
)
def test_the_faster_of_the_two_rates_is_the_one_that_counts(
    listed: Store, shares: tuple[float, ...], growth: float
) -> None:
    listed.replace_facts("acme", counts(*shares))
    assert dilution(listed)["growth_pct"] == pytest.approx(growth, abs=0.01)


def test_a_split_is_not_growth(listed: Store) -> None:
    # a 1-for-10 consolidation in 2023: the latest report restates 2023 and 2024, not before
    listed.replace_facts("acme", counts(1000e6, 1000e6, 100e6, 100e6))
    with_split(listed, date(2023, 6, 30), ratio=0.1)
    row = dilution(listed)
    assert row["growth_1y_pct"] == pytest.approx(0.0)
    assert row["growth_3y_pct"] == pytest.approx(0.0)


@pytest.mark.parametrize(
    ("first_close", "growth"),
    [(date(2023, 6, 30), None), (date(2020, 6, 30), pytest.approx(200.0))],
    ids=["listed in 2023", "listed for both years"],
)
def test_a_year_that_began_before_the_listing_is_no_base(
    listed: Store, first_close: date, growth: object
) -> None:
    # the listing year's average holds the pre-listing shares for only part of the year
    listed.replace_facts("acme", counts(30e6, 90e6))
    listed_since(listed, first_close)
    assert dilution(listed)["growth_1y_pct"] == growth


def test_one_year_has_no_growth(listed: Store) -> None:
    listed.replace_facts("acme", counts(100e6))
    row = dilution(listed)
    assert (row["shares"], row["growth_pct"]) == (100e6, None)
