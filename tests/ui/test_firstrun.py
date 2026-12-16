# SPDX-License-Identifier: Apache-2.0
"""Notifications, UI state, Help rendering and the first-run wizard model."""

from __future__ import annotations

import dataclasses
import datetime as dt
from pathlib import Path
from typing import Any

from tallyport.contracts.platform import NotificationKind
from tallyport.ui import helpdoc, wizard
from tallyport.ui import notifications as nt
from tallyport.ui.controller import TrayController
from tallyport.ui.data import BankRow, NoticeRow, StatusSnapshot
from tallyport.ui.services import Services
from tallyport.ui.uistate import UiState, UiStateFile

from .conftest import FIXTURE_NOW, MemorySettings
from .test_options import Keys

NOW = dt.datetime(2026, 6, 1, 12, tzinfo=dt.UTC)


def bank(cid: str = "c1", health: str = "ok", consent: dt.datetime | None = None) -> BankRow:
    return BankRow(cid, "Bank", f"Bank {cid}", health, None, NOW, consent, True, False)


def notice(nid: int, key: str = "notice.recurring_new") -> NoticeRow:
    return NoticeRow(nid, NOW, "recurring", "c1", None, key, {"merchant": "Gym"}, False)


def run(
    state: UiState, banks: list[BankRow], notices: list[NoticeRow] = (), **kw: Any
) -> list[nt.Toast]:  # type: ignore[assignment]
    settings = kw.pop("settings", MemorySettings())
    return nt.decide(
        state,
        StatusSnapshot(banks=tuple(banks)),
        list(notices),
        settings,
        kw.pop("now", NOW),
        kw.pop("count", lambda _since: 42),
        kw.pop("max_id", 5),
    )


def test_first_look_only_takes_stock() -> None:
    state = UiState()
    assert run(state, [bank(health="login_required")], [notice(5)]) == []
    assert state.seeded and state.last_notice_id == 5
    assert state.health == {"c1": "login_required"}
    assert run(state, [bank(health="login_required")]) == []  # told once only


def test_needs_action_always_and_errors_by_choice() -> None:
    state = UiState()
    run(state, [bank(), bank("c2")])
    off = MemorySettings({"notify.errors": False})
    toasts = run(state, [bank(health="login_required"), bank("c2", "error")], settings=off)
    assert [t.kind for t in toasts] == [NotificationKind.NEEDS_ACTION]
    assert toasts[0].action == "relogin:c1" and toasts[0].args == {"bank": "Bank c1"}
    toasts = run(state, [bank(health="needs_action"), bank("c2", "ok")])
    assert toasts[0].action == "tab:connections"
    toasts = run(state, [bank(health="ok"), bank("c2", "error")])
    assert [t.kind for t in toasts] == [NotificationKind.ERROR]
    assert run(state, [bank(), bank("c2", "ok")]) == []  # recovering is not news


def test_recurring_notices() -> None:
    state = UiState()
    run(state, [])
    toasts = run(
        state,
        [],
        [notice(6), notice(7, "notice.account_closed"), notice(8, "notice.recurring_changed")],
    )
    assert [t.body_key for t in toasts] == ["notice.recurring_new", "notice.recurring_changed"]
    assert state.last_notice_id == 8
    assert run(state, [], [notice(9)], settings=MemorySettings({"notify.recurring": False})) == []


def test_consent_expiry_14_then_3_days() -> None:
    state = UiState()
    run(state, [])
    far = bank(consent=NOW + dt.timedelta(days=30))
    assert run(state, [far]) == []
    soon = bank(consent=NOW + dt.timedelta(days=10))
    toasts = run(state, [soon])
    assert len(toasts) == 1 and toasts[0].args["days"] == "10"
    assert run(state, [soon]) == []
    toasts = run(state, [bank(consent=NOW + dt.timedelta(days=2))])
    assert len(toasts) == 1 and toasts[0].kind is NotificationKind.NEEDS_ACTION
    assert run(state, [bank(consent=NOW + dt.timedelta(days=1))]) == []
    run(state, [far])  # renewed by a re-login
    assert "c1" not in state.consent_told
    assert run(state, [bank(consent=NOW - dt.timedelta(days=1))]) == []  # already past


def test_weekly_summary_count_only() -> None:
    state = UiState()
    run(state, [])
    assert run(state, [], now=NOW + dt.timedelta(days=8)) == []  # off by default
    on = MemorySettings({"notify.weekly_summary": True})
    assert run(state, [], now=NOW + dt.timedelta(days=9), settings=on) == []  # too soon
    toasts = run(state, [], now=NOW + dt.timedelta(days=16), settings=on)
    assert toasts[0].args == {"count": "42"}
    state.last_summary = "garbage"
    assert run(state, [], settings=on) == []
    assert state.last_summary


def test_never_a_toast_for_success() -> None:
    state = UiState()
    run(state, [bank(health="error")])
    assert run(state, [bank(health="ok")]) == []


def test_ui_state_file(tmp_path: Path) -> None:
    f = UiStateFile(tmp_path / "sub" / "ui-state.json")
    assert f.load() == UiState()
    s = UiState(wizard_done=True, last_notice_id=3, health={"c": "ok"})
    f.save(s)
    assert f.load() == s
    f.path.write_text('{"wizard_done": "yes", "last_notice_id": 4}', encoding="utf-8")
    loaded = f.load()
    assert loaded.wizard_done is False and loaded.last_notice_id == 4
    f.path.write_text("[1]", encoding="utf-8")
    assert f.load() == UiState()
    f.path.write_text("{", encoding="utf-8")
    assert f.load() == UiState()
    UiStateFile(tmp_path).save(s)  # a folder: the save fails quietly


class Recorder:
    def __init__(self, fail: bool = False) -> None:
        self.shown: list[tuple[Any, ...]] = []
        self.fail = fail

    def notify(
        self, kind: Any, title_key: str, body_key: str, args: dict[str, str], on_click: Any = None
    ) -> None:
        if self.fail:
            raise RuntimeError("no toast")
        self.shown.append((kind, title_key, args, on_click))


class Tray:
    def show(self, tray: Any) -> None:
        pass


def test_notification_center(services: Services, tmp_path: Path) -> None:
    c = TrayController(services, Tray(), now=lambda: FIXTURE_NOW)
    clicks: list[str] = []
    rec = Recorder()
    center = nt.NotificationCenter(c, rec, UiStateFile(tmp_path / "s.json"), clicks.append)
    c.refresh_status()
    center.status_changed()  # first look
    assert center.state.seeded and rec.shown == []
    assert UiStateFile(tmp_path / "s.json").load().seeded
    target = c.status.banks[0]
    center.state.health[target.connection_id] = "ok"
    sick = dataclasses.replace(target, health="login_required")
    c.status = StatusSnapshot(c.status.overall, (sick, *c.status.banks[1:]))
    center.status_changed()
    needs = [s for s in rec.shown if s[0] is NotificationKind.NEEDS_ACTION]
    assert needs
    needs[0][3]()
    assert clicks == [f"relogin:{target.connection_id}"]
    center.state.health[target.connection_id] = "ok"
    center.notifier = Recorder(fail=True)
    center.status_changed()  # a failing toast is only logged
    c.recovery = True
    center.status_changed()
    center.progress_changed()
    center.message("x")


def test_help_markdown() -> None:
    md = (
        "# Guide\n\nIntro.\n\n## How to use\n\nOpen the **window**, see `Sync now`.\n"
        "Second *line* <b>x</b>.\n\n- one\n- [two](https://example.org)\n  more\n"
        "1. first\n\n```\ncode <x>\n```\n<!-- note -->\n### Detail\n\nText [rel](other.md).\n\n"
        "## What's next\n\nLater.\n"
    )
    part = helpdoc.section(md, "How to use")
    assert part is not None and "What's next" not in part and "Detail" in part
    html = helpdoc.to_html(part)
    assert "<h2>How to use</h2>" in html and "<b>window</b>" in html
    assert "<code>Sync now</code>" in html and "<i>line</i>" in html
    assert "&lt;b&gt;" in html  # raw HTML is escaped
    assert '<a href="https://example.org">two</a> more</li>' in html
    assert "<ol>" in html and "code &lt;x&gt;" in html and "rel" in html and "other.md" not in html
    assert helpdoc.section(md, "Missing") is None
    assert helpdoc.to_html("```\nopen") == "<pre>\nopen\n</pre>"


def test_help_page(tmp_path: Path) -> None:
    assert "<p>" in helpdoc.help_page("how_to_use", tmp_path)  # missing guide: fallback
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "user-guide.md").write_text("## What's next\n\nSoon.", encoding="utf-8")
    assert "Soon." in helpdoc.help_page("whats_next", tmp_path)
    assert "<p>" in helpdoc.help_page("how_to_use", tmp_path)


def test_wizard_steps_and_finish(tmp_path: Path) -> None:
    s = MemorySettings()
    assert wizard.steps(None, s)[0] is wizard.Step.WELCOME
    k = Keys()
    assert wizard.Step.PLAID_KEYS in wizard.steps(k, s)
    k.saved = {"plaid": 1, "pass": 1}
    assert wizard.steps(k, s) == [
        wizard.Step.WELCOME,
        wizard.Step.BACKUP,
        wizard.Step.SCHEDULE,
        wizard.Step.FINISH,
    ]

    class Broken(Keys):
        def has_plaid_keys(self, environment: str) -> bool:
            raise OSError("cred")

    assert wizard.Step.PASSPHRASE in wizard.steps(Broken(), s)
    assert wizard.default_backup_folder(tmp_path).parent == tmp_path / "Documents"
    choices = wizard.Choices(backup_folder="", times=["25:00"])
    assert len(choices.problems()) >= 2
    choices = wizard.Choices(backup_folder=str(tmp_path / "b"), times=["07:00"])
    assert choices.problems() == []
    state = UiState()
    assert wizard.needed(state)
    effects = wizard.finish(s, state, choices)
    assert not wizard.needed(state) and effects
    assert s.get("schedule.times") == ["07:00"] and (tmp_path / "b").is_dir()
    assert wizard.environment(s) == "sandbox"
