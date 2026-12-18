# SPDX-License-Identifier: Apache-2.0
"""App updates (F17): daily check, quiet line, one notification, browser only."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from tallyport.contracts.platform import NotificationKind
from tallyport.contracts.services import ReleaseInfo
from tallyport.ui import updates as up
from tallyport.ui.controller import TrayController
from tallyport.ui.uistate import UiStateFile

from .conftest import MemorySettings

REL = ReleaseInfo(
    "9.9.9",
    "https://github.com/example/app/releases/download/v9.9.9/app-setup.exe",
    dt.datetime(2026, 6, 1, tzinfo=dt.UTC),
    None,
    "## Changes\n\n- faster",
)


class Sink:
    def show(self, tray: object) -> None:
        pass


class Recorder:
    def __init__(self) -> None:
        self.shown: list[tuple[Any, ...]] = []

    def notify(
        self, kind: Any, title_key: str, body_key: str, args: Any, on_click: Any = None
    ) -> None:
        self.shown.append((kind, title_key, args, on_click))


def test_safe_url_and_download() -> None:
    assert up.safe_url(REL.url)
    assert not up.safe_url("http://github.com/x")
    assert not up.safe_url("https://evil.example/app-setup.exe")
    opened: list[str] = []
    assert up.open_download(REL, opened.append) and opened == [REL.url]
    bad = ReleaseInfo("1", "https://evil.example/x.exe", REL.published_at, None, "")
    assert not up.open_download(bad, opened.append) and opened == [REL.url]


def test_wants_notice() -> None:
    assert up.wants_update_notice(MemorySettings())
    off = {"notify.errors": False, "notify.recurring": False, "notify.weekly_summary": False}
    assert not up.wants_update_notice(MemorySettings(off))


def test_watcher(services: Any, spawner: Any, tmp_path: Path) -> None:
    clock = [1000.0]
    ctl = TrayController(services, Sink(), mono=lambda: clock[0])
    found: list[ReleaseInfo | None] = [None]
    rec, clicks = Recorder(), []
    w = up.UpdateWatcher(
        ctl, UiStateFile(tmp_path / "s.json"), rec, clicks.append, source=lambda _s: found[0]
    )
    w.status_changed()
    assert spawner.started == [] and ctl.release is None  # settles first
    clock[0] += up.FIRST_CHECK_AFTER_S
    w.status_changed()
    assert "check-update" in spawner.last.args  # hidden worker; it skips if not due
    n = len(spawner.started)
    w.status_changed()
    assert len(spawner.started) == n  # once a day
    found[0] = REL
    spawner.last.finish(0)
    services.worker.poll()
    assert ctl.release == REL
    assert len(rec.shown) == 1 and rec.shown[0][2] == {"version": "9.9.9"}
    assert rec.shown[0][0] is NotificationKind.WEEKLY_SUMMARY
    rec.shown[0][3]()
    assert clicks == ["tab:general"]
    w.read()
    assert len(rec.shown) == 1  # one notification per version
    assert UiStateFile(tmp_path / "s.json").load().update_told == "9.9.9"
    clock[0] += up.CHECK_EVERY_S
    w.status_changed()
    assert len(spawner.started) == n + 1
    ctl.recovery = True
    w.status_changed()
    w.progress_changed()
    w.message("x")


def test_watcher_quiet_cases(services: Any, tmp_path: Path) -> None:
    ctl = TrayController(services, Sink())
    off = {"notify.errors": False, "notify.recurring": False, "notify.weekly_summary": False}
    ctl.s.settings = MemorySettings(off)
    rec = Recorder()
    w = up.UpdateWatcher(ctl, UiStateFile(tmp_path / "s.json"), rec, source=lambda _s: REL)
    w.read()
    assert ctl.release == REL and rec.shown == []  # every optional kind off

    def broken(_s: Any) -> ReleaseInfo | None:
        raise ValueError("cache")

    w.source = broken
    w.read()  # only logged
    assert ctl.release == REL


def test_watcher_says_nothing_while_a_sync_runs(
    services: Any, spawner: Any, tmp_path: Path
) -> None:
    """The background update check used to call busy(), which tells the user "busy
    with a sync" every time it polled during a sync (owner's checklist)."""
    clock = [1000.0]
    ctl = TrayController(services, Sink(), mono=lambda: clock[0])
    told: list[Any] = []

    class Win:
        def status_changed(self) -> None:
            pass

        def progress_changed(self) -> None:
            pass

        def message(self, msg: Any) -> None:
            told.append(msg)

    ctl.listeners.append(Win())
    w = up.UpdateWatcher(ctl, UiStateFile(tmp_path / "s.json"), Recorder(), source=lambda _s: None)
    clock[0] += up.FIRST_CHECK_AFTER_S
    ctl.syncing = True
    for _ in range(3):
        w.status_changed()
    assert told == [] and spawner.started == []
    ctl.syncing = False
    w.status_changed()
    assert "check-update" in spawner.last.args and told == []
