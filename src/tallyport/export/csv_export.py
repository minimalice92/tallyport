# SPDX-License-Identifier: Apache-2.0
"""CSV export of a view (F10). Implements contracts.services.Exporter.

- Views only, through the read-only Reader (lane A), never a base table.
- Every column of the view, in its own order: amounts go out as the view's exact
  decimal text next to the integer minor units, never through a float (rule 11).
  Each row carries its own currency; nothing is added up, so currencies never mix.
- UTF-8 with a byte-order mark and CRLF line ends, which Excel and Google Sheets
  both open correctly.
- Text a spreadsheet would run as a formula (a bank description starting with =,
  +, -, @ or a control character) gets a leading apostrophe, so a CSV can't carry
  formulas in; numbers such as -12.34 are left alone.
- The date range applies to the view's date column (date, as_of_date, month,
  seen_at or created_at, first found); a view without one exports whole.
- The file is written to a fresh temporary file (mkstemp) in the destination
  folder and renamed, so a half-written CSV never sits at `dest` and an existing
  file of any other name is never overwritten.
"""

from __future__ import annotations

import csv
import datetime as dt
import os
import re
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Final

from tallyport.contracts.services import Reader

DATE_COLUMNS: Final = ("date", "as_of_date", "month", "seen_at", "created_at")
EXPORT_TIMEOUT_S: Final = 120.0
ENCODING: Final = "utf-8-sig"
_VIEW_NAME = re.compile(r"v_[a-z0-9_]+")
_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?")
_FORMULA_START: Final = ("=", "+", "-", "@", "\t", "\r", "\n")


class UnknownView(ValueError):
    """Not a view of this database (or not a public `v_*` view)."""


def suggested_name(view: str, start: dt.date | None, end: dt.date | None) -> str:
    parts = [view.removeprefix("v_")]
    if start or end:
        parts.append(
            f"{start.isoformat() if start else 'start'}_to_{end.isoformat() if end else 'now'}"
        )
    return "-".join(parts) + ".csv"


def cell(value: Any) -> str:
    """One CSV cell. Floats never reach here from a view; if one does, str() keeps
    what SQLite stored without rounding it again."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, bytes):
        return value.hex()
    text = str(value)
    if isinstance(value, str) and text.startswith(_FORMULA_START) and not _NUMBER.fullmatch(text):
        return "'" + text
    return text


def date_filter(column: str, start: dt.date | None, end: dt.date | None) -> tuple[str, list[str]]:
    """WHERE clause and parameters for the range on `column` (inclusive)."""
    if column == "month":
        expr, cut = f'"{column}"', 7
    elif column in ("seen_at", "created_at"):
        expr, cut = f'substr("{column}", 1, 10)', 10
    else:
        expr, cut = f'"{column}"', 10
    clauses: list[str] = []
    params: list[str] = []
    if start is not None:
        clauses.append(f"{expr} >= ?")
        params.append(start.isoformat()[:cut])
    if end is not None:
        clauses.append(f"{expr} <= ?")
        params.append(end.isoformat()[:cut])
    return " AND ".join(clauses), params


class CsvExporter:
    """Exporter over a Reader (contracts.services.Reader)."""

    def __init__(self, reader: Reader, *, timeout_s: float = EXPORT_TIMEOUT_S) -> None:
        self.reader = reader
        self.timeout_s = timeout_s

    def columns(self, view: str) -> list[str]:
        return [
            str(r["column_name"])
            for r in self.reader.describe(view)
            if r.get("kind") == "column" and r.get("column_name")
        ]

    def export_csv(self, view: str, start: dt.date | None, end: dt.date | None, dest: Path) -> int:
        """Write `view` (rows in the range) to `dest`; returns the number of rows."""
        if not _VIEW_NAME.fullmatch(view) or view not in self.reader.views():
            raise UnknownView(f"no view named {view!r}")
        if start is not None and end is not None and start > end:
            raise ValueError("the start date is after the end date")
        columns = self.columns(view)
        if any(c.endswith("_minor") for c in columns) and "currency" not in columns:
            raise ValueError(f"{view} has amounts without a currency column")
        date_col = next((c for c in DATE_COLUMNS if c in columns), None)

        sql = f'SELECT * FROM "{view}"'  # noqa: S608 (name checked against the database's views)
        params: list[str] = []
        if date_col is not None:
            where, params = date_filter(date_col, start, end)
            if where:
                sql += f" WHERE {where}"
            sql += f' ORDER BY "{date_col}"'
        rows = list(self.reader.query(sql, params, timeout_s=self.timeout_s))
        header = list(rows[0]) if rows else columns
        self._write(dest, header, rows)
        return len(rows)

    @staticmethod
    def _write(dest: Path, header: Sequence[str], rows: Iterable[dict[str, Any]]) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".export-", suffix=".tmp", dir=dest.parent)
        tmp = Path(name)
        try:
            with os.fdopen(fd, "w", encoding=ENCODING, newline="") as f:
                writer = csv.writer(f, lineterminator="\r\n")
                writer.writerow(header)
                for row in rows:
                    writer.writerow(cell(row.get(c)) for c in header)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(dest)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
