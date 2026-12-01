"""A company's quarterly and fiscal-year income statements from Yahoo: revenue, profit, D&A.

They give trailing twelve months to companies that file no quarterly reports in a form we
read (ESEF and 20-F filers). Yahoo's figures are unofficial and its line definitions differ
from the reports', so the fiscal years are fetched too: ``marts.interim_ttm`` trusts a line's
quarters only where Yahoo's fiscal year agrees with the filed one.
Unofficial and for personal use, like the Yahoo prices. Needs the ``yahoo`` extra.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from wl.models import StatementConcept, StatementFigure
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.yahoo_figures import currency, number

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from datetime import date

    from wl.config import Company

SOURCE = "yahoo"

type Line = Literal[
    "Total Revenue",
    "Total Operating Income As Reported",
    "Operating Income",
    "Net Income",
    "Reconciled Depreciation",
    "Depreciation And Amortization In Income Statement",
]
type Months = Literal[3, 12]

# Yahoo's lines and the concept each gives; operating income and depreciation have two
# candidates each, and marts.interim_ttm keeps the one that agrees with the report
_CONCEPT_OF: Mapping[Line, StatementConcept] = {
    "Total Revenue": "revenue",
    "Total Operating Income As Reported": "op_income",
    "Operating Income": "op_income",
    "Net Income": "net_income",
    "Reconciled Depreciation": "dna",
    "Depreciation And Amortization In Income Statement": "dna",
}


@dataclass(frozen=True, slots=True)
class Amount:
    """One line's value for one period, as a statement gives it."""

    line: Line
    period_end: date
    value: float


@dataclass(frozen=True, slots=True)
class Statements:
    """What one Yahoo request returns: the quarters' and fiscal years' amounts, the currency."""

    quarters: list[Amount]
    years: list[Amount]
    ccy: str | None


class YahooStatementsProvider:
    """Quarterly and fiscal-year income statements for a company's Yahoo symbol."""

    name = SOURCE

    def fetch(self, company: Company) -> list[StatementFigure]:
        symbol = company.listing.yahoo
        found = _fetch_statements(symbol)
        if found.years and not found.quarters:
            msg = (
                f"Yahoo has no quarterly statements for {symbol}: "
                f"type them in financials/{company.slug}.yaml"
            )
            raise MissingIdentifierError(msg)
        if not found.quarters or not found.years or found.ccy is None:
            msg = f"Yahoo gives no full statements for {symbol} (a failed request: try again)"
            raise ProviderError(msg)  # writing a part would replace the rows stored before
        return parse_statements(company.slug, found.ccy, found.quarters, found.years)


def parse_statements(
    slug: str, ccy: str, quarters: Iterable[Amount], years: Iterable[Amount]
) -> list[StatementFigure]:
    """Turn the amounts into figures in our concepts, the quarters first."""
    return [*_figures(slug, ccy, 3, quarters), *_figures(slug, ccy, 12, years)]


def _figures(
    slug: str, ccy: str, months: Months, amounts: Iterable[Amount]
) -> list[StatementFigure]:
    return [
        StatementFigure(
            slug=slug, concept=_CONCEPT_OF[amount.line], tag=amount.line, months=months,
            period_end=amount.period_end, value=amount.value, ccy=ccy, source=SOURCE,
        )
        for amount in amounts
    ]  # fmt: skip


def _fetch_statements(symbol: str) -> Statements:
    """Fetch a symbol's quarterly and fiscal-year income statements and its reporting currency."""
    try:
        import yfinance as yf  # noqa: PLC0415  (optional dependency)
        from yfinance.exceptions import YFException  # noqa: PLC0415
    except ImportError as exc:
        msg = "install the optional extra for statements: uv sync --extra yahoo"
        raise MissingIdentifierError(msg) from exc

    # yfinance is untyped; its pandas frames are read as Any and validated into amounts
    ticker: Any = yf.Ticker(symbol)
    try:
        quarterly: Any = ticker.quarterly_income_stmt
        annual: Any = ticker.income_stmt
        info: object = ticker.info
    except (YFException, OSError) as exc:  # OSError: its HTTP client's errors
        msg = f"Yahoo statements for {symbol}: {exc}"
        raise ProviderError(msg) from exc

    return Statements(
        quarters=_amounts(quarterly),
        years=_amounts(annual),
        ccy=currency(info, "financialCurrency"),
    )


def _amounts(frame: Any) -> list[Amount]:  # noqa: ANN401  (a pandas frame)
    """Read the frame's lines we use; a value Yahoo lacks (NaN) is none."""
    cells: Iterable[tuple[Line, date, float | None]] = (
        (line, stamp.date(), number(value))
        for line in _CONCEPT_OF
        if line in frame.index
        for stamp, value in frame.loc[line].items()
    )
    # keyed by line and period: a period Yahoo gives twice counts once
    known: dict[tuple[Line, date], float] = {
        (line, day): value for line, day, value in cells if value is not None
    }
    return [Amount(line=line, period_end=day, value=value) for (line, day), value in known.items()]
