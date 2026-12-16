# SPDX-License-Identifier: Apache-2.0
"""Compact text results (plan: AI access, Token efficiency and Big data).

A result is a one-line header (data as of, filters), then tab-separated tables
with short column names: no nulls (an empty cell), amounts as plain decimals,
dates as YYYY-MM-DD. Hard caps: 50 rows by default (500 when asked) and 8,000
characters per result. A capped table ends with "showing 1-50 of 312 · cursor: …"
and a hint, and the cursor is tied to the filters it was made for.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any, Final

MAX_CHARS: Final = 8000
DEFAULT_ROWS: Final = 50
MAX_ROWS: Final = 500
CELL_MAX: Final = 80
# Room kept for footers and closing lines while rows are added.
_RESERVE: Final = 400
_ELLIPSIS: Final = "…"
MAX_CURSOR_DIGITS: Final = 7  # offsets up to 9,999,999


class ToolError(Exception):
    """A problem the model can fix (bad argument, nothing matched); the message says how."""


def cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return ""
    text = str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ")
    if len(text) > CELL_MAX:
        text = text[: CELL_MAX - 1] + _ELLIPSIS
    return text


def filter_key(args: Mapping[str, Any]) -> str:
    """A short fingerprint of the filters a cursor belongs to."""
    relevant = {k: v for k, v in args.items() if k not in ("cursor", "limit", "fields")}
    raw = json.dumps(relevant, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:8]


def encode_cursor(offset: int, args: Mapping[str, Any]) -> str:
    return f"{offset}~{filter_key(args)}"


def decode_cursor(args: Mapping[str, Any]) -> int:
    """The row offset a cursor argument asks for; 0 without one."""
    raw = args.get("cursor")
    if raw in (None, ""):
        return 0
    text = str(raw)
    offset_text, _, key = text.partition("~")
    if (
        not (0 < len(offset_text) <= MAX_CURSOR_DIGITS)
        or not offset_text.isascii()
        or not offset_text.isdigit()
        or key != filter_key(args)
    ):
        raise ToolError(
            "That cursor belongs to a different query: repeat the same filters with it, "
            "or leave the cursor out to start again."
        )
    return int(offset_text)


def row_limit(args: Mapping[str, Any]) -> int:
    raw = args.get("limit")
    if raw is None:
        return DEFAULT_ROWS
    if not isinstance(raw, int) or raw < 1:
        raise ToolError(f"limit must be a whole number from 1 to {MAX_ROWS}.")
    return min(raw, MAX_ROWS)


class Text:
    """Builds one result within the character cap."""

    def __init__(self, header: str) -> None:
        self.lines: list[str] = [cell_line(header)]
        self.size = len(self.lines[0]) + 1

    def line(self, text: str) -> None:
        self.lines.append(text)
        self.size += len(text) + 1

    def table(
        self,
        columns: Sequence[str],
        rows: Sequence[Sequence[Any]],
        *,
        total: int | None = None,
        at_least: bool = False,
        offset: int = 0,
        more: bool = False,
        cursor_args: Mapping[str, Any] | None = None,
        hint: str = "",
    ) -> int:
        """Add a table; returns how many rows fit. `total` is the full match count
        (None when unknown, then `more` says whether rows follow); `at_least` marks a
        count that stopped early: more than `total` rows match."""
        if not rows:
            self.line("(no rows)" if offset == 0 else "(no more rows)")
            return 0
        head = "\t".join(columns)
        self.line(head)
        budget = MAX_CHARS - _RESERVE
        shown = 0
        for r in rows:
            text = "\t".join(cell(v) for v in r)
            if shown and self.size + len(text) + 1 > budget:
                break
            self.line(text)
            shown += 1
        end = offset + shown
        remaining = (total - end) if total is not None else (1 if more or shown < len(rows) else 0)
        if remaining > 0:
            of = f" of {total}{'+' if at_least else ''}" if total is not None else ""
            footer = f"showing {offset + 1}-{end}{of}"
            if cursor_args is not None:
                footer += f" · cursor: {encode_cursor(end, cursor_args)}"
            if hint:
                footer += f" · {hint}"
            self.line(footer)
        return shown

    def render(self) -> str:
        text = "\n".join(self.lines)
        if len(text) > MAX_CHARS:  # a safety net; tables stop well before this
            text = text[: MAX_CHARS - 20].rsplit("\n", 1)[0] + "\n[result cut short]"
        return text


def cell_line(text: str) -> str:
    return text.replace("\r", " ").replace("\n", " ")
