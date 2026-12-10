from __future__ import annotations

import json
import math
from datetime import date
from typing import TYPE_CHECKING

import httpx
import pytest

from wl import pipeline
from wl.config import Watchlist
from wl.export import write_exports
from wl.models import Fact, FxRate, ListingFigures, PriceBar
from wl.pipeline import CompanyJob, FxJob, Job, RunReport, build_jobs
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.store import Store

from .conftest import (
    H1_2025,
    acme_facts,
    acme_prior_year,
    first_halves,
    half_year,
    make_company,
    manual_fact,
    one,
    quarterly_fact,
    us_fact,
)

_IN_2025 = date(2025, 6, 1)  # the fixtures' FY2024 is the latest year a report is due for

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from wl.config import Company
    from wl.settings import Settings
    from wl.sources.base import Provider


def test_fin_annual(loaded: Store) -> None:
    row = one(
        loaded, "SELECT fiscal_year, revenue, op_margin_pct, fcf, ebitda, debt, ccy FROM fin_annual"
    )
    assert row == (2024, 2e9, 10.0, 4e8, 3e8, 1e9, "USD")


def test_valuation(loaded: Store) -> None:
    (mcap, mcap_eur, pe, ev_ebitda, fcf_yield, nd_ebitda, pos) = one(
        loaded,
        "SELECT market_cap, market_cap_eur, pe_ttm, ev_ebitda, fcf_yield_pct, net_debt_ebitda, "
        "wk52_pos FROM valuation WHERE slug = 'acme'",
    )
    assert mcap == pytest.approx(5e9)  # 50 USD x 100m shares
    assert mcap_eur == pytest.approx(5e9 / 1.1)  # at 1.1 USD per EUR
    assert pe == pytest.approx(50.0)
    assert ev_ebitda == pytest.approx((5e9 + 5e8) / 3e8)
    assert fcf_yield == pytest.approx(8.0)
    assert nd_ebitda == pytest.approx(5e8 / 3e8)
    assert pos == pytest.approx(50.0)  # 50 within 40..60


def test_untagged_debt_counts_as_zero_once_cash_is_reported(loaded: Store) -> None:
    loaded.replace_facts("acme", acme_facts(without="LongTermDebtNoncurrent"))
    net_debt, ev, reported = one(
        loaded,
        "SELECT net_debt, enterprise_value, debt_reported FROM valuation WHERE slug = 'acme'",
    )
    assert (net_debt, ev, reported) == (pytest.approx(-5e8), pytest.approx(4.5e9), False)


def test_no_enterprise_value_without_a_balance_sheet(loaded: Store) -> None:
    loaded.replace_facts("acme", acme_facts(without="CashAndCashEquivalentsAtCarryingValue"))
    assert one(loaded, "SELECT enterprise_value FROM valuation WHERE slug = 'acme'") == (None,)


def test_no_net_debt_to_ebitda_when_ebitda_is_negative(loaded: Store) -> None:
    loss = us_fact(
        "OperatingIncomeLoss", -300_000_000, start=date(2024, 1, 1), end=date(2024, 12, 31)
    )
    loaded.replace_facts("acme", [*acme_facts(without="OperatingIncomeLoss"), loss])
    ev_ebitda, nd_ebitda = one(
        loaded, "SELECT ev_ebitda, net_debt_ebitda FROM valuation WHERE slug = 'acme'"
    )
    assert ev_ebitda == pytest.approx((5e9 + 5e8) / -2e8)  # EBITDA -300m + 100m D&A
    assert nd_ebitda is None  # its sign would read as net cash


def test_gaps_list_missing_concepts_and_companies_without_financials(loaded: Store) -> None:
    loaded.replace_facts("acme", acme_facts(without="LongTermDebtNoncurrent"))
    gaps = {row["slug"]: (row["period_end"], row["missing"]) for row in loaded.gaps(_IN_2025)}
    assert gaps["acme"] == (date(2024, 12, 31), "debt")
    assert gaps["euro-co"][0] is None


def test_complete_companies_have_no_gaps(loaded: Store) -> None:
    assert "acme" not in {row["slug"] for row in loaded.gaps(_IN_2025)}


def test_gaps_flag_a_year_once_the_next_report_is_due(loaded: Store) -> None:
    def acme_gap(today: date) -> object:
        return {row["slug"]: row["missing"] for row in loaded.gaps(today)}.get("acme")

    assert acme_gap(date(2026, 4, 30)) is None  # the FY2025 report is due by the end of April
    assert acme_gap(date(2026, 5, 1)) == "out of date"
    loaded.replace_facts("acme", acme_facts(without="LongTermDebtNoncurrent"))
    assert acme_gap(date(2026, 5, 1)) == "debt, out of date"


def test_valuation_converts_quote_to_reporting_currency(store: Store) -> None:
    company = make_company("eu", ccy="NOK", reporting_ccy="USD")
    store.sync_companies([company])
    y0, y1 = date(2024, 1, 1), date(2024, 12, 31)
    store.replace_facts("eu", [
        f.model_copy(update={"slug": "eu"}) for f in (
            us_fact("Revenues", 1e9, start=y0, end=y1),
            us_fact("NetIncomeLoss", 1e8, start=y0, end=y1),
            us_fact("WeightedAverageNumberOfDilutedSharesOutstanding", 1e8, start=y0, end=y1,
                  unit="shares"),
        )
    ])  # fmt: skip
    store.upsert_prices([
        PriceBar(slug=company.slug, date=date(2026, 10, 27), open=None, high=None, low=None,
                 close=110.0, volume=None, ccy="NOK", source="yahoo")
    ])  # fmt: skip
    store.upsert_fx(
        [
            FxRate(date=date(2026, 10, 27), base="EUR", quote="NOK", rate=11.0, source="t"),
            FxRate(date=date(2026, 10, 27), base="EUR", quote="USD", rate=1.1, source="t"),
        ]
    )
    price_rep, pe = one(store, "SELECT price_rep, pe_ttm FROM valuation WHERE slug = 'eu'")
    assert price_rep == pytest.approx(11.0)  # 110 NOK = 10 EUR = 11 USD
    assert pe == pytest.approx(11.0)


def test_fin_annual_derives_esef_shares_and_dna_and_reads_extension_tags(store: Store) -> None:
    store.sync_companies([make_company("eu", reporting_ccy="EUR", financials="esef")])
    y0, y1 = date(2024, 1, 1), date(2024, 12, 31)
    capex = "PurchaseOfPropertyPlantAndEquipmentAndPurchaseOfIntangibleAssetsClassifiedAsInvestingActivities"  # noqa: E501

    def esef(tag: str, value: float, taxonomy: str = "ifrs-full", unit: str = "EUR") -> Fact:
        fact = us_fact(tag, value, start=y0, end=y1)
        return fact.model_copy(update={"slug": "eu", "taxonomy": taxonomy, "unit": unit})

    store.replace_facts("eu", [
        esef("Revenue", 1e9),
        esef("ProfitLossAttributableToOwnersOfParent", 1e8),
        esef("DilutedEarningsLossPerShare", 2.5, unit="EUR/shares"),
        esef(capex, 4e7, taxonomy="eu"),
        esef("DepreciationPropertyPlantAndEquipment", 3e7),
        esef("DepreciationRightofuseAssets", 1e7),
        esef("AmortisationExpense", 5e6),
    ])  # fmt: skip
    assert one(store, "SELECT capex, shares_diluted, dna FROM fin_annual") == (4e7, 4e7, 4.5e7)


def test_manual_figures_fill_gaps_but_never_override_xbrl(loaded: Store) -> None:
    loaded.replace_facts("acme", [
        *acme_facts(without="LongTermDebtNoncurrent"),
        manual_fact("revenue", 1.0),
        manual_fact("debt_total", 7e8, flow=False),
    ])  # fmt: skip
    assert one(loaded, "SELECT revenue, debt FROM fin_annual") == (2e9, 7e8)


# ---------------------------------------------------------------- trailing twelve months
def test_ttm_adds_this_year_to_date_and_drops_last_years(loaded: Store) -> None:
    loaded.replace_facts("acme", [*acme_facts(), *half_year()])
    row = one(
        loaded,
        "SELECT basis, period_end, revenue, net_income, op_income, cash, debt, shares_diluted "
        "FROM fin_ttm WHERE slug = 'acme'",
    )
    # revenue 2.0 + 1.2 - 0.9; op income has no quarterly figure and keeps the annual value
    assert row == ("ttm", H1_2025[1], 2.3e9, 1.4e8, 2e8, 6e8, 1e9, 1.1e8)


def test_ttm_of_a_spin_off_starts_from_its_typed_last_year(loaded: Store) -> None:
    # 10-Qs only (no 10-K yet), plus the year before the spin-off typed in from its Form 10
    typed = [
        manual_fact("revenue", 2e9),
        manual_fact("net_income", 1e8),
        manual_fact("cash", 5e8, flow=False),
    ]
    loaded.replace_facts("acme", [*typed, *half_year()])
    row = one(loaded, "SELECT basis, revenue, net_income, cash FROM fin_ttm WHERE slug = 'acme'")
    assert row == ("ttm", 2.3e9, 1.4e8, 6e8)
    assert one(loaded, "SELECT cash FROM fin_annual") == (5e8,)


def test_ttm_keeps_the_annual_value_without_last_years_comparative(loaded: Store) -> None:
    loaded.replace_facts("acme", [*acme_facts(), *half_year(without_prior="Revenues")])
    basis, period_end, revenue, net_income = one(
        loaded, "SELECT basis, period_end, revenue, net_income FROM fin_ttm WHERE slug = 'acme'"
    )
    assert (basis, period_end, revenue, net_income) == ("annual", date(2024, 12, 31), 2e9, 1.4e8)


# ---------------------------------------------------------------- the share count of a market cap
BASIC_SHARES = "WeightedAverageNumberOfSharesOutstandingBasic"
ACME_PRICE = 50.0  # the loaded fixture's latest close, in ACME's reporting currency


def cover_page(shares: float, *, on: date, form: str = "10-K") -> Fact:
    """Build the count of shares outstanding on the cover page of a filing ACME made ``on``."""
    fact = us_fact("EntityCommonStockSharesOutstanding", shares, start=None, end=on, unit="shares")
    return fact.model_copy(update={"taxonomy": "dei", "form": form, "filed": on})


def basic_shares_2024(shares: float) -> Fact:
    """Build ACME's weighted basic share count over its fiscal 2024."""
    return us_fact(BASIC_SHARES, shares, start=date(2024, 1, 1), end=date(2024, 12, 31),
                   unit="shares")  # fmt: skip


def market_cap_shares(store: Store) -> float:
    (shares,) = one(store, "SELECT market_cap_shares FROM fin_ttm WHERE slug = 'acme'")
    return shares


def test_a_market_cap_counts_the_basic_shares_not_the_diluted(loaded: Store) -> None:
    # the diluted 100m can hold a convertible note's shares, which EV already counts as debt
    loaded.replace_facts("acme", [*acme_facts(), basic_shares_2024(9e7)])
    market_cap = one(loaded, "SELECT market_cap FROM valuation WHERE slug = 'acme'")
    assert market_cap == (pytest.approx(9e7 * ACME_PRICE),)


def test_the_multiples_over_time_count_the_basic_shares_too(loaded: Store) -> None:
    loaded.replace_facts("acme", [*acme_facts(), basic_shares_2024(8e7)])
    today = one(loaded, "SELECT value FROM valuation_history WHERE latest AND metric = 'pe'")
    assert today == (pytest.approx(8e7 * ACME_PRICE / 1e8),)  # over net income of 100m


@pytest.mark.parametrize(
    ("cover", "shares"),
    [
        (cover_page(1.2e8, on=date(2025, 2, 15)), 1.2e8),
        (cover_page(8e7, on=date(2025, 2, 15)), 1e8),
        (cover_page(1.2e8, on=date(2024, 11, 5), form="10-Q"), 1e8),
    ],
    ids=[
        "shares issued since the year",
        "fewer than the average, which holds pre-funded warrants",
        "a cover page older than the year",
    ],
)
def test_a_cover_page_raises_the_count_only_when_newer_and_larger(
    loaded: Store, cover: Fact, shares: float
) -> None:
    loaded.replace_facts("acme", [*acme_facts(), cover])
    assert market_cap_shares(loaded) == shares


def test_a_quarters_basic_count_outranks_the_years(loaded: Store) -> None:
    basic = quarterly_fact(BASIC_SHARES, 1.05e8, start=date(2025, 4, 1), end=H1_2025[1],
                           unit="shares")  # fmt: skip
    loaded.replace_facts("acme", [*acme_facts(), *half_year(), basic])
    assert market_cap_shares(loaded) == 1.05e8


def test_a_10q_cover_page_is_no_interim_period(loaded: Store) -> None:
    # dated a month after the half year, the cover page must not pass for a newer quarter
    cover = cover_page(1.15e8, on=date(2025, 7, 31), form="10-Q")
    loaded.replace_facts("acme", [*acme_facts(), *half_year(), cover])
    row = one(
        loaded,
        "SELECT period_end, balance_sheet_end, cash, market_cap_shares FROM fin_ttm "
        "WHERE slug = 'acme'",
    )
    assert row == (H1_2025[1], H1_2025[1], 6e8, 1.15e8)


def acme_listing(market_cap: float) -> ListingFigures:
    return ListingFigures(
        symbol="ACME", slug="acme", name="Acme", as_of=date(2026, 10, 27), ccy="USD",
        fin_ccy="USD", market_cap=market_cap, ebitda=None, debt=None, cash=None,
        net_income=None, revenue=None, change_52w=None, source="yahoo",
    )  # fmt: skip


@pytest.mark.parametrize(
    ("listed_market_cap", "gap"),
    [(3.5e9, "market cap +43% against yahoo's: check the share count"), (4.5e9, None)],
    ids=["ours 43% above", "ours 11% above"],
)
def test_gaps_flag_a_market_cap_far_from_the_data_sources(
    loaded: Store, listed_market_cap: float, gap: str | None
) -> None:
    loaded.upsert_listing_figures([acme_listing(listed_market_cap)])  # ours: 100m shares at 50
    assert {row["slug"]: row["missing"] for row in loaded.gaps(_IN_2025)}.get("acme") == gap


def test_gaps_pass_over_a_market_cap_that_is_not_a_number(loaded: Store) -> None:
    loaded.upsert_prices([
        PriceBar(slug="acme", date=date(2026, 10, 28), open=None, high=None, low=None,
                 close=math.nan, volume=None, ccy="USD", source="yahoo")
    ])  # fmt: skip
    loaded.upsert_listing_figures([acme_listing(1e9)])
    assert "acme" not in {row["slug"] for row in loaded.gaps(_IN_2025)}


# ---------------------------------------------------------------- companies without revenue
FY_2024 = (date(2024, 1, 1), date(2024, 12, 31))
US, IFRS = "us-gaap", "ifrs-full"


def fiscal_2024(taxonomy: str, tag: str, value: float) -> Fact:
    """Build an ACME flow over fiscal 2024 under a US-GAAP or IFRS tag."""
    fact = us_fact(tag, value, start=FY_2024[0], end=FY_2024[1])
    return fact.model_copy(update={"taxonomy": taxonomy})


def year_end_2024(taxonomy: str, tag: str, value: float) -> Fact:
    """Build an ACME balance-sheet value at the end of fiscal 2024."""
    fact = us_fact(tag, value, start=None, end=FY_2024[1])
    return fact.model_copy(update={"taxonomy": taxonomy})


def test_a_company_without_revenue_still_has_its_fiscal_years(loaded: Store) -> None:
    loaded.replace_facts("acme", acme_facts(without="Revenues"))
    assert one(loaded, "SELECT period_end, revenue, net_income, op_margin_pct FROM fin_annual") == (
        FY_2024[1],
        None,
        1e8,
        None,
    )


def test_net_income_for_another_12_month_span_adds_no_second_year(loaded: Store) -> None:
    # as after a change of fiscal year end: twelve months to November beside the December year
    other_span = us_fact("NetIncomeLoss", 9e7, start=date(2023, 12, 1), end=date(2024, 11, 30))
    loaded.replace_facts("acme", [*acme_facts(), other_span])
    assert loaded.query("SELECT period_end FROM fin_annual") == [{"period_end": FY_2024[1]}]


def test_a_year_without_revenue_after_one_with_revenue_raises_no_revenue_signal(
    loaded: Store,
) -> None:
    loaded.replace_facts("acme", [*acme_facts(without="Revenues"), *acme_prior_year()])
    assert (
        loaded.query("SELECT kind FROM signals WHERE slug = 'acme' AND category = 'fundamental'")
        == []
    )


def test_trailing_net_income_makes_a_company_without_revenue_trailing(loaded: Store) -> None:
    interim = [fact for fact in half_year() if fact.tag != "Revenues"]
    loaded.replace_facts("acme", [*acme_facts(without="Revenues"), *interim])
    assert one(
        loaded, "SELECT basis, period_end, revenue, net_income FROM fin_ttm WHERE slug = 'acme'"
    ) == ("ttm", H1_2025[1], None, 1.4e8)


INCLUDING_TAX = "RevenueFromContractWithCustomerIncludingAssessedTax"
EXCLUDING_TAX = "RevenueFromContractWithCustomerExcludingAssessedTax"


@pytest.mark.parametrize(
    ("revenue_tags", "revenue"),
    [({INCLUDING_TAX: 2.1e9}, 2.1e9), ({INCLUDING_TAX: 2.1e9, EXCLUDING_TAX: 2e9}, 2e9)],
    ids=["only including assessed tax", "excluding assessed tax wins"],
)
def test_revenue_including_assessed_tax_counts_when_it_is_the_only_one(
    loaded: Store, revenue_tags: dict[str, float], revenue: float
) -> None:
    filed = [
        us_fact(tag, value, start=FY_2024[0], end=FY_2024[1]) for tag, value in revenue_tags.items()
    ]
    loaded.replace_facts("acme", [*acme_facts(without="Revenues"), *filed])
    assert one(loaded, "SELECT revenue FROM fin_annual") == (revenue,)


CASH = "CashAndCashEquivalentsAtCarryingValue"
DEBT_NONCURRENT = "LongTermDebtNoncurrent"
WITH_LEASES = "LongTermDebtAndCapitalLeaseObligations"


@pytest.mark.parametrize(
    ("filed", "cash"),
    [({"Cash": 3e8}, 3e8), ({"Cash": 3e8, CASH: 5e8}, 5e8)],
    ids=["only the plain cash line", "cash and equivalents win"],
)
def test_a_plain_cash_line_counts_when_it_is_the_only_one(
    loaded: Store, filed: dict[str, float], cash: float
) -> None:
    lines = [year_end_2024(US, tag, value) for tag, value in filed.items()]
    loaded.replace_facts("acme", [*acme_facts(without=CASH), *lines])
    assert one(loaded, "SELECT cash FROM fin_annual") == (cash,)


SHORT_TERM_INVESTMENTS = {
    "their own line": (US, {"ShortTermInvestments": 3e8}, 3e8),
    "the largest of their lines": (
        US, {"ShortTermInvestments": 3e8, "MarketableSecuritiesCurrent": 2e8}, 3e8),
    "one line with cash, less the cash": (
        US, {"CashCashEquivalentsAndShortTermInvestments": 9e8}, 4e8),
    "IFRS current investments": (IFRS, {"CurrentInvestments": 1e8}, 1e8),
    "IFRS securities at fair value, current investments tagged 0": (
        IFRS, {"CurrentInvestments": 0.0,
               "CurrentFinancialAssetsAtFairValueThroughProfitOrLoss": 7e8}, 7e8),
}  # fmt: skip


@pytest.mark.parametrize(
    ("taxonomy", "filed", "investments"),
    list(SHORT_TERM_INVESTMENTS.values()),
    ids=list(SHORT_TERM_INVESTMENTS),
)
def test_short_term_investments_are_read(
    loaded: Store, taxonomy: str, filed: dict[str, float], investments: float
) -> None:
    lines = [year_end_2024(taxonomy, tag, value) for tag, value in filed.items()]
    loaded.replace_facts("acme", [*acme_facts(), *lines])
    assert one(loaded, "SELECT short_term_investments FROM fin_annual") == (investments,)


INVESTMENTS_300M = year_end_2024(US, "ShortTermInvestments", 3e8)


def test_short_term_investments_count_as_cash(loaded: Store) -> None:
    loaded.replace_facts("acme", [*acme_facts(), INVESTMENTS_300M])
    # debt 1bn less cash 500m and short-term investments 300m
    assert one(loaded, "SELECT net_debt FROM valuation") == (pytest.approx(2e8),)


def test_short_term_investments_count_as_cash_against_the_own_history(loaded: Store) -> None:
    loaded.replace_facts("acme", [*acme_facts(), INVESTMENTS_300M])
    today = one(loaded, "SELECT value FROM valuation_history WHERE latest AND metric = 'ev_ebitda'")
    assert today == (pytest.approx((5e9 + 2e8) / 3e8),)


def test_the_quarter_ends_short_term_investments_go_with_its_cash(loaded: Store) -> None:
    at_the_half_year = quarterly_fact("ShortTermInvestments", 1e8, start=None, end=H1_2025[1])
    loaded.replace_facts("acme", [*acme_facts(), *half_year(), INVESTMENTS_300M, at_the_half_year])
    row = one(loaded, "SELECT cash, short_term_investments FROM fin_ttm WHERE slug = 'acme'")
    assert row == (6e8, 1e8)


@pytest.mark.parametrize(
    ("filed", "debt"),
    [
        ({WITH_LEASES: 1.2e9, f"{WITH_LEASES}Current": 5e7}, 1.25e9),
        ({WITH_LEASES: 1.2e9, DEBT_NONCURRENT: 1e9}, 1e9),
    ],
    ids=["only debt with finance leases", "debt without leases wins"],
)
def test_debt_with_finance_leases_counts_when_nothing_narrower_is_filed(
    loaded: Store, filed: dict[str, float], debt: float
) -> None:
    lines = [year_end_2024(US, tag, value) for tag, value in filed.items()]
    loaded.replace_facts("acme", [*acme_facts(without=DEBT_NONCURRENT), *lines])
    assert one(loaded, "SELECT debt FROM fin_annual") == (debt,)


DEBT_LEVELS = {
    "long-term debt plus short-term borrowings": (
        US, {"LongTermDebt": 1e9, "ShortTermBorrowings": 2e8}, 1.2e9),
    "current debt that includes short-term borrowings": (
        US, {DEBT_NONCURRENT: 8e8, "DebtCurrent": 3e8, "ShortTermBorrowings": 1e8}, 1.1e9),
    "a short-term borrowing tagged twice": (
        US, {DEBT_NONCURRENT: 8e8, "LongTermDebtCurrent": 5e7, "ShortTermBorrowings": 5e7},
        8.5e8),
    "the current portion and other short-term borrowings": (
        US, {DEBT_NONCURRENT: 8e8, "LongTermDebtCurrent": 5e7, "ShortTermBorrowings": 1e8},
        9.5e8),
    "only current debt": (US, {"DebtCurrent": 3.5e8}, 3.5e8),
    "only short-term borrowings": (US, {"ShortTermBorrowings": 1e8}, 1e8),
    "long-term notes payable": (US, {"LongTermNotesPayable": 2.7e8}, 2.7e8),
    "IFRS all borrowings": (IFRS, {"Borrowings": 1.3e9, "ShorttermBorrowings": 1e8}, 1.3e9),
    "IFRS long-term plus short-term borrowings": (
        IFRS, {"LongtermBorrowings": 9e8, "ShorttermBorrowings": 1e8}, 1e9),
    "IFRS with the current portion": (
        IFRS, {"LongtermBorrowings": 9e8, "CurrentPortionOfLongtermBorrowings": 3e8,
               "ShorttermBorrowings": 1e8}, 1.3e9),
    "IFRS all current borrowings": (
        IFRS, {"LongtermBorrowings": 9e8,
               "CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings": 4e8,
               "ShorttermBorrowings": 1e8}, 1.3e9),
}  # fmt: skip


@pytest.mark.parametrize(
    ("taxonomy", "filed", "debt"), list(DEBT_LEVELS.values()), ids=list(DEBT_LEVELS)
)
def test_debt_counts_every_borrowing_once(
    loaded: Store, taxonomy: str, filed: dict[str, float], debt: float
) -> None:
    lines = [year_end_2024(taxonomy, tag, value) for tag, value in filed.items()]
    loaded.replace_facts("acme", [*acme_facts(without=DEBT_NONCURRENT), *lines])
    assert one(loaded, "SELECT debt FROM fin_annual") == (debt,)


def test_the_quarter_end_debt_counts_every_borrowing_once(loaded: Store) -> None:
    quarter_end = [
        quarterly_fact(tag, value, start=None, end=H1_2025[1])
        for tag, value in (
            (DEBT_NONCURRENT, 8e8),
            ("LongTermDebtCurrent", 5e7),
            ("ShortTermBorrowings", 5e7),
        )
    ]
    loaded.replace_facts("acme", [*acme_facts(), *half_year(), *quarter_end])
    assert one(loaded, "SELECT debt FROM fin_ttm WHERE slug = 'acme'") == (8.5e8,)


OP_INCOME_UP_50M = first_halves("OperatingIncomeLoss", 1.5e8, 1e8)
DNA_UP_10M = first_halves("DepreciationDepletionAndAmortization", 6e7, 5e7)
CFO_UP_100M = first_halves("NetCashProvidedByUsedInOperatingActivities", 3e8, 2e8)
CAPEX_UP_10M = first_halves("PaymentsToAcquirePropertyPlantAndEquipment", 6e7, 5e7)


DEPRECIATION_UP_20M = first_halves("Depreciation", 7e7, 5e7)
AMORTISATION_UP_5M = first_halves("AmortizationOfIntangibleAssets", 1.5e7, 1e7)


@pytest.mark.parametrize(
    ("interim", "ebitda"),
    [
        (OP_INCOME_UP_50M, 3e8),
        ([*OP_INCOME_UP_50M, *DNA_UP_10M], 3.6e8),
        ([*OP_INCOME_UP_50M, *DEPRECIATION_UP_20M, *AMORTISATION_UP_5M], 3.75e8),
    ],
    ids=["only operating income trailing", "both parts trailing", "D&A tagged as two lines"],
)
def test_ebitda_is_the_fiscal_years_unless_all_its_parts_are_trailing(
    loaded: Store, interim: list[Fact], ebitda: float
) -> None:
    loaded.replace_facts("acme", [*acme_facts(), *interim])
    assert one(loaded, "SELECT op_income, ebitda FROM fin_ttm WHERE slug = 'acme'") == (
        2.5e8,
        ebitda,
    )


@pytest.mark.parametrize(
    ("interim", "fcf"),
    [(CFO_UP_100M, 4e8), ([*CFO_UP_100M, *CAPEX_UP_10M], 4.9e8)],
    ids=["only operating cash flow trailing", "both parts trailing"],
)
def test_free_cash_flow_is_the_fiscal_years_unless_all_its_parts_are_trailing(
    loaded: Store, interim: list[Fact], fcf: float
) -> None:
    loaded.replace_facts("acme", [*acme_facts(), *interim])
    assert one(loaded, "SELECT cfo, fcf FROM fin_ttm WHERE slug = 'acme'") == (6e8, fcf)


# ---------------------------------------------------------------- quality and strength figures
def acme_2024(store: Store, column: str) -> object:
    """Return one of ACME's fiscal 2024 figures from fin_annual."""
    (year,) = store.query("SELECT * FROM fin_annual WHERE slug = 'acme'")
    return year[column]


@pytest.mark.parametrize(
    ("fact", "column", "value"),
    [
        (fiscal_2024(US, "GrossProfit", 8e8), "gross_profit", 8e8),
        (fiscal_2024(IFRS, "FinanceCosts", 5e7), "interest_expense", 5e7),
        (fiscal_2024(US, "ShareBasedCompensation", 3e7), "share_based_pay", 3e7),
        (year_end_2024(US, "StockholdersEquity", 1.5e9), "equity", 1.5e9),
        (year_end_2024(IFRS, "Assets", 4e9), "total_assets", 4e9),
        (manual_fact("interest_expense", 6e7), "interest_expense", 6e7),
        (manual_fact("equity", 1.6e9, flow=False), "equity", 1.6e9),
    ],
    ids=[
        "gross profit", "finance costs", "share-based pay", "equity", "total assets",
        "typed interest", "typed equity",
    ],
)  # fmt: skip
def test_a_year_carries_the_figures_for_quality_and_strength(
    loaded: Store, fact: Fact, column: str, value: float
) -> None:
    loaded.replace_facts("acme", [*acme_facts(), fact])
    assert acme_2024(loaded, column) == value


COST_OF_REVENUE = fiscal_2024(US, "CostOfRevenue", 1.2e9)  # against revenue of 2bn
COST_OF_GOODS = fiscal_2024(US, "CostOfGoodsAndServicesSold", 9e8)  # a part of it
GROSS_PROFIT_LINE = fiscal_2024(US, "GrossProfit", 7.5e8)
OWNERS_EQUITY = year_end_2024(US, "StockholdersEquity", 1.4e9)
TOTAL_EQUITY = year_end_2024(
    US, "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", 1.5e9
)
INTEREST_EXPENSE = fiscal_2024(US, "InterestExpense", 9e7)
INTEREST_NONOPERATING = fiscal_2024(US, "InterestExpenseNonoperating", 6e7)


@pytest.mark.parametrize(
    ("facts", "gross_profit"),
    [
        ([COST_OF_REVENUE], 8e8),
        ([COST_OF_REVENUE, COST_OF_GOODS], 8e8),
        ([COST_OF_REVENUE, GROSS_PROFIT_LINE], 7.5e8),
    ],
    ids=["from the cost of revenue", "a part never stands for the total", "the filed line wins"],
)
def test_gross_profit_without_its_line_is_revenue_less_the_cost_of_revenue(
    loaded: Store, facts: list[Fact], gross_profit: float
) -> None:
    loaded.replace_facts("acme", [*acme_facts(), *facts])
    assert acme_2024(loaded, "gross_profit") == gross_profit


@pytest.mark.parametrize(
    ("facts", "equity"),
    [([OWNERS_EQUITY], 1.4e9), ([OWNERS_EQUITY, TOTAL_EQUITY], 1.5e9)],
    ids=["the owners' alone", "non-controlling interests included where filed"],
)
def test_equity_is_the_total_with_non_controlling_interests(
    loaded: Store, facts: list[Fact], equity: float
) -> None:
    loaded.replace_facts("acme", [*acme_facts(), *facts])
    assert acme_2024(loaded, "equity") == equity


@pytest.mark.parametrize(
    ("facts", "interest"),
    [([INTEREST_EXPENSE], 9e7), ([INTEREST_EXPENSE, INTEREST_NONOPERATING], 6e7)],
    ids=["the only line", "the non-operating line where split out"],
)
def test_interest_expense_is_the_non_operating_line_where_filed(
    loaded: Store, facts: list[Fact], interest: float
) -> None:
    loaded.replace_facts("acme", [*acme_facts(), *facts])
    assert acme_2024(loaded, "interest_expense") == interest


def test_a_date_that_gives_only_equity_has_no_balance_sheet_row(loaded: Store) -> None:
    # a 10-Q's statement of equity shows the balance at the start of last year's quarter too
    opening = quarterly_fact("StockholdersEquity", 1.3e9, start=None, end=date(2024, 6, 30))
    loaded.replace_facts("acme", [*acme_facts(), opening])
    assert loaded.query("SELECT * FROM balance_sheet WHERE period_end = '2024-06-30'") == []


# ---------------------------------------------------------------- write-downs in EBITDA
WRITE_DOWNS = {
    "an aggregate": ([(US, "AssetImpairmentCharges", 5e7)], 3.5e8),
    "goodwill and long-lived assets": (
        [(US, "GoodwillImpairmentLoss", 3e7), (US, "ImpairmentOfLongLivedAssetsHeldForUse", 2e7)],
        3.5e8,
    ),
    "an aggregate larger than its classes": (
        [(US, "AssetImpairmentCharges", 6e7), (US, "GoodwillImpairmentLoss", 3e7)], 3.6e8),
    "the largest of two goodwill lines": (
        [(US, "GoodwillImpairmentLoss", 3e7), (US, "GoodwillAndIntangibleAssetImpairment", 4e7)],
        3.4e8,
    ),
    "a net reversal": (
        [(IFRS, "ImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss", -2e7),
         (IFRS, "ImpairmentLossRecognisedInProfitOrLoss", 1e7)],
        2.8e8,
    ),
}  # fmt: skip


@pytest.mark.parametrize(("filed", "ebitda"), list(WRITE_DOWNS.values()), ids=list(WRITE_DOWNS))
def test_ebitda_adds_back_write_downs(
    loaded: Store, filed: list[tuple[str, str, float]], ebitda: float
) -> None:
    loaded.replace_facts("acme", [*acme_facts(), *(fiscal_2024(*line) for line in filed)])
    assert one(loaded, "SELECT ebitda FROM fin_annual") == (ebitda,)


def test_a_write_down_the_newest_report_leaves_out_is_not_added_back(loaded: Store) -> None:
    restated = [
        fact.model_copy(update={"accession": "fy2025", "filed": date(2026, 2, 20)})
        for fact in (
            fiscal_2024(US, "OperatingIncomeLoss", 2e8),
            fiscal_2024(US, "AssetImpairmentCharges", 1e7),
        )
    ]
    loaded.replace_facts("acme", [
        *acme_facts(),
        fiscal_2024(US, "AssetImpairmentCharges", 5e7),
        fiscal_2024(US, "GoodwillImpairmentLoss", 4e7),  # only in the year's own report
        *restated,
    ])  # fmt: skip
    assert one(loaded, "SELECT ebitda FROM fin_annual") == (3.1e8,)


DNA_AND_WRITE_DOWNS = (
    IFRS,
    "DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss",
)


@pytest.mark.parametrize(
    ("without", "dna"),
    [(None, 1e8), ("DepreciationDepletionAndAmortization", 1.4e8)],
    ids=["beside a D&A line", "as the only D&A line"],
)
def test_depreciation_that_includes_write_downs_is_not_added_again(
    loaded: Store, without: str | None, dna: float
) -> None:
    loaded.replace_facts("acme", [
        *acme_facts(without=without),
        fiscal_2024(*DNA_AND_WRITE_DOWNS, 1.4e8),
        fiscal_2024(IFRS, "ImpairmentLossRecognisedInProfitOrLoss", 4e7),
    ])  # fmt: skip
    assert one(loaded, "SELECT dna, ebitda FROM fin_annual") == (dna, 3.4e8)


def test_a_one_off_gain_comes_off_ebitda_beside_filed_figures(loaded: Store) -> None:
    loaded.replace_facts("acme", [*acme_facts(), manual_fact("one_off_gains", 5e7)])
    assert one(loaded, "SELECT ebitda FROM fin_annual") == (2.5e8,)


@pytest.mark.parametrize(
    ("adjustment", "ebitda"),
    [
        (fiscal_2024(US, "AssetImpairmentCharges", 5e7), 3.5e8),
        (quarterly_fact("AssetImpairmentCharges", 2e7, start=H1_2025[0], end=H1_2025[1]), 3e8),
        (manual_fact("one_off_gains", 5e7), 2.5e8),
    ],
    ids=["a write-down in the fiscal year", "a write-down in the year to date", "a one-off gain"],
)
def test_trailing_ebitda_stays_on_the_fiscal_year_after_an_adjustment(
    loaded: Store, adjustment: Fact, ebitda: float
) -> None:
    loaded.replace_facts("acme", [*acme_facts(), *OP_INCOME_UP_50M, *DNA_UP_10M, adjustment])
    assert one(loaded, "SELECT ebitda FROM fin_ttm WHERE slug = 'acme'") == (ebitda,)


def test_companies_without_quarterlies_are_valued_on_the_annual_report(loaded: Store) -> None:
    basis, period_end = one(
        loaded, "SELECT basis, fin_period_end FROM valuation WHERE slug = 'acme'"
    )
    assert (basis, period_end) == ("annual", date(2024, 12, 31))


def test_export(loaded: Store, tmp_path: Path) -> None:
    written = write_exports(loaded, tmp_path)
    assert written == {"valuation": 2, "financials": 1}
    valuation = json.loads((tmp_path / "valuation.json").read_text())
    acme = next(r for r in valuation if r["slug"] == "acme")
    assert acme["mcap_bn"] == 5.0
    assert acme["mcap_eur_bn"] == 4.55  # 5bn USD at 1.1 USD per EUR, rounded
    assert acme["price_date"] == "2026-10-27"
    euro_co = next(r for r in valuation if r["slug"] == "euro-co")
    assert euro_co["price"] is None
    financials = json.loads((tmp_path / "financials.json").read_text())
    assert financials == [{
        "id": "acme-2024", "slug": "acme", "fy": "2024", "estimate": False, "revenue": 2.0,
        "op_income": 0.2, "margin_pct": 10.0, "net_income": 0.1, "fcf": 0.4, "units": "bn",
        "ccy": "USD",
    }]  # fmt: skip


def test_replace_facts_rolls_back_on_error(loaded: Store) -> None:
    bad = us_fact("Revenues", 1.0, start=None, end=date(2024, 12, 31))
    object.__setattr__(bad, "value", "not a number")
    with pytest.raises(Exception):  # noqa: B017, PT011
        loaded.replace_facts("acme", [bad])
    assert one(loaded, "SELECT count(*) FROM raw_facts WHERE slug = 'acme'") == (11,)


# ---------------------------------------------------------------- refresh jobs
def _bar() -> PriceBar:
    return PriceBar(
        slug="acme", date=date(2026, 10, 27), open=None, high=None, low=None, close=1.0,
        volume=None, ccy="USD", source="fake",
    )  # fmt: skip


class _Returns:
    def __init__(self, *bars: PriceBar) -> None:
        self._bars = list(bars)

    def fetch(self, company: Company) -> list[PriceBar]:
        return [bar.model_copy(update={"slug": company.slug}) for bar in self._bars]


class _Raises:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def fetch(self, company: Company) -> list[PriceBar]:  # noqa: ARG002  (Provider signature)
        raise self._error


def _prices_job(store: Store, providers: dict[str, Provider[PriceBar]]) -> CompanyJob[PriceBar]:
    def write(_company: Company, bars: Sequence[PriceBar]) -> int:
        return store.upsert_prices(bars)

    return CompanyJob(Job.PRICES, lambda c: c.sources.prices, providers, write)


def _watchlist(*prices_sources: str) -> Watchlist:
    return Watchlist(
        companies=tuple(
            make_company(f"c{i}", prices=source) for i, source in enumerate(prices_sources)
        )
    )


def test_fx_job_fetches_every_watchlist_currency(store: Store, watchlist: Watchlist) -> None:
    requested: list[set[str]] = []

    def fetch(currencies: set[str]) -> list[FxRate]:
        requested.append(currencies)
        return [FxRate(date=date(2026, 10, 27), base="EUR", quote="USD", rate=1.1, source="t")]

    report = FxJob(fetch, store.upsert_fx).run(watchlist)
    assert (requested, report.rows) == ([{"EUR", "USD"}], 1)


def test_company_job_writes_each_company(store: Store) -> None:
    job = _prices_job(store, {"twelvedata": _Returns(_bar())})
    report = job.run(_watchlist("twelvedata", "twelvedata"))
    assert (report.ok, report.rows) == (["c0", "c1"], 2)


def test_company_job_skips_companies_without_a_provider(store: Store) -> None:
    report = _prices_job(store, {}).run(_watchlist("yahoo"))
    assert report.skipped == {"c0": "no yahoo provider configured"}


def test_company_job_skips_companies_missing_an_identifier(store: Store) -> None:
    job = _prices_job(store, {"yahoo": _Raises(MissingIdentifierError("no cik"))})
    assert job.run(_watchlist("yahoo")).skipped == {"c0": "no cik"}


@pytest.mark.parametrize(
    "error", [ProviderError("yahoo changed"), httpx.ConnectError("yahoo changed")]
)
def test_one_failing_company_does_not_stop_the_others(store: Store, error: Exception) -> None:
    job = _prices_job(store, {"yahoo": _Raises(error), "twelvedata": _Returns(_bar())})
    report = job.run(_watchlist("yahoo", "twelvedata"))
    assert (report.failed, report.ok) == ({"c0": "yahoo changed"}, ["c1"])


def test_report_lines_list_failed_companies_and_skipped_ones_by_reason(store: Store) -> None:
    job = _prices_job(store, {"yahoo": _Raises(ProviderError("down"))})
    companies = (
        make_company("c0", prices="yahoo"), make_company("c1"),
        make_company("c2", prices="euronext", mic="XAMS"), make_company("c3"),
    )  # fmt: skip
    report = job.run(Watchlist(companies=companies))
    assert report.lines() == [
        "prices: 0 rows, 0 ok, 3 skipped, 1 failed (c0)",
        "  failed  c0: down",
        "  skipped c1, c3: no twelvedata provider configured",
        "  skipped c2: no euronext provider configured",
    ]


def test_prices_without_twelvedata_key_are_skipped(store: Store, settings: Settings) -> None:
    no_key = settings.model_copy(update={"twelvedata_api_key": None})
    with httpx.Client() as client:
        report = build_jobs(store, client, no_key)[Job.PRICES].run(_watchlist("twelvedata"))
    assert report.skipped == {"c0": "no twelvedata provider configured"}


def test_financials_skip_companies_without_a_file_or_identifier(
    store: Store, settings: Settings
) -> None:
    watchlist = Watchlist(
        companies=(
            make_company("m", financials="manual"),
            make_company("s", cik=None),
            make_company("e", financials="esef"),
        )
    )
    with httpx.Client() as client:
        report = build_jobs(store, client, settings)[Job.FINANCIALS].run(watchlist)
    assert report.skipped == {
        "m": f"no {settings.manual_dir / 'm.yaml'} (see financials.example/)",
        "s": "no cik in watchlist.yaml",
        "e": "no lei in watchlist.yaml (run `wl resolve-ids`)",
    }


def _no_rebuild(_settings: Settings) -> None:
    pass


class _Recorder:
    def __init__(self, job: Job, seen: dict[Job, list[str]]) -> None:
        self._job, self._seen = job, seen

    def run(self, watchlist: Watchlist) -> RunReport:
        self._seen[self._job] = [c.slug for c in watchlist.companies]
        return RunReport(self._job)


def test_refresh_for_some_companies_still_covers_every_currency(
    settings: Settings, watchlist: Watchlist, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[Job, list[str]] = {}
    jobs = {job: _Recorder(job, seen) for job in Job}

    def recording_jobs(*_args: object) -> dict[Job, _Recorder]:
        return jobs

    monkeypatch.setattr(pipeline, "build_jobs", recording_jobs)
    monkeypatch.setattr(pipeline, "build_marts", _no_rebuild)
    monkeypatch.setattr(pipeline, "log_scores", _no_rebuild)
    reports = pipeline.run_refresh(settings, watchlist, slugs=["euro-co"])
    assert [r.job for r in reports] == list(Job)
    whole_list = {job: ["acme", "euro-co"] for job in pipeline.WHOLE_LIST_JOBS}
    assert seen == {**{job: ["euro-co"] for job in Job}, **whole_list}
    with Store.open(settings, read_only=True) as store:
        assert len(store.query("SELECT * FROM companies")) == 2  # the whole list is synced


@pytest.mark.parametrize(
    ("error", "described"),
    [
        (
            httpx.HTTPStatusError(
                "404", request=httpx.Request("GET", "https://x.test/series?apikey=secret"),
                response=httpx.Response(404),
            ),
            "HTTP 404 from https://x.test/series",
        ),
        (httpx.ConnectError("connection refused"), "connection refused"),
        (ProviderError("no data"), "no data"),
    ],
)  # fmt: skip
def test_failures_are_described_without_the_query_string(error: Exception, described: str) -> None:
    assert pipeline.describe_error(error) == described
