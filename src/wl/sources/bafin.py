"""German directors' dealings (Art. 19 MAR) from BaFin's free database, as a CSV per ISIN.

Each row is one notified transaction: person, role, buy or sell, average price and the
aggregated volume in money. The share count is that volume divided by the price, so rows
without a price (share awards, other transactions at zero) are left out.
"""

from __future__ import annotations

import csv
import hashlib
import io
from datetime import date, datetime
from typing import TYPE_CHECKING, NamedTuple

from wl.http import get_bytes
from wl.models import InsiderTrade
from wl.sources.base import MissingIdentifierError, ProviderError

if TYPE_CHECKING:
    import httpx

    from wl.config import Company

SOURCE = "bafin"
URL = "https://portal.mvp.bafin.de/database/DealingsInfo/sucheForm.do"
# What the search form sends; the last two ask for its CSV export
_FORM = {
    "meldepflichtiger": "", "emittentButton": "Suche Emittent", "emittentAdresse": "",
    "zeitraumVon": "", "emittentName": "", "zeitraum": "0", "bafinIdentNr": "",
    "zeitraumBis": "", "d-4000784-e": "1", "6578706f7274": "1",
}  # fmt: skip

# Art des Geschäfts -> SEC-style transaction code, so signals treat both sources alike
CODES = {"Kauf": "P", "Verkauf": "S", "Schenkung": "G", "Zeichnung": "A"}
OTHER_CODE = "J"
SALE = "Verkauf"
SHARE = "Aktie"
ROLES = {
    "Vorstand": "Management board",
    "Aufsichtsrat": "Supervisory board",
    "in enger Beziehung": "Closely associated person",
}
INSTRUMENTS = {"Aktie": "Share", "Derivat": "Derivative", "Schuldtitel": "Debt instrument"}
_HEADER = "Meldepflichtiger"


class _Amount(NamedTuple):
    value: float
    ccy: str


def covers(company: Company) -> bool:
    """BaFin's register holds the dealings of issuers with a German ISIN."""
    return _german_isin(company) is not None


def _german_isin(company: Company) -> str | None:
    isin = company.isin
    return isin if isin is not None and isin.startswith("DE") else None


def search_url(isin: str) -> str:
    """Link the BaFin search page that lists an issuer's dealings, for people to follow."""
    return f"{URL}?emittentIsin={isin}&zeitraum=0&emittentButton=Suche+Emittent"


def parse_dealings(slug: str, isin: str, raw: bytes, since: date) -> list[InsiderTrade]:
    """Turn the CSV export into trades from ``since`` on; rows without a price are skipped."""
    text = raw.decode("utf-8-sig")
    if _HEADER not in text.partition("\n")[0]:
        msg = "BaFin did not return its dealings CSV"
        raise ProviderError(msg)
    trades: list[InsiderTrade] = []
    for row in csv.DictReader(io.StringIO(text), delimiter=";"):
        trade = _trade(slug, isin, row)
        if trade is not None and trade.trade_date >= since:
            trades.append(trade)
    return trades


def _trade(slug: str, isin: str, row: dict[str, str]) -> InsiderTrade | None:
    price = _amount(row["Durchschnittspreis"])
    volume = _amount(row["Aggregiertes Volumen"])
    if price is None or volume is None:
        return None
    kind = row["Art des Geschäfts"].strip()
    instrument = row["Art des Instruments"].strip()
    position = row["Position / Status"].strip()
    return InsiderTrade(
        slug=slug, source=SOURCE, id=_row_id(row), line=1,
        filed=_german_date(row["Mitteilungsdatum"]),
        trade_date=_german_date(row["Datum des Geschäfts"]),
        person=row["Meldepflichtiger"].strip(), role=ROLES.get(position, position),
        code=CODES.get(kind, OTHER_CODE), acquired=kind != SALE,
        shares=volume.value / price.value, price=price.value, ccy=price.ccy, owned_after=None,
        planned=False, derivative=instrument != SHARE, amendment=False,
        security=INSTRUMENTS.get(instrument, instrument), url=search_url(isin),
    )  # fmt: skip


def _row_id(row: dict[str, str]) -> str:
    """BaFin gives rows no id; the row's own content identifies it across runs."""
    return hashlib.sha256(";".join(row.values()).encode()).hexdigest()[:16]


def _amount(text: str) -> _Amount | None:
    """Read '1.050.000,00 EUR' as (1050000.0, 'EUR'); a blank or zero amount is None."""
    digits, _, ccy = text.strip().rpartition(" ")
    value = float(digits.replace(".", "").replace(",", ".")) if digits else 0.0
    return _Amount(value, ccy) if value else None


def _german_date(text: str) -> date:
    return datetime.strptime(text.strip(), "%d.%m.%Y").date()  # noqa: DTZ007  (a plain date)


class BafinProvider:
    """Directors' dealings for companies with a German ISIN."""

    name = SOURCE

    def __init__(self, client: httpx.Client, since: date) -> None:
        self._client, self._since = client, since

    def fetch(self, company: Company) -> list[InsiderTrade]:
        isin = _german_isin(company)
        if isin is None:
            msg = "no German ISIN in watchlist.yaml"
            raise MissingIdentifierError(msg)
        raw = get_bytes(self._client, URL, {**_FORM, "emittentIsin": isin})
        return parse_dealings(company.slug, isin, raw, self._since)
