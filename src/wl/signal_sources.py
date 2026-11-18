"""Which source covers a company's filings and insider trades, from identifiers it already has.

The watchlist names a company's price and financials sources; these follow from its CIK,
ISIN and listing instead, so `watchlist.yaml` needs no extra fields.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from wl.sources import bafin, edgar, nasdaq_nordic, newsweb
from wl.sources.base import MissingIdentifierError

if TYPE_CHECKING:
    from wl.config import Company

UNCOVERED = "uncovered"
WITH_FILINGS = "with-filings"


def filings_source(company: Company) -> str:
    """SEC filings for registrants, otherwise the announcements of the company's exchange."""
    if company.cik is not None:
        return edgar.SOURCE
    if newsweb.covers(company):
        return newsweb.SOURCE
    if nasdaq_nordic.covers(company):
        return nasdaq_nordic.SOURCE
    return UNCOVERED


def insiders_source(company: Company) -> str:
    """Form 4s for SEC registrants, BaFin's register for German issuers.

    Oslo and Nasdaq Nordic insider notices arrive with the filings instead, without amounts.
    """
    if company.cik is not None:
        return edgar.SOURCE
    if bafin.covers(company):
        return bafin.SOURCE
    if newsweb.covers(company) or nasdaq_nordic.covers(company):
        return WITH_FILINGS
    return UNCOVERED


class Uncovered[T]:
    """Stands in for a source no free service offers yet for the company's listing."""

    def __init__(self, what: str) -> None:
        self._what = what

    def fetch(self, company: Company) -> list[T]:
        msg = f"no free {self._what} source for a {company.listing.mic} listing yet"
        raise MissingIdentifierError(msg)


class Skipped[T]:
    """Stands in for a job a company does not need, so the refresh report says why."""

    def __init__(self, reason: str) -> None:
        self._reason = reason

    def fetch(self, company: Company) -> list[T]:  # noqa: ARG002  (the Provider protocol's signature)
        raise MissingIdentifierError(self._reason)
