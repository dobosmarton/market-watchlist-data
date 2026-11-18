"""Company announcements from Nasdaq Nordic (Copenhagen, Stockholm, Helsinki, Iceland).

The news API filters on the issuer's exact, case-sensitive name and ignores its date filter.
The name comes from GLEIF (by LEI, or the ISIN's LEI) and is tried as registered and then in
title case, since GLEIF often stores names in capitals. Pages come newest first, so paging
stops once it passes the start date.
"""

from __future__ import annotations

import time
from datetime import date, datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from wl.http import get_bytes
from wl.models import Filing
from wl.sources.base import MissingIdentifierError
from wl.sources.gleif import legal_name, lei_for_isin

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx

    from wl.config import Company

SOURCE = "nasdaq"
URL = "https://api.news.eu.nasdaq.com/news/query.action"
MICS = frozenset({"XCSE", "XSTO", "XHEL", "XICE"})
PAGE = 100
MAX_PAGES = 10
PAUSE_S = 0.5


class _Item(BaseModel):
    disclosure_id: int = Field(alias="disclosureId")
    headline: str
    category: str = Field(default="", alias="cnsCategory")
    published: datetime
    url: str = Field(alias="messageUrl")


class _Results(BaseModel):
    item: list[_Item] = Field(default_factory=list[_Item])


class _Response(BaseModel):
    results: _Results


def covers(company: Company) -> bool:
    return company.listing.mic in MICS


def parse_news(slug: str, raw: bytes) -> list[Filing]:
    return [
        Filing(
            slug=slug, source=SOURCE, id=str(i.disclosure_id), date=i.published.date(),
            form=i.category, title=i.headline.strip(), url=i.url,
        )
        for i in _Response.model_validate_json(raw).results.item
    ]  # fmt: skip


class NasdaqNordicProvider:
    """Announcements for companies listed on a Nasdaq Nordic market, from ``since`` on."""

    name = SOURCE

    def __init__(
        self,
        client: httpx.Client,
        since: date,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client, self._since, self._pause = client, since, pause

    def fetch(self, company: Company) -> list[Filing]:
        if not covers(company):
            msg = "not listed on a Nasdaq Nordic market"
            raise MissingIdentifierError(msg)
        name = legal_name(self._client, self._lei(company))
        spellings = dict.fromkeys((name, name.title()))  # as registered, then title case, once each
        for spelling in spellings:
            found = self._announcements_since(company.slug, spelling)
            if found:
                return found
        return []

    def _lei(self, company: Company) -> str:
        lei = company.lei
        if lei is None and company.isin is not None:
            lei = lei_for_isin(self._client, company.isin)
        if lei is None:
            msg = "no LEI in watchlist.yaml, and GLEIF has none for its ISIN"
            raise MissingIdentifierError(msg)
        return lei

    def _announcements_since(self, slug: str, name: str) -> list[Filing]:
        found: list[Filing] = []
        for page in range(MAX_PAGES):
            self._pause(PAUSE_S)
            raw = get_bytes(self._client, URL, self._params(name, page))
            batch = parse_news(slug, raw)
            found += [f for f in batch if f.date >= self._since]
            last_page = len(batch) < PAGE
            if last_page or batch[-1].date < self._since:
                break
        return found

    def _params(self, name: str, page: int) -> dict[str, str]:
        return {
            "type": "json", "showCnsSpecific": "true", "showCompany": "true",
            "countResults": "false", "company": name,
            "globalGroup": "exchangeNotice", "globalName": "NordicAllMarkets",
            "displayLanguage": "en", "language": "en", "timeZone": "CET",
            "dateMask": "yyyy-MM-dd HH:mm:ss", "limit": str(PAGE), "start": str(page * PAGE),
            "dir": "DESC",
        }  # fmt: skip
