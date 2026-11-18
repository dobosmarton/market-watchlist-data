"""Shared HTTP client with retries for transient failures."""

from __future__ import annotations

import ssl
from typing import TYPE_CHECKING

import httpx
import truststore
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

if TYPE_CHECKING:
    from wl.settings import Settings

# Hosts other than the SEC's get the tool's name without a contact address, so the name and
# email the SEC asks for in `sec_user_agent` go to the SEC only. (A browser string would be
# blocked: filings.xbrl.org answers it with 403.)
TOOL_USER_AGENT = "watchlist-data (personal research)"


def make_client(
    settings: Settings, *, transport: httpx.BaseTransport | None = None
) -> httpx.Client:
    """Build the client every source shares; it trusts the certificates the OS trusts.

    The OS trust store (rather than certifi's bundle) is what lets BaFin's portal verify.
    """

    def identify(request: httpx.Request) -> None:
        request.headers["User-Agent"] = user_agent_for(request.url.host, settings.sec_user_agent)

    return httpx.Client(
        headers={"Accept-Encoding": "gzip, deflate"},
        timeout=settings.http_timeout_s,
        follow_redirects=True,
        transport=transport,
        verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
        event_hooks={"request": [identify]},
    )


def user_agent_for(host: str, sec_user_agent: str) -> str:
    """Give the SEC the configured name and email, and every other host the tool's name."""
    return sec_user_agent if host == "sec.gov" or host.endswith(".sec.gov") else TOOL_USER_AGENT


_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in _RETRY_STATUS
    return isinstance(exc, httpx.TransportError)


_retrying = retry(
    retry=retry_if_exception(_is_transient),
    stop=stop_after_attempt(4),
    wait=wait_exponential(multiplier=0.5, max=8),
    reraise=True,
)


@_retrying
def get_bytes(
    client: httpx.Client,
    url: str,
    params: dict[str, str] | None = None,
    *,
    headers: dict[str, str] | None = None,
) -> bytes:
    response = client.get(url, params=params, headers=headers)
    response.raise_for_status()
    return response.content


@_retrying
def post_bytes(
    client: httpx.Client,
    url: str,
    params: dict[str, str] | None = None,
    *,
    headers: dict[str, str] | None = None,
) -> bytes:
    response = client.post(url, params=params, headers=headers)
    response.raise_for_status()
    return response.content
