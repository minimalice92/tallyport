# SPDX-License-Identifier: Apache-2.0
"""The `query`, `describe` and `views` commands (F19, F20), for the console CLI.

    query "SELECT ... FROM v_spending" [--format tsv|csv|json] [--max-rows N] [--timeout S]
    describe [NAME]       a view's or table's catalog entry and columns; no NAME lists views
    views                 view names, one per line

Lane I's console executable dispatches its `query`, `describe` and `views`
subcommands to `main`. Output goes to `out`; errors go to `err` as one line that
never holds data or key material.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any, Final, TextIO

from tallyport.reader import ReaderError, SqlReader

EXIT_OK: Final = 0
EXIT_QUERY: Final = 2  # refused, failed or timed out
EXIT_NEEDS_APP: Final = 3  # the database or its key can't be opened: open the app
EXIT_USAGE: Final = 64

ReaderFactory = Callable[[], SqlReader]


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.hex()
    return str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ")


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    raise TypeError(type(value).__name__)


def write_rows(rows: Sequence[dict[str, Any]], fmt: str, out: TextIO) -> None:
    if fmt == "json":
        out.write(json.dumps(list(rows), default=_json_default, ensure_ascii=False) + "\n")
        return
    names = list(rows[0]) if rows else []
    if fmt == "csv":
        w = csv.writer(out, lineterminator="\n")
        w.writerow(names)
        w.writerows([["" if r[n] is None else r[n] for n in names] for r in rows])
        return
    if names:
        out.write("\t".join(names) + "\n")
    for r in rows:
        out.write("\t".join(_cell(r[n]) for n in names) + "\n")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="query", description="Read the synced data (read-only).")
    sub = ap.add_subparsers(dest="command", required=True)
    q = sub.add_parser("query", help="run read-only SQL over the views")
    q.add_argument("sql")
    q.add_argument("--format", choices=("tsv", "csv", "json"), default="tsv")
    q.add_argument("--max-rows", type=int, default=None)
    q.add_argument("--timeout", type=float, default=30.0, help="seconds (default 30)")
    d = sub.add_parser("describe", help="what a view or table and its columns mean")
    d.add_argument("name", nargs="?")
    sub.add_parser("views", help="list the views")
    return ap


def main(
    argv: Sequence[str] | None,
    reader_factory: ReaderFactory,
    *,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as ex:
        return EXIT_OK if ex.code == 0 else EXIT_USAGE
    try:
        reader = reader_factory()
    except Exception as ex:  # key missing, vault unreadable, wrong key, no database
        err.write(f"cannot open the data ({type(ex).__name__}): open the app first\n")
        return EXIT_NEEDS_APP
    try:
        if args.command == "views":
            for name in reader.views():
                out.write(name + "\n")
        elif args.command == "describe":
            if args.name is None:
                rows = [
                    {"view": v, "description": (reader.describe(v) or [{}])[0].get("description")}
                    for v in reader.views()
                ]
                write_rows(rows, "tsv", out)
            else:
                entries = reader.describe(args.name)
                if not entries:
                    err.write(f"no catalog entry for {args.name}\n")
                    return EXIT_QUERY
                cols = ("column_name", "data_type", "description", "unit", "sign_convention")
                write_rows([{c: e[c] for c in cols} for e in entries], "tsv", out)
        else:
            if args.max_rows is not None and args.max_rows < 1:
                err.write("--max-rows must be at least 1\n")
                return EXIT_USAGE
            rows = list(reader.query(args.sql, timeout_s=args.timeout, max_rows=args.max_rows))
            write_rows(rows, args.format, out)
    except ReaderError as ex:
        err.write(f"{ex}\n")
        return EXIT_QUERY
    finally:
        reader.close()
    return EXIT_OK
