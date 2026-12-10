"""Edit ``trades.yaml`` in place: file trades at their place by date, or take one out by id.

Like the watchlist, the file is edited as text so comments and layout survive, and every
edit is checked by loading the new text and comparing it with the intended list before
anything is written; the previous version is kept as ``trades.yaml.bak``.
"""

from __future__ import annotations

import re
import textwrap
from bisect import bisect_right
from typing import TYPE_CHECKING

import yaml

from wl.sources.trades import TradeEntry, parse_entries

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_HEADER = "# Our own share trades, oldest first (see trades.example.yaml).\ntrades:\n"
_ITEM = re.compile(r"^  - ")  # a trade starts a list item at this indent
_ID = re.compile(r"^  - id:\s*(.+?)\s*(#.*)?$")
_FILLER = re.compile(r"^\s*(#.*)?$")  # blank and comment lines
# the order of a trade's fields in the file; `remove` finds a trade by its leading id
_FIELD_ORDER = ("id", "slug", "date", "side", "shares", "price", "fee", "eur_rate", "note")


class TradesEditError(ValueError):
    """The edit would make the trades file invalid, or its layout is not one we can edit."""


def read(path: Path) -> tuple[TradeEntry, ...]:
    """Return the trades in the file as it stands; none when there is no file yet."""
    return _load(path.read_text(encoding="utf-8")) if path.exists() else ()


def merge(listed: Sequence[TradeEntry], new: Sequence[TradeEntry]) -> tuple[TradeEntry, ...]:
    """Place each new trade after the last trade dated on or before it, in the order given.

    So trades of one day keep the order they were listed or given in, and the list stays
    oldest first.
    """
    merged = list(listed)
    for entry in new:
        merged.insert(_place(merged, entry), entry)
    return tuple(merged)


def add(path: Path, new: Sequence[TradeEntry]) -> str | None:
    """File trades at their place by date, creating the file; return the old text (or None).

    A trade later than every listed one goes at the end of the file; any other goes after
    the trade before it, ahead of the comments and blank lines that lead to the next one.
    """
    old = path.read_text(encoding="utf-8") if path.exists() else None
    text = _HEADER if old is None else old
    if not text.endswith("\n"):
        text += "\n"
    listed = _load(text)
    if yaml.safe_load(text) is None:  # comments only: the list itself is still to start
        text += "trades:\n"
    current = list(listed)
    for entry in new:
        at = _place(current, entry)
        if at == len(current):
            text += render(entry)
        else:
            lines = text.splitlines(keepends=True)
            line = (
                _start_of(lines, current[0].id)
                if at == 0
                else _end_of(lines, _start_of(lines, current[at - 1].id))
            )
            lines.insert(line, render(entry))
            text = "".join(lines)
        current.insert(at, entry)
    _write(path, old, text, current)
    return old


def _place(listed: Sequence[TradeEntry], entry: TradeEntry) -> int:
    return bisect_right(listed, entry.date, key=lambda listed_entry: listed_entry.date)


def remove(path: Path, trade_id: str) -> str:
    """Take the trade with this id out of the file; return the old text."""
    if not path.exists():
        msg = f"{path} not found, so there is no trade {trade_id!r}"
        raise TradesEditError(msg)
    old = path.read_text(encoding="utf-8")
    entries = _load(old)
    if trade_id not in {entry.id for entry in entries}:
        msg = f"no trade with id {trade_id!r}; known: {', '.join(e.id for e in entries) or 'none'}"
        raise TradesEditError(msg)
    lines = old.splitlines(keepends=True)
    start = _start_of(lines, trade_id)
    del lines[start : _end_of(lines, start)]
    _write(path, old, "".join(lines), tuple(entry for entry in entries if entry.id != trade_id))
    return old


def restore(path: Path, previous: str | None) -> None:
    """Put the file back as it was before an edit (gone again if the edit created it)."""
    if previous is None:
        path.unlink(missing_ok=True)
    else:
        _replace_file(path, previous)


def render(entry: TradeEntry) -> str:
    """Write the entry as a list item in the file's layout, leaving out unset fields."""
    given = entry.model_dump(mode="json", exclude_defaults=True)
    fields = {name: given[name] for name in _FIELD_ORDER if name in given}
    item = yaml.safe_dump([fields], sort_keys=False, allow_unicode=True, default_flow_style=False)
    return textwrap.indent(item, "  ")


def _start_of(lines: list[str], trade_id: str) -> int:
    for number, line in enumerate(lines):
        found = _ID.match(line)
        if found and yaml.safe_load(found.group(1)) == trade_id:
            return number
    msg = f"cannot find where trade {trade_id!r} starts; each trade must begin with '  - id:'"
    raise TradesEditError(msg)


def _end_of(lines: list[str], start: int) -> int:
    """Find one past the last line of the trade starting at `start`, keeping what follows it.

    The trade runs while lines stay indented and no next item begins; blank and comment lines
    at its end belong to whatever comes next.
    """
    end = start + 1
    while end < len(lines) and lines[end].startswith(" ") and not _ITEM.match(lines[end]):
        end += 1
    while end > start + 1 and _FILLER.match(lines[end - 1]):
        end -= 1
    return end


def _load(text: str) -> tuple[TradeEntry, ...]:
    try:
        return parse_entries(text)
    except ValueError as exc:  # pydantic's ValidationError is one too
        raise TradesEditError(str(exc)) from exc


def _write(path: Path, old: str | None, new: str, expected: Sequence[TradeEntry]) -> None:
    """Check the edited text against the intended list, then keep a backup and write it."""
    if _load(new) != tuple(expected):
        msg = "the edit did not come out as intended; the trades file layout may be unusual"
        raise TradesEditError(msg)
    if old is not None:
        path.with_name(f"{path.name}.bak").write_text(old, encoding="utf-8")
    _replace_file(path, new)


def _replace_file(path: Path, text: str) -> None:
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)
