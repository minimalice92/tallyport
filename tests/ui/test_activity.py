# SPDX-License-Identifier: Apache-2.0
"""Activity tab rows and filters (F9) and Export diagnostics (F28)."""

from __future__ import annotations

import datetime as dt
import re
import zipfile
from pathlib import Path

from tallyport.storage import migrations
from tallyport.ui import activity, diagnostics
from tallyport.ui.activity import ResultFilter
from tallyport.ui.data import NoticeRow, RunItemRow, RunRow, TrayData

from .conftest import FIXTURE_NOW


def test_rows_from_fixture(data: TrayData) -> None:
    status = data.status()
    rows = activity.load_rows(data, status, FIXTURE_NOW)
    assert rows
    whens = [r.when for r in rows if r.when]
    assert whens == sorted(whens, reverse=True)  # newest first
    problems = activity.filter_rows(rows, result=ResultFilter.PROBLEMS)
    assert problems and all(r.problem for r in problems)
    hound = next(r for r in problems if r.connection_id == "item_houndstooth")
    assert "log in again" in hound.text
    assert hound.details == "Error code: ITEM_LOGIN_REQUIRED\nRequest ID: req_fixture_1"
    assert hound.message() is not None
    notices = activity.filter_rows(rows, result=ResultFilter.NOTICES)
    texts = [n.text for n in notices]
    assert "A recurring charge changed: StreamFlix" in texts
    assert any(t.startswith("Plaid added new data fields") for t in texts)
    tartan = activity.filter_rows(rows, "item_tartan")
    assert tartan and {r.connection_id for r in tartan} == {"item_tartan"}
    assert activity.filter_rows(rows, "item_tartan", ResultFilter.ALL)[0].details == ""
    banks = activity.bank_choices(status)
    assert banks[0] == ("", "All banks") and ("item_tartan", "Family login") in banks
    assert [f for f, _ in activity.result_choices()] == list(ResultFilter)


def test_run_rows_text() -> None:
    now = dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC)
    skipped = RunRow(9, "schedule", now, now, "skipped", None, False)
    [row] = activity.run_rows(skipped, [], {}, now)
    assert row.text.startswith("Scheduled sync: skipped") and not row.problem
    odd = RunRow(10, "brand-new", now, None, "weird", None, False)
    assert activity.run_rows(odd, [], {}, now)[0].text == "Sync"
    ok = RunItemRow(11, "i1", "ok", 3, 1, 0, None, None)
    [r] = activity.run_rows(
        RunRow(11, "manual", now, now, "ok", None, False), [ok], {"i1": "B"}, now
    )
    assert r.text == "Sync now: 3 new, 1 changed, 0 removed" and r.bank == "B"
    assert activity.trigger_text("catch-up") == "Catch-up sync"


def test_notice_rows() -> None:
    now = dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC)
    n = NoticeRow(
        1, now, "account_closed", "i1", "k", "notice.account_closed", {"account": "Card"}, False
    )
    assert activity.notice_row(n, {}, now).text.startswith("Card was closed")
    unknown = NoticeRow(2, now, "info", "i1", None, "notice.future_kind", {}, False)
    assert activity.notice_row(unknown, {"i1": "Tartan"}, now).text == "Tartan"
    clash = NoticeRow(3, now, "info", None, None, "notice.info", {"bank": "From args"}, False)
    assert activity.notice_row(clash, {}, now).text == "From args"


class Scrub:
    def scrub(self, text: str) -> str:
        return re.sub(r"access-sandbox-[\w-]+", "[REDACTED]", text)


def test_diagnostics_zip(tmp_path: Path, data: TrayData) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "tray.log").write_text("token access-sandbox-1234-abcd used\n", encoding="utf-8")
    path = diagnostics.export(
        tmp_path / "out",
        conn=data.conn,
        log_dir=logs,
        versions={"app": "0.0.0"},
        scrubber=Scrub(),
        now=FIXTURE_NOW,
    )
    assert path.name.startswith("diagnostics-") and path.suffix == ".zip"
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        assert {"sync_log.csv", "plaid_calls.csv", "new_fields.csv", "versions.txt"} <= names
        assert "access-sandbox" not in z.read("logs/tray.log").decode()
        sync_log = z.read("sync_log.csv").decode()
        assert "ITEM_LOGIN_REQUIRED" in sync_log and "req_fixture_1" in sync_log
        assert "amount" not in sync_log and "mask" not in sync_log
        assert f"schema_version: {migrations.LATEST}" in z.read("versions.txt").decode()
        assert "fixture_new_field" in z.read("new_fields.csv").decode()


def test_diagnostics_without_scrubber_or_db(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "tray.log").write_text("secret", encoding="utf-8")
    path = diagnostics.export(
        tmp_path / "x.zip", conn=None, log_dir=logs, versions={}, scrubber=None
    )
    with zipfile.ZipFile(path) as z:
        assert z.namelist() == ["versions.txt"]
        assert "left out" in z.read("versions.txt").decode()


def test_diagnostics_survive_a_broken_db(tmp_path: Path) -> None:
    class Broken:
        def execute(self, sql: str, params: object = ()) -> object:
            raise RuntimeError("locked")

    path = diagnostics.export(
        tmp_path, conn=Broken(), log_dir=tmp_path / "none", versions={}, scrubber=Scrub()
    )
    with zipfile.ZipFile(path) as z:
        assert z.read("sync_log.csv").decode().startswith("run_id,")
