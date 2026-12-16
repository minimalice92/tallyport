# SPDX-License-Identifier: Apache-2.0
"""Replace a connection (F38) and About (F36)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tallyport import branding
from tallyport.contracts.worker import WORKER_FORMAT_VERSION, AccountMatch, ExitCode
from tallyport.ui import about
from tallyport.ui import connections as c
from tallyport.ui.controller import TrayController
from tallyport.ui.data import TrayData


class Sink:
    def show(self, tray: object) -> None:
        pass


def test_replace_args() -> None:
    assert c.replace_args("old") == ["replace", "--old-item", "old"]
    args = c.replace_apply_args("old", "new", Path("m.json"))
    assert args[:5] == ["replace-apply", "--old-item", "old", "--new-item", "new"]
    assert args[-2:] == ["--matches-file", "m.json"]


def model(data: TrayData) -> c.ReplaceModel:
    old = data.accounts("item_tartan")
    assert len(old) >= 2
    matches = [
        AccountMatch(old[0].account_key, "n1", "Checking", "1111", 90),
        AccountMatch(old[1].account_key, "n2", "Savings", None, 60),
    ]
    return c.ReplaceModel.build("item_tartan", "item_new", old, matches)


def test_replace_model(data: TrayData, tmp_path: Path) -> None:
    m = model(data)
    assert m.choice_labels()[1:] == ["Checking ••1111", "Savings"]
    assert m.selection(m.rows[0]) == 1 and m.selection(m.rows[1]) == 2
    assert all(m.selection(r) == 0 for r in m.rows[2:])  # no suggestion: no match
    assert m.problems() == []
    m.choose(1, 1)  # both on Checking
    assert m.problems() and m.rows[0].old_label in m.problems()[0]
    m.choose(1, 0)
    assert m.rows[1].new_account_id is None and m.problems() == []
    m.choose(2, 99)
    assert m.rows[2].new_account_id is None
    path = m.write(tmp_path / "x" / "matches.json")
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["matches"][0] == {
        "old_account_key": m.rows[0].old_account_key,
        "new_account_id": "n1",
        "new_name": None,
        "new_mask": None,
        "score": 90,
    }
    assert len(doc["matches"]) == len(m.rows)


def test_replace_flow(services: Any, spawner: Any, data: TrayData) -> None:
    ctl = TrayController(services, Sink())
    opened: list[c.ReplaceModel] = []
    flow = c.ReplaceFlow(ctl, opened.append)
    assert flow.begin("item_tartan")
    assert (
        spawner.last.args[-4:-2] == ["--old-item", "item_tartan"] or "replace" in spawner.last.args
    )
    old = data.accounts("item_tartan")
    spawner.last.finish(
        ExitCode.OK,
        {
            "command": "replace",
            "exit_code": 0,
            "version": WORKER_FORMAT_VERSION,
            "item_id": "item_new",
            "account_matches": [
                {
                    "old_account_key": old[0].account_key,
                    "new_account_id": "n1",
                    "new_name": "A",
                    "score": 80,
                }
            ],
        },
    )
    services.worker.poll()
    assert len(opened) == 1 and opened[0].new_item == "item_new"
    m = opened[0]
    applied: list[Any] = []
    assert flow.apply(m, applied.append)
    args = spawner.last.args
    assert "replace-apply" in args
    matches_file = Path(args[args.index("--matches-file") + 1])
    assert matches_file.exists()
    spawner.last.finish(
        ExitCode.OK,
        {
            "command": "replace-apply",
            "exit_code": 0,
            "item_id": "item_new",
            "version": WORKER_FORMAT_VERSION,
        },
    )
    services.worker.poll()
    assert applied and not matches_file.exists()  # deleted after use

    # Link cancelled or failed: no dialog.
    assert flow.begin("item_tartan")
    spawner.last.finish(
        ExitCode.CANCELLED, {"command": "replace", "exit_code": int(ExitCode.CANCELLED)}
    )
    services.worker.poll()
    assert len(opened) == 1


def test_replace_flow_without_accounts(services: Any, spawner: Any) -> None:
    class Broken:
        def accounts(self, connection_id: str | None = None) -> Any:
            raise RuntimeError("db")

    ctl = TrayController(services, Sink())
    ctl.s = type(services)(**{**services.__dict__, "data": Broken()})
    flow = c.ReplaceFlow(ctl, lambda m: None)
    assert flow.begin("x") and flow.old_accounts == []


def test_about(tmp_path: Path) -> None:
    ident = branding.Identity("uitest", "Test App")
    md = about.about_markdown(ident, {"app": "1.2.3", "python": "3.14"}, "direct", tmp_path)
    assert "# Test App" in md and "1.2.3" in md and branding.NOT_AFFILIATED in md
    assert branding.SOURCE_URL in md and branding.LICENSE_ID in md and "own Plaid keys" in md
    assert "`python: 3.14`" in md
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "user-guide.md").write_text("## About\n\nGuide words.\n", encoding="utf-8")
    html = about.about_html(ident, {"app": "1"}, "other", tmp_path)
    assert "Guide words." in html and "other" in html and "<a href=" in html
    assert "not included" in about.notices_text(tmp_path)
    (tmp_path / about.NOTICES_FILE).write_text("wx: wxWindows", encoding="utf-8")
    assert about.notices_text(tmp_path) == "wx: wxWindows"


def test_link_outcomes_say_dont_link_again() -> None:
    from tallyport.contracts.worker import BankStatus, WorkerStatus
    from tallyport.ui.errors import bank_error, job_message
    from tallyport.ui.workerclient import JobResult

    for code in ("LINK_NOT_SAVED", "LINK_MAY_EXIST", "LINK_RECORD_FAILED"):
        msg = bank_error(code, "Tartan", "req-1")
        assert "link" in msg.text.lower() and msg.error_code == code and msg.action == ""
        assert "req-1" in msg.details
    status = WorkerStatus(
        "link",
        int(ExitCode.OK),
        message_key="worker.link_failed",
        banks=[BankStatus("i1", "Tartan Bank", "ok", "LINK_RECORD_FAILED", "req-2")],
    )
    msg = job_message(JobResult("link", int(ExitCode.OK), status))
    assert msg is not None and "Restart" in msg.text and msg.request_id == "req-2"
