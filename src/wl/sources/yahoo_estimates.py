"""Analysts' estimates from Yahoo Finance, through yfinance: the consensus and past surprises.

For each company, the day's consensus for earnings per share and revenue (this and next
quarter, this and next fiscal year), and how each reported quarter's earnings per share
compared with the consensus before it. A snapshot is kept per fetch day, so
``marts.estimates`` works out a revision as our own difference between two days.
Unofficial and for personal use, like the Yahoo prices. Needs the ``yahoo`` extra.
It feeds ``marts.signals`` and the round's data brief, never the decision score.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from wl.models import Consensus, Estimate, Surprise
from wl.sources.base import MissingIdentifierError, ProviderError
from wl.sources.yahoo_figures import number

if TYPE_CHECKING:
    from collections.abc import Mapping

    from wl.config import Company
    from wl.models import EstimateMeasure, EstimatePeriod

SOURCE = "yahoo"
NO_ESTIMATES = "Yahoo has no estimates"

# a frame read as rows: {index label: {column: value}}
type Rows = Mapping[object, Mapping[object, object]]

_PERIODS: tuple[EstimatePeriod, ...] = ("0q", "+1q", "0y", "+1y")
# each measure's frame names its year-ago figure its own way
_YEAR_AGO: Mapping[EstimateMeasure, str] = {"eps": "yearAgoEps", "revenue": "yearAgoRevenue"}


class YahooEstimatesProvider:
    """The day's consensus and the reported quarters' surprises for a company's Yahoo symbol."""

    name = SOURCE

    def __init__(self, today: date) -> None:
        self._today = today

    def fetch(self, company: Company) -> list[Consensus]:
        try:
            import yfinance as yf  # noqa: PLC0415  (optional dependency)
            from yfinance.exceptions import YFException  # noqa: PLC0415
        except ImportError as exc:
            msg = "install the optional extra for estimates: uv sync --extra yahoo"
            raise MissingIdentifierError(msg) from exc

        symbol = company.listing.yahoo
        # yfinance is untyped: its pandas frames are read as Any and checked by parse_consensus
        ticker: Any = yf.Ticker(symbol)
        try:
            eps = _rows(ticker.earnings_estimate)
            revenue = _rows(ticker.revenue_estimate)
            history = _rows(ticker.earnings_history)
        except (YFException, OSError) as exc:  # OSError: its HTTP client's errors
            msg = f"Yahoo estimates for {symbol}: {exc}"
            raise ProviderError(msg) from exc
        return [parse_consensus(company.slug, self._today, eps, revenue, history)]


def parse_consensus(slug: str, as_of: date, eps: Rows, revenue: Rows, history: Rows) -> Consensus:
    """Turn yfinance's three frames, read as rows, into the day's consensus.

    A period without an average is left out, as is a quarter not reported yet. yfinance
    gives empty frames for a listing without estimates (a fund, an unknown symbol, a failed
    request): with neither estimates nor surprises the company is skipped, which loses
    nothing, as each day's snapshot is kept beside the earlier ones.
    """
    estimates = (*_estimates(slug, as_of, "eps", eps), *_estimates(slug, as_of, "revenue", revenue))
    surprises = tuple(_surprises(slug, history))
    if not estimates and not surprises:
        raise MissingIdentifierError(NO_ESTIMATES)
    return Consensus(slug=slug, estimates=estimates, surprises=surprises)


def _estimates(slug: str, as_of: date, measure: EstimateMeasure, rows: Rows) -> list[Estimate]:
    found: list[Estimate] = []
    for label, fields in rows.items():
        period, avg = _period(label), number(fields.get("avg"))
        if period is None or avg is None:
            continue
        analysts, ccy = number(fields.get("numberOfAnalysts")), fields.get("currency")
        found.append(
            Estimate(
                slug=slug, as_of=as_of, measure=measure, period=period, avg=avg,
                low=number(fields.get("low")), high=number(fields.get("high")),
                analysts=None if analysts is None else round(analysts),
                year_ago=number(fields.get(_YEAR_AGO[measure])),
                ccy=ccy if isinstance(ccy, str) else None, source=SOURCE,
            )
        )  # fmt: skip
    return found


def _surprises(slug: str, rows: Rows) -> list[Surprise]:
    found: list[Surprise] = []
    for label, fields in rows.items():
        period_end, actual = _quarter_end(label), number(fields.get("epsActual"))
        if actual is None:
            continue  # not reported yet
        fraction = number(fields.get("surprisePercent"))  # Yahoo's is a fraction
        found.append(
            Surprise(
                slug=slug, period_end=period_end, eps_actual=actual,
                eps_estimate=number(fields.get("epsEstimate")),
                surprise_pct=None if fraction is None else fraction * 100, source=SOURCE,
            )
        )  # fmt: skip
    return found


def _period(label: object) -> EstimatePeriod | None:
    """Return the period a row's label names; Yahoo may add others, which are not read."""
    return next((period for period in _PERIODS if label == period), None)


def _quarter_end(label: object) -> date:
    """Read the earnings history's label: the quarter's end, a pandas timestamp."""
    if isinstance(label, datetime):
        return label.date()
    if isinstance(label, date):
        return label
    msg = f"Yahoo's earnings history: {label!r} is not a date"
    raise ProviderError(msg)


def _rows(frame: Any) -> Rows:  # noqa: ANN401  (a pandas frame)
    """Read a frame as rows; yfinance gives an empty frame, or none, for a listing without."""
    if frame is None or frame.empty:
        return {}
    return frame.to_dict(orient="index")
