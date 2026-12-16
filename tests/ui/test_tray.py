# SPDX-License-Identifier: Apache-2.0
"""Tray icon state, tooltip, menu, progress reading and the controller (F13, F22, F32)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import identity
from tallyport.contracts.provider import Limits
from tallyport.contracts.worker import (
    BankProgress,
    ExitCode,
    Progress,
    ProgressState,
    WorkerStatus,
)
from tallyport.testing.fakes import FakeMutex
from tallyport.ui import general, traystate
from tallyport.ui.controller import TrayController
from tallyport.ui.data import BankRow, Overall, RunRow, StatusSnapshot
from tallyport.ui.errors import UserMessage
from tallyport.ui.pause import PauseChoice
from tallyport.ui.progresswatch import ProgressWatcher, step_text
from tallyport.ui.services import TRIAL_LIMITS, Services
from tallyport.ui.traystate import Action, IconState, TrayInput, TrayModel
from tallyport.worker.cancel import parse_cancel

from .conftest import FIXTURE_NOW, FakeSpawner

NOW = dt.datetime(2026, 12, 1, 15, 0, tzinfo=dt.UTC)
DISPLAY = identity().display_name


def bank(cid: str = "i1", health: str = "ok", **kw: Any) -> BankRow:
    base: dict[str, Any] = {
        "connection_id": cid,
        "bank": "Example Bank",
        "name": kw.pop("name", "Example Bank"),
        "health": health,
        "error_code": None,
        "data_as_of": NOW - dt.timedelta(hours=1),
        "consent_expires_at": None,
        "history_complete": True,
        "needs_action": health == "login_required",
    }
    base.update(kw)
    return BankRow(**base)


def status(*banks: BankRow, **overall: Any) -> StatusSnapshot:
    o: dict[str, Any] = {"data_as_of": NOW - dt.timedelta(hours=1)}
    o.update(overall)
    return StatusSnapshot(Overall(**o), tuple(banks))


def inp(s: StatusSnapshot, **kw: Any) -> TrayInput:
    d: dict[str, Any] = {
        "status": s,
        "progress": None,
        "syncing": False,
        "paused": False,
        "last_run": None,
        "now": NOW,
    }
    d.update(kw)
    return TrayInput(**d)


def progress(run_id: int = 5, percent: float = 42.0, **kw: Any) -> Progress:
    d: dict[str, Any] = {
        "run_id": run_id,
        "percent": percent,
        "phase": "fresh",
        "bank": "Example Bank",
        "step": "step.transactions",
        "seconds_remaining": 20,
        "cancel_requested": False,
        "banks": [BankProgress("i1", "Example Bank", "step.transactions", percent)],
    }
    d.update(kw)
    return Progress(**d)


# --- presenter --------------------------------------------------------------------------
def test_icon_states() -> None:
    ok = status(bank())
    assert traystate.icon_state(inp(ok)) is IconState.OK
    assert traystate.icon_state(inp(ok, syncing=True)) is IconState.SYNCING
    assert traystate.icon_state(inp(ok, recovery=True)) is IconState.ERROR
    relogin = status(bank(health="login_required"), needs_action=True)
    assert traystate.icon_state(inp(relogin)) is IconState.WARNING
    err = status(bank(health="error"), health="error")
    assert traystate.icon_state(inp(err)) is IconState.ERROR
    failed = RunRow(1, "schedule", NOW, NOW, "failed", "X", False)
    assert traystate.icon_state(inp(ok, last_run=failed)) is IconState.ERROR
    stale = status(bank(), data_as_of=NOW - dt.timedelta(hours=25))
    assert traystate.icon_state(inp(stale)) is IconState.WARNING
    assert traystate.icon_state(inp(status())) is IconState.OK  # no banks: nothing stale


def test_tooltips() -> None:
    ok = traystate.model(inp(status(bank())))
    assert ok.tooltip.startswith(f"{DISPLAY} — Up to date · data as of ")
    one = traystate.model(inp(status(bank(health="login_required", name="Family login"))))
    assert "Family login needs a re-login" in one.tooltip
    two = traystate.model(
        inp(status(bank("a", "login_required"), bank("b", "disconnected"), needs_action=True))
    )
    assert "2 bank connections need attention" in two.tooltip
    stale = traystate.model(inp(status(bank(), data_as_of=NOW - dt.timedelta(days=2))))
    assert "Data is 2 days old" in stale.tooltip
    assert "No bank" in traystate.model(inp(status())).tooltip
    assert "paused" in traystate.model(inp(status(bank()), paused=True)).tooltip
    assert "Sync failed" in traystate.model(inp(status(bank("x", "error"), health="error"))).tooltip
    assert "open to fix" in traystate.model(inp(status(), recovery=True)).tooltip


def test_syncing_tooltip_and_menu() -> None:
    w = ProgressWatcher(Path("unused"))
    p = w.view(progress(bank="A very long bank nickname " * 6))
    m = traystate.model(inp(status(bank()), syncing=True, progress=p))
    assert m.icon is IconState.SYNCING
    assert "Syncing 42%" in m.tooltip and len(m.tooltip) <= 127
    actions = [e.action for e in m.menu]
    assert actions[:3] == [Action.SYNC_NOW, Action.SYNCING, Action.CANCEL]
    assert not m.menu[0].enabled and not m.menu[1].enabled and m.menu[2].enabled
    assert m.menu[1].label == "Syncing… 42%"
    cancelled = w.view(progress(cancel_requested=True))
    m2 = traystate.model(inp(status(bank()), syncing=True, progress=cancelled))
    assert not m2.menu[2].enabled
    plain = traystate.model(inp(status(), syncing=True, progress=None))
    assert plain.tooltip.endswith("Syncing 0%")


def test_menu_relogin_and_pause() -> None:
    m = traystate.model(inp(status(bank("i9", "login_required", name="Family login"))))
    relogin = [e for e in m.menu if e.action.startswith(Action.RELOGIN)]
    assert relogin[0].action == "relogin:i9" and relogin[0].label == "Re-login to Family login…"
    pause_entry = next(e for e in m.menu if e.action == Action.PAUSE)
    assert [c.action for c in pause_entry.children] == [
        "pause:hour",
        "pause:tomorrow",
        "pause:forever",
    ]
    assert m.menu[-1].action == Action.EXIT
    assert any(e.separator for e in m.menu)
    paused = traystate.model(inp(status(), paused=True))
    assert any(e.action == Action.RESUME for e in paused.menu)
    tabs = [e.action for e in m.menu if e.action.startswith("tab:")]
    assert tabs == ["tab:connections", "tab:activity", "tab:options"]


# --- progress ---------------------------------------------------------------------------
def test_progress_never_moves_back_and_100_only_when_done(tmp_path: Path) -> None:
    path = tmp_path / "progress.json"
    w = ProgressWatcher(path)
    assert w.read() is None
    path.write_text(progress(percent=50).to_json(), encoding="utf-8")
    assert w.read().percent == 50  # type: ignore[union-attr]
    path.write_text(progress(percent=30).to_json(), encoding="utf-8")
    v = w.read()
    assert v is not None and v.percent == 50 and v.banks[0].percent == 50
    path.write_text(progress(percent=100).to_json(), encoding="utf-8")
    assert w.read().percent == 99  # type: ignore[union-attr]
    path.write_text(
        progress(percent=100, state=ProgressState.DONE, phase="commit").to_json(), encoding="utf-8"
    )
    done = w.read()
    assert done is not None and done.percent == 100 and done.finished and done.gauge == 1000
    assert "done" in done.label
    path.write_text(progress(run_id=6, percent=3).to_json(), encoding="utf-8")
    assert w.read().percent == 3  # type: ignore[union-attr]
    path.write_text("not json", encoding="utf-8")
    assert w.read() is None


def test_progress_labels() -> None:
    w = ProgressWatcher(Path("unused"))
    v = w.view(progress())
    assert v.label == "42% · new transactions and balances · about 20 seconds left"
    assert v.tooltip_detail == "Example Bank: transactions"
    waiting = w.view(
        progress(
            step="waiting.retry",
            state=ProgressState.WAITING,
            banks=[
                BankProgress("i1", "Example Bank", "waiting.retry", 40, "waiting", 15),
                BankProgress("i2", "Other", None, 100, "done"),
                BankProgress("i3", "Third", None, 10, "failed"),
                BankProgress("i4", "Fourth", None, 10, "cancelled"),
                BankProgress("i5", "Fifth", None, 0),
                BankProgress("i6", "Sixth", "step.brand_new", 5),
            ],
        )
    )
    texts = [b.text for b in waiting.banks]
    assert texts[0] == "Example Bank: waiting for Plaid, retry in 15 s"
    assert texts[1:] == [
        "Other: done",
        "Third: did not finish",
        "Fourth: cancelled",
        "Fifth",
        "Sixth: working",
    ]
    assert waiting.tooltip_detail == "Example Bank: waiting for Plaid, retry in 15 s"
    no_left = w.view(progress(seconds_remaining=None, phase="mystery"))
    assert no_left.label == "42% · new transactions and balances"
    assert step_text("waiting.retry") == "waiting for Plaid, retry in … s"


# --- General tab model -------------------------------------------------------------------
def test_general_model() -> None:
    s = status(
        bank("a", name="Everyday"),
        bank("b", "login_required", name="Family login"),
        bank("c", history_complete=False),
        bank("d", data_as_of=NOW - dt.timedelta(hours=30)),
        bank("e", data_as_of=None),
        connections_used=8,
    )
    run = RunRow(3, "schedule", NOW, NOW, "partial", "X", False)
    m = general.general_model(s, run, NOW + dt.timedelta(hours=3), "", TRIAL_LIMITS, NOW)
    assert m.headline == "1 bank connection(s) need your attention."
    assert [b.health for b in m.banks] == [
        "Up to date",
        "Needs re-login",
        "History still loading",
        "Not synced for 30 hours",
        "Sync problem",
    ]
    assert m.banks[1].needs_relogin
    assert m.connections == "Bank connections used: 8 of 10"
    assert m.connections_warning.startswith("Only 2 left")
    assert m.next_sync.startswith("Next sync: ")
    assert m.last_result.startswith("Last sync: ") and "some banks" in m.last_result
    assert m.data_as_of.startswith("Data as of ")


def test_general_headlines_and_next_sync() -> None:
    assert "No bank" in general.headline(status(), NOW)
    assert "up to date" in general.headline(status(bank()), NOW)
    assert "problem" in general.headline(status(bank(), health="error"), NOW)
    stale = status(bank(), data_as_of=NOW - dt.timedelta(days=2))
    assert "24 hours" in general.headline(stale, NOW)
    assert general.next_sync_text(None, "", NOW) == "Next sync: not scheduled"
    assert "until you resume" in general.next_sync_text(None, "forever", NOW)
    later = (NOW + dt.timedelta(hours=1)).isoformat()
    assert general.next_sync_text(None, later, NOW).startswith("Syncing paused until ")
    assert general.last_result_text(None, NOW) == "Last sync: never"
    _none, warn = general.connections_text(10, TRIAL_LIMITS)
    assert warn.startswith("None left")
    unlimited = Limits(None, True, 0, False)
    assert general.connections_text(3, unlimited) == ("Bank connections used: 3", "")
    assert general.connections_text(1, TRIAL_LIMITS)[1] == ""


# --- controller --------------------------------------------------------------------------
class Sink:
    def __init__(self) -> None:
        self.shown: list[TrayModel] = []

    def show(self, tray: TrayModel) -> None:
        self.shown.append(tray)


class Window:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.messages: list[UserMessage] = []

    def status_changed(self) -> None:
        self.events.append("status")

    def progress_changed(self) -> None:
        self.events.append("progress")

    def message(self, msg: UserMessage) -> None:
        self.messages.append(msg)


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def ctl(services: Services) -> tuple[TrayController, Sink, Window, Clock]:
    sink, win, clock = Sink(), Window(), Clock()
    c = TrayController(services, sink, now=lambda: FIXTURE_NOW, mono=clock)
    c.listeners.append(win)
    return c, sink, win, clock


def test_controller_idle_tick(ctl: tuple[TrayController, Sink, Window, Clock]) -> None:
    c, sink, win, clock = ctl
    assert c.tick() == 1000
    assert sink.shown[-1].icon is IconState.WARNING  # the fixture has a bank needing re-login
    assert "status" in win.events
    assert c.bank_names()["item_tartan"] == "Family login"
    n = len(sink.shown)
    clock.t += 0.2
    c.tick()
    assert len(sink.shown) == n  # nothing changed: nothing redrawn


def test_controller_sync_now_and_progress(
    ctl: tuple[TrayController, Sink, Window, Clock], services: Services, spawner: FakeSpawner
) -> None:
    c, sink, win, clock = ctl
    c.tick()
    assert c.sync_now(refresh=True)
    assert "--refresh" in spawner.last.args and "--no-jitter" in spawner.last.args
    assert sink.shown[-1].icon is IconState.SYNCING
    assert not c.sync_now()  # one at a time
    assert not c.refresh_allowed()
    services.progress_path.write_text(progress(run_id=7, percent=10).to_json(), encoding="utf-8")
    FakeMutex.held.add("sync-test")  # the worker holds the sync mutex
    assert c.tick() == 250
    assert c.progress is not None and c.progress.run_id == 7
    assert "progress" in win.events
    # Cancel writes cancel.request for this run.
    assert c.cancel_sync()
    req = parse_cancel(services.cancel_path.read_text(encoding="utf-8"))
    assert req is not None and req.run_id == 7
    # The run ends: the mutex is released, the worker exits OK, no message for success.
    services.progress_path.write_text(
        progress(run_id=7, percent=100, state=ProgressState.DONE).to_json(), encoding="utf-8"
    )
    FakeMutex.held.clear()
    spawner.last.finish(0, json.loads(WorkerStatus(command="sync", exit_code=0).to_json()))
    clock.t += 2
    assert c.tick() == 1000
    assert not c.syncing and c.progress is not None and c.progress.percent == 100
    assert win.messages == []
    clock.t += REFRESH
    assert c.refresh_allowed()


REFRESH = 61.0


def test_controller_manual_failures_are_told(
    ctl: tuple[TrayController, Sink, Window, Clock], spawner: FakeSpawner
) -> None:
    c, _sink, win, clock = ctl
    c.sync_now()
    spawner.last.finish(
        ExitCode.SKIPPED_PAUSED,
        json.loads(
            WorkerStatus(command="sync", exit_code=5, message_key="worker.skipped_paused").to_json()
        ),
    )
    clock.t += 2
    c.tick()
    assert win.messages and "paused" in win.messages[0].text
    # Wake-up syncs never speak up.
    c.on_wake()
    spawner.last.finish(ExitCode.FAILED)
    clock.t += 2
    c.tick()
    assert len(win.messages) == 1
    assert "--trigger" in spawner.last.args and "wake" in spawner.last.args


def test_controller_recovery_and_start_failures(
    ctl: tuple[TrayController, Sink, Window, Clock], spawner: FakeSpawner
) -> None:
    c, sink, win, clock = ctl
    opened: list[bool] = []
    c.on_recovery = lambda: opened.append(True)
    c.sync_now()
    spawner.last.finish(ExitCode.SECRETS_UNAVAILABLE)
    clock.t += 2
    c.tick()
    assert c.recovery and opened == [True] and sink.shown[-1].icon is IconState.ERROR
    assert win.messages == []
    c.leave_recovery()
    assert not c.recovery
    spawner.fail = True
    assert not c.sync_now()
    assert not c.start_item_command(c_cmd(), "item_tartan")
    assert [m.error_code for m in win.messages] == ["WORKER_START", "WORKER_START"]


def c_cmd() -> Any:
    from tallyport.contracts.worker import Command

    return Command.RELOGIN


def test_controller_relogin_pause_and_wake(
    ctl: tuple[TrayController, Sink, Window, Clock], services: Services, spawner: FakeSpawner
) -> None:
    c, sink, win, clock = ctl
    results: list[int] = []
    c.on_job_done.append(lambda r: results.append(r.exit_code))
    assert c.relogin("item_houndstooth")
    assert spawner.last.args[1:4] == ["relogin", "--item", "item_houndstooth"]
    assert not c.relogin("item_houndstooth")  # busy
    assert "busy" in win.messages[-1].text
    spawner.last.finish(0)
    clock.t += 2
    c.tick()
    assert results == [0]
    c.pause(PauseChoice.FOREVER)
    assert c.paused() and any(e.action == Action.RESUME for e in sink.shown[-1].menu)
    n = len(spawner.started)
    c.on_wake()
    assert len(spawner.started) == n  # paused: no wake sync
    c.resume()
    services.settings.set("schedule.after_wake", False)
    c.on_wake()
    assert len(spawner.started) == n
    services.settings.set("schedule.after_wake", True)
    c.on_wake()
    assert len(spawner.started) == n + 1


def test_controller_cancel_without_run(ctl: tuple[TrayController, Sink, Window, Clock]) -> None:
    c, *_ = ctl
    assert not c.cancel_sync()


def test_controller_survives_broken_reads(services: Services) -> None:
    class Broken:
        def status(self) -> Any:
            raise RuntimeError("db gone")

    class BrokenMutex:
        def is_held_elsewhere(self) -> bool:
            raise OSError("no")

    class BrokenSettings:
        def get(self, key: str) -> Any:
            raise RuntimeError("no")

    s = dataclasses.replace(
        services,
        data=Broken(),  # type: ignore[arg-type]
        sync_mutex=BrokenMutex(),  # type: ignore[arg-type]
        settings=BrokenSettings(),  # type: ignore[arg-type]
    )
    c = TrayController(s, Sink())
    win = Window()

    class BadListener(Window):
        def status_changed(self) -> None:
            raise RuntimeError("widget gone")

    c.listeners += [BadListener(), win]
    assert c.tick() == 1000
    assert not c.paused()
    c.on_wake()  # settings unreadable: still syncs on wake
    c.refresh_status()
