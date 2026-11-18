"""Oslo Børs announcements from NewsWeb's open API, by issuer ticker.

The list endpoint flags `overflow` when a window holds more messages than it returns, so the
period is asked for in 90-day windows and a window that overflows is split in two.
"""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from wl.http import post_bytes
from wl.models import Filing
from wl.sources.base import MissingIdentifierError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    import httpx

    from wl.config import Company

SOURCE = "newsweb"
MIC = "XOSL"
LIST_URL = "https://api3.oslo.oslobors.no/v1/newsreader/list"
MESSAGE_URL = "https://newsweb.oslobors.no/message/{id}"
WINDOW_DAYS = 90
PAUSE_S = 0.5


class _Category(BaseModel):
    category_en: str


class _Message(BaseModel):
    message_id: int = Field(alias="messageId")
    title: str
    category: list[_Category]
    published: datetime = Field(alias="publishedTime")


class _Data(BaseModel):
    messages: list[_Message]
    overflow: bool = False


class _List(BaseModel):
    data: _Data


def covers(company: Company) -> bool:
    return company.listing.mic == MIC


def windows(since: date, until: date) -> Iterator[tuple[date, date]]:
    """Split ``since``..``until`` into consecutive windows of at most WINDOW_DAYS days."""
    start = since
    while start <= until:
        end = min(start + timedelta(days=WINDOW_DAYS - 1), until)
        yield start, end
        start = end + timedelta(days=1)


def parse_messages(slug: str, raw: bytes) -> tuple[list[Filing], bool]:
    """Return the window's announcements and whether NewsWeb left some out (overflow)."""
    data = _List.model_validate_json(raw).data
    filings = [
        Filing(
            slug=slug, source=SOURCE, id=str(m.message_id), date=m.published.date(),
            form="; ".join(c.category_en for c in m.category), title=m.title.strip(),
            url=MESSAGE_URL.format(id=m.message_id),
        )
        for m in data.messages
    ]  # fmt: skip
    return filings, data.overflow


class NewswebProvider:
    """Announcements for Oslo-listed companies, from ``since`` to today."""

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
            msg = f"not listed on Oslo Børs ({MIC})"
            raise MissingIdentifierError(msg)
        today = datetime.now(UTC).date()
        unique = {
            filing.id: filing
            for start, end in windows(self._since, today)
            for filing in self._window(company, start, end)
        }
        return sorted(unique.values(), key=lambda f: f.date, reverse=True)

    def _window(self, company: Company, start: date, end: date) -> list[Filing]:
        self._pause(PAUSE_S)
        params = {
            "category": "", "issuer": company.listing.ticker, "fromDate": start.isoformat(),
            "toDate": end.isoformat(), "market": "", "messageTitle": "",
        }  # fmt: skip
        raw = post_bytes(self._client, LIST_URL, params)
        filings, overflow = parse_messages(company.slug, raw)
        if not overflow or start == end:
            return filings
        middle = start + (end - start) // 2
        return [
            *self._window(company, start, middle),
            *self._window(company, middle + timedelta(days=1), end),
        ]
