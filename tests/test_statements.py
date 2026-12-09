from __future__ import annotations

import math
import sys
from dataclasses import dataclass, replace
from datetime import date, timedelta
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar

import httpx
import pandas as pd
import pytest

from wl.config import Watchlist
from wl.mcp_server import financials_of
from wl.models import Fact, StatementFigure
from wl.pipeline import Job, RunReport, build_jobs
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.manual import ManualProvider
from wl.sources.yahoo_statements import YahooStatementsProvider

from .conftest import acme_facts, half_year, make_company, one, quarterly_fact, with_industry

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from wl.settings import Settings
    from wl.store import Row, Store

FY = date(2025, 12, 31)
QUARTERS = (date(2025, 12, 31), date(2026, 3, 31), date(2026, 6, 30), date(2026, 9, 30))
AS_REPORTED = "Total Operating Income As Reported"
DEPRECIATION = "Reconciled Depreciation"
CONCEPT_OF = MappingProxyType({
    "Total Revenue": "revenue", AS_REPORTED: "op_income", "Operating Income": "op_income",
    "Net Income": "net_income", DEPRECIATION: "dna",
})  # fmt: skip


# ---------------------------------------------------------------- the source
def _frame(lines: Mapping[str, tuple[float, ...]], ends: tuple[str, ...]) -> pd.DataFrame:
    return pd.DataFrame(dict(lines), index=pd.DatetimeIndex(ends)).T


class _Ticker:
    """Stands in for yfinance's Ticker: two quarters and a fiscal year, reported in EUR."""

    quarters: ClassVar[tuple[str, ...]] = ("2026-09-30", "2026-06-30")
    quarter_lines: ClassVar[Mapping[str, tuple[float, ...]]] = MappingProxyType({
        "Total Revenue": (1.2e9, 1.1e9),
        "Operating Income": (1.3e8, math.nan),  # Yahoo does not know the second one
        "Gross Profit": (5e8, 5e8),  # a line we do not read
    })  # fmt: skip
    info: ClassVar[Mapping[str, str]] = MappingProxyType({"financialCurrency": "EUR"})

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol

    @property
    def quarterly_income_stmt(self) -> pd.DataFrame:
        return _frame(self.quarter_lines, self.quarters)

    @property
    def income_stmt(self) -> pd.DataFrame:
        return _frame({"Total Revenue": (4e9,), "Net Income": (2e8,)}, ("2025-12-31",))


class _Twice(_Ticker):
    quarters: ClassVar[tuple[str, ...]] = ("2026-09-30", "2026-09-30")


class _Halves(_Ticker):
    quarters: ClassVar[tuple[str, ...]] = ()
    quarter_lines: ClassVar[Mapping[str, tuple[float, ...]]] = MappingProxyType({})


class _NoYears(_Ticker):
    @property
    def income_stmt(self) -> pd.DataFrame:
        return pd.DataFrame()


class _NoCurrency(_Ticker):
    info: ClassVar[Mapping[str, str]] = MappingProxyType({})


class _Limited(_Ticker):
    @property
    def quarterly_income_stmt(self) -> pd.DataFrame:
        from yfinance.exceptions import YFRateLimitError  # noqa: PLC0415

        raise YFRateLimitError


def _fetch_with(monkeypatch: pytest.MonkeyPatch, ticker: type[_Ticker]) -> list[tuple[object, ...]]:
    import yfinance  # noqa: PLC0415

    monkeypatch.setattr(yfinance, "Ticker", ticker)
    figures = YahooStatementsProvider().fetch(make_company("euro-co", reporting_ccy="EUR"))
    return [(f.concept, f.tag, f.months, f.period_end, f.value) for f in figures]


def test_quarterly_and_annual_rows_become_figures_in_our_concepts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _fetch_with(monkeypatch, _Ticker) == [
        ("revenue", "Total Revenue", 3, date(2026, 9, 30), 1.2e9),
        ("revenue", "Total Revenue", 3, date(2026, 6, 30), 1.1e9),
        ("op_income", "Operating Income", 3, date(2026, 9, 30), 1.3e8),
        ("revenue", "Total Revenue", 12, FY, 4e9),
        ("net_income", "Net Income", 12, FY, 2e8),
    ]


def test_a_period_given_twice_is_kept_once(monkeypatch: pytest.MonkeyPatch) -> None:
    quarters = [row[:4] for row in _fetch_with(monkeypatch, _Twice) if row[2] == 3]
    assert quarters == [
        ("revenue", "Total Revenue", 3, date(2026, 9, 30)),
        ("op_income", "Operating Income", 3, date(2026, 9, 30)),
    ]


def test_a_company_without_quarterly_statements_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(MissingIdentifierError, match=r"type them in financials/euro-co\.yaml"):
        _fetch_with(monkeypatch, _Halves)


@pytest.mark.parametrize("ticker", [_NoYears, _NoCurrency], ids=["no years", "no currency"])
def test_an_incomplete_answer_is_a_failure_not_an_empty_history(
    monkeypatch: pytest.MonkeyPatch, ticker: type[_Ticker]
) -> None:
    with pytest.raises(ProviderError, match="no full statements for EURO-CO"):
        _fetch_with(monkeypatch, ticker)


def test_the_provider_reports_yahoo_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ProviderError, match="Yahoo statements for EURO-CO"):
        _fetch_with(monkeypatch, _Limited)


def test_without_yfinance_every_company_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "yfinance", None)  # makes the import fail
    with pytest.raises(MissingIdentifierError, match="--extra yahoo"):
        YahooStatementsProvider().fetch(make_company("euro-co", reporting_ccy="EUR"))


# ---------------------------------------------------------------- what Yahoo gives, as stored
@dataclass(frozen=True, slots=True)
class InYahoo:
    """A company's statements in Yahoo: four quarters and the fiscal year before them.

    The defaults are euro-co's: revenue 4.4bn over the quarters and 4bn in the year, as
    filed (``esef_year``); the "as reported" operating income agrees with the filed 400m,
    Yahoo's "Operating Income" (300m) does not.
    """

    slug: str = "euro-co"
    ccy: str = "EUR"
    quarters: tuple[date, ...] = QUARTERS
    fy_end: date = FY
    revenue: tuple[float, ...] = (1e9, 1.1e9, 1.1e9, 1.2e9)
    as_reported: tuple[float, ...] = (1e8, 1.1e8, 1.2e8, 1.3e8)
    revenue_fy: float = 4e9
    net_income_fy: float = 2e8


EURO_CO = InYahoo()
# ACME's fiscal 2024 as acme_facts() files it, and the four quarters after it
ACME = InYahoo(
    slug="acme", ccy="USD", fy_end=date(2024, 12, 31), revenue_fy=2e9, net_income_fy=1e8,
    quarters=(date(2024, 12, 31), date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30)),
)  # fmt: skip


def figure(given: InYahoo, tag: str, months: int, end: date, value: float) -> StatementFigure:
    return StatementFigure.model_validate({
        "slug": given.slug, "concept": CONCEPT_OF[tag], "tag": tag, "months": months,
        "period_end": end, "value": value, "ccy": given.ccy, "source": "yahoo",
    })  # fmt: skip


def statements(given: InYahoo = EURO_CO) -> list[StatementFigure]:
    """Build the figures Yahoo gives for ``given``, as the source stores them."""
    quarterly = {
        "Total Revenue": given.revenue,
        AS_REPORTED: given.as_reported,
        "Operating Income": (7.5e7,) * 4,
        "Net Income": (5e7,) * 4,
    }
    yearly = {
        "Total Revenue": given.revenue_fy,
        AS_REPORTED: 4e8,
        "Operating Income": 3e8,
        "Net Income": given.net_income_fy,
    }
    return [
        *(figure(given, tag, 3, end, value)
          for tag, values in quarterly.items()
          for end, value in zip(given.quarters, values, strict=True)),
        *(figure(given, tag, 12, given.fy_end, value) for tag, value in yearly.items()),
    ]  # fmt: skip


def esef_year(
    slug: str = "euro-co", end: date = FY, *, revenue: float = 4e9, op_income: float = 4e8
) -> list[Fact]:
    """Build a fiscal year as an ESEF report files it; its net income is 200m."""
    values = {
        "Revenue": revenue, "ProfitLossFromOperatingActivities": op_income, "ProfitLoss": 2e8,
    }  # fmt: skip
    start = end.replace(year=end.year - 1) + timedelta(days=1)
    return [
        Fact(
            slug=slug, taxonomy="ifrs-full", tag=tag, unit="EUR", period_start=start,
            period_end=end, value=value, form="ESEF", source="esef", source_url="u",
        )
        for tag, value in values.items()
    ]  # fmt: skip


def statements_report(store: Store, settings: Settings) -> RunReport:
    with httpx.Client() as client:
        job = build_jobs(store, client, settings)[Job.STATEMENTS]
        return job.run(Watchlist(companies=(make_company("acme"),)))


def test_statement_figures_replace_a_companys_rows_whole(listed: Store) -> None:
    listed.replace_statement_figures("euro-co", [figure(EURO_CO, "Total Revenue", 3, FY, 1e9)])
    listed.replace_statement_figures("euro-co", [figure(EURO_CO, "Net Income", 3, FY, 2e8)])
    assert listed.query("SELECT tag FROM raw_statement_figures") == [{"tag": "Net Income"}]


def test_a_company_that_files_10qs_is_left_to_them(listed: Store, settings: Settings) -> None:
    listed.replace_facts("acme", [*acme_facts(), *half_year()])
    assert statements_report(listed, settings).skipped == {
        "acme": "its own interim figures (10-Qs or typed) give the trailing figures"
    }


# ---------------------------------------------------------------- trailing figures
def trailing(store: Store, slug: str = "euro-co") -> Row:
    (row,) = store.query(
        "SELECT basis, period_end, revenue, op_income, net_income, op_margin_pct, ttm_source, "
        "ttm_figures FROM fin_ttm WHERE slug = ?",
        [slug],
    )
    return row


def problems(store: Store) -> dict[str, object]:
    rows = store.query("SELECT tag, problem FROM interim_ttm WHERE slug = 'euro-co'")
    return {str(row["tag"]): row["problem"] for row in rows}


def with_euro_co(store: Store, given: InYahoo = EURO_CO, *, op_income: float = 4e8) -> Store:
    """Store euro-co's filed fiscal 2025 (operating income as given) and Yahoo's statements."""
    store.replace_facts("euro-co", esef_year(op_income=op_income))
    store.replace_statement_figures("euro-co", statements(given))
    return store


def test_four_contiguous_quarters_past_the_fiscal_year_make_revenue_trailing(
    listed: Store,
) -> None:
    row = trailing(with_euro_co(listed))
    assert (row["basis"], row["period_end"], row["revenue"], row["ttm_source"]) == (
        "ttm", QUARTERS[-1], 4.4e9, "yahoo",
    )  # fmt: skip


def test_the_operating_income_line_that_agrees_with_the_report_is_used(listed: Store) -> None:
    row = trailing(with_euro_co(listed))
    assert (row["op_income"], row["op_margin_pct"]) == (4.6e8, pytest.approx(4.6e8 / 4.4e9 * 100))


def test_a_line_whose_fiscal_year_differs_from_the_report_says_so(listed: Store) -> None:
    assert problems(with_euro_co(listed))["Operating Income"] == (
        "its fiscal year differs from the filed one"
    )


def test_a_figure_whose_fiscal_year_disagrees_with_the_report_keeps_its_annual_value(
    listed: Store,
) -> None:
    row = trailing(with_euro_co(listed, replace(EURO_CO, net_income_fy=2.1e8)))  # 5% off
    assert (row["net_income"], row["ttm_figures"]) == (
        2e8, ["revenue", "op_income", "op_margin_pct"],
    )  # fmt: skip


def test_the_margin_is_the_fiscal_years_unless_revenue_and_operating_income_are_both_trailing(
    listed: Store,
) -> None:
    row = trailing(with_euro_co(listed, op_income=5e8))  # neither Yahoo line agrees
    assert (row["revenue"], row["op_income"], row["op_margin_pct"]) == (4.4e9, 5e8, 12.5)


def filed_dna(value: float) -> Fact:
    """Build euro-co's filed D&A for fiscal 2025."""
    (revenue, *_) = esef_year()
    return revenue.model_copy(update={"tag": "DepreciationAndAmortisationExpense", "value": value})


def yahoo_dna(fiscal_year: float) -> list[StatementFigure]:
    """Build Yahoo's D&A: 220m over the four quarters, and the fiscal year's as given."""
    quarters = zip(QUARTERS, (5e7, 5e7, 6e7, 6e7), strict=True)
    return [
        *(figure(EURO_CO, DEPRECIATION, 3, end, value) for end, value in quarters),
        figure(EURO_CO, DEPRECIATION, 12, FY, fiscal_year),
    ]


@pytest.mark.parametrize(
    ("yahoo_fiscal_year", "ebitda"),
    [(2e8, 4.6e8 + 2.2e8), (2.5e8, 4e8 + 2e8)],
    ids=["its D&A agrees: trailing", "its D&A differs: the fiscal year's"],
)
def test_ebitda_is_trailing_when_yahoos_depreciation_agrees_with_the_report(
    listed: Store, yahoo_fiscal_year: float, ebitda: float
) -> None:
    listed.replace_facts("euro-co", [*esef_year(), filed_dna(2e8)])
    listed.replace_statement_figures("euro-co", [*statements(), *yahoo_dna(yahoo_fiscal_year)])
    assert one(listed, "SELECT ebitda FROM fin_ttm WHERE slug = 'euro-co'") == (ebitda,)


def test_nothing_is_trailing_when_revenue_disagrees_with_the_report(listed: Store) -> None:
    row = trailing(with_euro_co(listed, replace(EURO_CO, revenue_fy=4.2e9)))
    assert (row["basis"], row["revenue"], row["ttm_source"], row["ttm_figures"]) == (
        "annual", 4e9, None, [],
    )  # fmt: skip


def test_no_line_counts_over_quarters_whose_revenue_is_not_trusted(listed: Store) -> None:
    store = with_euro_co(listed, replace(EURO_CO, revenue_fy=4.2e9))
    assert problems(store)[AS_REPORTED] == "revenue is not trusted"


@pytest.mark.parametrize(
    ("given", "problem"),
    [
        (replace(EURO_CO, quarters=(date(2025, 6, 30), *QUARTERS[:2], QUARTERS[3])),
         "not four quarters in a row"),
        (replace(EURO_CO, ccy="USD"), "not in the reporting currency"),
        (replace(EURO_CO, fy_end=date(2025, 12, 28), quarters=(
            date(2025, 3, 28), date(2025, 6, 27), date(2025, 9, 26), date(2025, 12, 28))),
         "no quarter after the filed fiscal year"),
        (replace(EURO_CO, revenue=(4e9, 1.1e9, 1.1e9, 1.2e9)),
         "the quarters look like years to date"),
    ],
    ids=["a gap", "another currency", "up to the fiscal year end", "years to date"],
)  # fmt: skip
def test_quarters_that_do_not_make_a_trailing_year_are_not_used(
    listed: Store, given: InYahoo, problem: str
) -> None:
    store = with_euro_co(listed, given)
    assert (problems(store)["Total Revenue"], trailing(store)["basis"]) == (problem, "annual")


def test_quarters_more_than_a_year_past_the_fiscal_year_are_not_used(listed: Store) -> None:
    year_before = date(2024, 12, 31)
    listed.replace_facts("euro-co", esef_year(end=year_before))
    listed.replace_statement_figures("euro-co", statements(replace(EURO_CO, fy_end=year_before)))
    assert problems(listed)["Total Revenue"] == (
        "the filed fiscal year is over a year older than the quarters"
    )


def test_the_fourth_quarter_counts_before_the_annual_report_is_in(listed: Store) -> None:
    next_four = (date(2026, 3, 31), date(2026, 6, 30), date(2026, 9, 30), date(2026, 12, 31))
    row = trailing(with_euro_co(listed, replace(EURO_CO, quarters=next_four)))
    assert (row["basis"], row["period_end"], row["revenue"]) == ("ttm", next_four[-1], 4.4e9)


def test_a_fiscal_year_ending_in_march_works_the_same(listed: Store) -> None:
    march = date(2026, 3, 31)
    widgets = make_company(
        "widgets", ccy="EUR", reporting_ccy="EUR", financials="esef", cik=None
    ).model_copy(update={"fiscal_year_end_month": 3})
    quarters = (march, date(2026, 6, 30), date(2026, 9, 30), date(2026, 12, 31))
    listed.sync_companies([widgets])
    listed.replace_facts("widgets", esef_year("widgets", end=march))
    listed.replace_statement_figures(
        "widgets", statements(replace(EURO_CO, slug="widgets", quarters=quarters, fy_end=march))
    )
    row = trailing(listed, "widgets")
    assert (row["basis"], row["period_end"], row["revenue"]) == ("ttm", quarters[-1], 4.4e9)


def test_a_company_that_files_10qs_never_uses_a_sources_quarters(listed: Store) -> None:
    listed.replace_facts("acme", [*acme_facts(), *half_year()])
    listed.replace_statement_figures("acme", statements(ACME))
    row = trailing(listed, "acme")
    assert (row["revenue"], row["ttm_source"]) == (2.3e9, "filed")


def test_a_company_without_trailing_figures_has_an_empty_list_and_no_source(
    listed: Store,
) -> None:
    listed.replace_facts("acme", acme_facts())
    row = trailing(listed, "acme")
    assert (row["basis"], row["ttm_source"], row["ttm_figures"]) == ("annual", None, [])


def test_a_sources_trailing_figures_never_reach_the_decision_score(
    loaded: Store, tmp_path: Path
) -> None:
    # no monthly closes: the multiple's own history has no latest value, so the company's
    # reported multiple comes from its valuation, which now has Yahoo's trailing figures
    with_industry(loaded, tmp_path)
    reported = "SELECT reported FROM peer_valuation WHERE slug = 'acme'"
    before = one(loaded, reported)
    loaded.replace_statement_figures("acme", statements(ACME))
    source = trailing(loaded, "acme")["ttm_source"]
    assert (source, before, one(loaded, reported)) == (
        "yahoo", (pytest.approx(5.5e9 / 3e8),), before,
    )  # fmt: skip


def test_a_sources_trailing_operating_income_never_decides_who_burns_cash(
    listed: Store,
) -> None:
    # the filed year made an operating profit while cash went out; Yahoo's quarters, trusted
    # because its fiscal year agrees with the filed one, add up to a loss
    cash_out = Fact(
        slug="euro-co", taxonomy="ifrs-full", tag="CashFlowsFromUsedInOperatingActivities",
        unit="EUR", period_start=date(2025, 1, 1), period_end=FY, value=-1e8, form="ESEF",
        source="esef", source_url="u",
    )  # fmt: skip
    listed.replace_facts("euro-co", [*esef_year(), cash_out])
    listed.replace_statement_figures(
        "euro-co", statements(replace(EURO_CO, as_reported=(-1e8,) * 4))
    )

    (row,) = listed.query("SELECT burns_cash, basis, op_income FROM funding WHERE slug = 'euro-co'")

    assert trailing(listed)["op_income"] == -4e8
    assert (row["burns_cash"], row["basis"], row["op_income"]) == (False, "annual", 4e8)


def test_financials_latest_names_its_trailing_figures(listed: Store) -> None:
    latest = financials_of(with_euro_co(listed), "euro-co", years=1)["latest"]
    assert isinstance(latest, dict)  # narrows the tool's result for the check below
    assert (latest["revenue"], latest["ttm_source"], latest["ttm_figures"]) == (
        4400.0, "yahoo", ["revenue", "op_income", "net_income", "op_margin_pct"],
    )  # fmt: skip


# ---------------------------------------------------------------- signals
def fundamental(store: Store, slug: str = "euro-co") -> list[tuple[object, ...]]:
    rows = store.query(
        "SELECT kind, date, title, source FROM signals "
        "WHERE slug = ? AND category = 'fundamental' ORDER BY date, kind",
        [slug],
    )
    return [tuple(row.values()) for row in rows]


GROWING = replace(EURO_CO, revenue=(1.4e9, 1.1e9, 1.1e9, 1.2e9))  # 4.8bn, +20% on the year


def test_trailing_revenue_far_above_the_fiscal_year_is_a_signal_dated_the_period_end(
    listed: Store,
) -> None:
    assert fundamental(with_euro_co(listed, GROWING)) == [(
        "revenue_growing", QUARTERS[-1],
        "Revenue over the twelve months to 30 Sep 2026 +20.0% against fiscal 2025", "yahoo",
    )]  # fmt: skip


def test_trailing_revenue_within_the_limits_is_no_signal(listed: Store) -> None:
    assert fundamental(with_euro_co(listed)) == []  # +10%


@pytest.mark.parametrize(
    ("filed_op_income", "expected"),
    [
        (4e8, [(
            "margin_up", QUARTERS[-1],
            ("Operating margin over the twelve months to 30 Sep 2026 +8.2 points against "
             "fiscal 2025, to 18.2%"), "yahoo",
        )]),
        (5e8, []),  # neither Yahoo line agrees with the report: no trailing operating income
    ],
)  # fmt: skip
def test_a_trailing_margin_signal_needs_revenue_and_operating_income_both_trailing(
    listed: Store, filed_op_income: float, expected: list[tuple[object, ...]]
) -> None:
    wider = replace(EURO_CO, as_reported=(2e8,) * 4)  # 800m on 4.4bn: 18.2%
    assert fundamental(with_euro_co(listed, wider, op_income=filed_op_income)) == expected


def test_the_fiscal_years_signal_stays_beside_the_trailing_one(listed: Store) -> None:
    listed.replace_facts("euro-co", [
        *esef_year(end=date(2024, 12, 31), revenue=3.2e9, op_income=3.2e8),
        *esef_year(),
    ])  # fmt: skip
    listed.replace_statement_figures("euro-co", statements(GROWING))
    assert [(kind, day) for kind, day, *_ in fundamental(listed)] == [
        ("revenue_growing", FY), ("revenue_growing", QUARTERS[-1]),
    ]  # fmt: skip


def test_a_10q_filers_trailing_figures_give_signals_too(listed: Store) -> None:
    h1, prior_h1 = (date(2025, 1, 1), date(2025, 6, 30)), (date(2024, 1, 1), date(2024, 6, 30))
    listed.replace_facts("acme", [
        *acme_facts(),
        quarterly_fact("Revenues", 1.5e9, start=h1[0], end=h1[1]),
        quarterly_fact("Revenues", 0.9e9, start=prior_h1[0], end=prior_h1[1]),
    ])  # fmt: skip
    assert fundamental(listed, "acme") == [(
        "revenue_growing", h1[1],
        "Revenue over the twelve months to 30 Jun 2025 +30.0% against fiscal 2024", "financials",
    )]  # fmt: skip


# ---------------------------------------------------------------- typed interim periods
def typed_halves(tmp_path: Path) -> list[Fact]:
    """Build ACME's typed first halves of 2025 and 2024, as financials/acme.yaml gives them.

    A file needs a year; the one here (2023) is older than acme_facts() and changes nothing.
    """
    (tmp_path / "acme.yaml").write_text("""
currency: USD
money_unit: millions
shares_unit: millions
years:
  - {period_end: 2023-12-31, source_url: u, revenue: 1600, net_income: 50}
interim:
  - {period_end: 2025-06-30, months: 6, source_url: u, revenue: 1500, net_income: 80, cash: 600}
  - {period_end: 2024-06-30, months: 6, source_url: u, revenue: 900, net_income: 40}
""")
    return ManualProvider(tmp_path).fetch(make_company())


def with_typed_halves(store: Store, tmp_path: Path) -> Store:
    store.replace_facts("acme", [*acme_facts(), *typed_halves(tmp_path)])
    return store


def test_typed_half_years_make_the_figures_trailing(listed: Store, tmp_path: Path) -> None:
    row = trailing(with_typed_halves(listed, tmp_path), "acme")
    assert (row["basis"], row["period_end"], row["revenue"], row["net_income"]) == (
        "ttm", date(2025, 6, 30), 2.6e9, 1.4e8,
    )  # fmt: skip


def test_the_balance_sheet_comes_from_the_typed_interim_period(
    listed: Store, tmp_path: Path
) -> None:
    store = with_typed_halves(listed, tmp_path)
    assert one(store, "SELECT cash FROM fin_ttm WHERE slug = 'acme'") == (6e8,)


def test_typed_interim_figures_never_enter_the_annual_figures(
    listed: Store, tmp_path: Path
) -> None:
    store = with_typed_halves(listed, tmp_path)
    assert store.query(
        "SELECT period_end, revenue, cash FROM fin_annual WHERE slug = 'acme' ORDER BY period_end"
    ) == [
        {"period_end": date(2023, 12, 31), "revenue": 1.6e9, "cash": None},
        {"period_end": date(2024, 12, 31), "revenue": 2e9, "cash": 5e8},
    ]


def test_typed_interim_figures_outrank_a_sources_quarters(listed: Store, tmp_path: Path) -> None:
    store = with_typed_halves(listed, tmp_path)
    store.replace_statement_figures("acme", statements(ACME))
    row = trailing(store, "acme")
    assert (row["revenue"], row["ttm_source"]) == (2.6e9, "filed")


def test_a_company_with_typed_interim_periods_is_left_to_them(
    listed: Store, settings: Settings, tmp_path: Path
) -> None:
    store = with_typed_halves(listed, tmp_path)
    assert statements_report(store, settings).skipped == {
        "acme": "its own interim figures (10-Qs or typed) give the trailing figures"
    }
