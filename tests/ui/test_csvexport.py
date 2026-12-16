# SPDX-License-Identifier: Apache-2.0
"""Export to CSV (F10) through lane F's exporter and a read-only reader."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from tallyport.ui import csvexport as ce

from .conftest import MemorySettings


def test_view_names() -> None:
    choices = ce.view_choices(["v_status", "v_transactions", "v_new_thing", "accounts"])
    assert choices[0] == ("v_transactions", "Transactions")
    assert ("v_new_thing", "v_new_thing") in choices  # unknown view: its own name
    assert all(v.startswith("v_") for v, _l in choices)


def test_defaults_and_names(tmp_path: Path) -> None:
    s = MemorySettings({"export.default_range_days": 30})
    start, end = ce.default_range(s, dt.date(2026, 6, 30))
    assert (end - start).days == 30
    assert ce.default_folder(MemorySettings(), tmp_path) == tmp_path / "Documents"
    assert ce.default_folder(MemorySettings({"export.folder": str(tmp_path)})) == tmp_path
    assert ce.suggested_name("v_transactions", None, None) == "transactions.csv"
    assert (
        ce.suggested_name("v_spending", dt.date(2026, 1, 1), None)
        == "spending-2026-01-01_to_now.csv"
    )


def test_request_problems(tmp_path: Path) -> None:
    ok = ce.ExportRequest("v_transactions", None, None, tmp_path / "a.csv")
    assert ok.problems() == []
    bad = ce.ExportRequest("v_transactions", dt.date(2026, 2, 1), dt.date(2026, 1, 1), Path("."))
    assert len(bad.problems()) == 2


def test_export_with_lane_f(fixture_conn: Any, tmp_path: Path) -> None:
    from tallyport.export import CsvExporter
    from tallyport.reader import SqlReader

    closed: list[bool] = []

    class Reader(SqlReader):
        def close(self) -> None:  # the session fixture's connection stays open
            closed.append(True)

    exp = ce.Exporter(lambda: Reader(fixture_conn), CsvExporter)
    assert "v_transactions" in exp.views()
    dest = tmp_path / "t.csv"
    msg = exp.run(ce.ExportRequest("v_transactions", None, None, dest))
    assert not msg.is_error and dest.exists() and str(dest) in msg.text
    assert closed  # the reader is closed after each use
    bad = exp.run(ce.ExportRequest("v_nope", None, None, tmp_path / "x.csv"))
    assert bad.is_error and bad.error_code == "EXPORT_UnknownView"
    early = exp.run(
        ce.ExportRequest("v_transactions", dt.date(2026, 2, 1), dt.date(2026, 1, 1), dest)
    )
    assert not early.is_error and "after" in early.text

    def cannot_open() -> Any:
        raise FileNotFoundError("db")

    none = ce.Exporter(cannot_open, CsvExporter).run(
        ce.ExportRequest("v_transactions", None, None, dest)
    )
    assert none.error_code == "EXPORT_FileNotFoundError"
