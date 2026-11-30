"""Aggregated industry averages by region, from Aswath Damodaran's datasets (NYU Stern).

https://pages.stern.nyu.edu/~adamodar/ publishes, each January, valuation multiples for
about 95 industries, for the US and for Europe, Japan, the emerging markets and the world.
They are a broad second benchmark beside an industry's own, narrower peer group. Credit:
Aswath Damodaran, Stern School of Business, New York University. Needs the ``benchmarks``
extra (xlrd, for the regional ``.xls`` files).
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING

from wl.http import get_bytes
from wl.models import IndustryBenchmark
from wl.sources.base import MissingIdentifierError, ProviderError

if TYPE_CHECKING:
    from collections.abc import Sequence

    import httpx

SOURCE = "damodaran"
BASE_URL = "https://pages.stern.nyu.edu/~adamodar/pc/datasets"

# how each region's files are named: vebitda<suffix>.xls, pe<suffix>.xls, ps<suffix>.xls
_SUFFIX = {
    "US": "", "Europe": "Europe", "Japan": "Japan", "Global": "Global", "Emerging": "emerg",
    "Rest": "Rest", "China": "China", "India": "India",
}  # fmt: skip
REGIONS = tuple(_SUFFIX)

_SHEET = "Industry Averages"
_HEADER = "Industry Name"
_UPDATED = "Date updated"
_FIRMS = "Number of firms"
_EV_EBITDA = "EV/EBITDA"  # the first of two such columns: firms with positive EBITDA
_PE = "Aggregate Mkt Cap/ Trailing Net Income (only money making firms)"
_EV_SALES = "EV/Sales"
_EXCEL_EPOCH = date(1899, 12, 30)  # day 0 of Excel's date serial numbers

type Sheet = Sequence[Sequence[object]]


def fetch_benchmarks(client: httpx.Client, region: str) -> list[IndustryBenchmark]:
    """Download a region's three files and merge them into one row per industry."""
    if region not in _SUFFIX:
        msg = f"unknown benchmark region {region!r}; known: {', '.join(REGIONS)}"
        raise ProviderError(msg)

    multiples, earnings, sales = (
        _rows(get_bytes(client, f"{BASE_URL}/{name}")) for name in _file_names(region)
    )
    return merge(region, multiples, earnings, sales)


def merge(region: str, multiples: Sheet, earnings: Sheet, sales: Sheet) -> list[IndustryBenchmark]:
    """Combine the EV/EBITDA, P/E and revenue-multiple sheets, keyed by industry name."""
    as_of = _updated(multiples)
    ev_ebitda = column(multiples, _EV_EBITDA)
    firms = column(multiples, _FIRMS)
    pe = column(earnings, _PE)
    ev_sales = column(sales, _EV_SALES)

    return [
        IndustryBenchmark(
            source=SOURCE, region=region, industry=industry, as_of=as_of,
            firms=int(firms.get(industry) or 0), ev_ebitda=value, pe=pe.get(industry),
            ev_sales=ev_sales.get(industry),
        )
        for industry, value in ev_ebitda.items()
    ]  # fmt: skip


def column(sheet: Sheet, heading: str) -> dict[str, float | None]:
    """Read one column by its heading: industry name to value (None for "NA")."""
    at = _header_row(sheet)
    headings = [_squashed(cell) for cell in sheet[at]]
    if _squashed(heading) not in headings:
        msg = f"no '{heading}' column in the benchmark sheet"
        raise ProviderError(msg)

    index = headings.index(_squashed(heading))
    return {
        str(row[0]).strip(): _number(row[index])
        for row in sheet[at + 1 :]
        if row and str(row[0]).strip()
    }


def _file_names(region: str) -> tuple[str, str, str]:
    suffix = _SUFFIX[region]
    if not suffix:  # the US files carry "data" in two of their names
        return ("vebitda.xls", "pedata.xls", "psdata.xls")
    return (f"vebitda{suffix}.xls", f"pe{suffix}.xls", f"ps{suffix}.xls")


def _header_row(sheet: Sheet) -> int:
    for number, row in enumerate(sheet):
        if row and str(row[0]).strip() == _HEADER:
            return number
    msg = f"no '{_HEADER}' row in the benchmark sheet"
    raise ProviderError(msg)


def _squashed(text: object) -> str:
    """Collapse whitespace: a heading may wrap inside its cell."""
    return " ".join(str(text).split())


def _updated(sheet: Sheet) -> date:
    """Read the sheet's "Date updated" cell, an Excel serial number."""
    for row in sheet:
        if row and str(row[0]).strip().startswith(_UPDATED) and isinstance(row[1], float):
            return _EXCEL_EPOCH + timedelta(days=int(row[1]))
    msg = f"no '{_UPDATED}' cell in the benchmark sheet"
    raise ProviderError(msg)


def _number(cell: object) -> float | None:
    return float(cell) if isinstance(cell, int | float) and not isinstance(cell, bool) else None


def _rows(content: bytes) -> list[list[object]]:
    """Return the cells of the workbook's industry sheet."""
    try:
        import xlrd  # noqa: PLC0415  (optional dependency)
        from xlrd.biffh import XLRDError  # noqa: PLC0415
    except ImportError as exc:
        msg = "install the optional extra for industry benchmarks: uv sync --extra benchmarks"
        raise MissingIdentifierError(msg) from exc

    try:
        sheet = xlrd.open_workbook(file_contents=content).sheet_by_name(_SHEET)
    except XLRDError as exc:
        msg = f"cannot read the benchmark workbook: {exc}"
        raise ProviderError(msg) from exc
    return [list(sheet.row_values(n)) for n in range(sheet.nrows)]
