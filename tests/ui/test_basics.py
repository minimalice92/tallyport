# SPDX-License-Identifier: Apache-2.0
"""Formatting, pause, errors, data queries, worker client and wiring helpers."""

from __future__ import annotations

import datetime as dt
import json
import sys
import types
from pathlib import Path

import pytest

from tallyport.branding import Identity
from tallyport.contracts.worker import (
    AccountMatch,
    BankStatus,
    Command,
    ExitCode,
    Trigger,
    WorkerStatus,
)
from tallyport.ui import errors, formatting, pause, wiring
from tallyport.ui.app import parse_args, split_action
from tallyport.ui.data import TrayData
from tallyport.ui.platform import (
    app_icon_path,
    quit_event_name,
    start_menu_shortcut,
    tray_icon_path,
)
from tallyport.ui.workerclient import (
    WORKER_MODULE,
    JobResult,
    WorkerClient,
    item_args,
    parse_worker_status,
    sync_args,
    worker_command,
)

from .conftest import FIXTURE_NOW, FakeSpawner, MemorySettings

UTC = dt.UTC


# --- formatting -----------------------------------------------------------------------
def test_when_and_clock() -> None:
    now = dt.datetime.now(UTC)
    local = now.astimezone()
    text = formatting.when(now, now)
    assert text == formatting.clock_time(local)
    assert text.endswith(("AM", "PM")) and not text.startswith("0")
    assert formatting.when(now - dt.timedelta(days=1), now).startswith("yesterday at ")
    old = now - dt.timedelta(days=400)
    assert str(old.astimezone().year) in formatting.when(old, now)
    assert " at " in formatting.when(now - dt.timedelta(days=5), now)
    assert formatting.when(None) == "never"


def test_clock_time_noon_and_midnight() -> None:
    noon = dt.datetime(2026, 1, 1, 12, 5).astimezone()
    midnight = dt.datetime(2026, 1, 1, 0, 7).astimezone()
    assert formatting.clock_time(noon) == "12:05 PM"
    assert formatting.clock_time(midnight) == "12:07 AM"


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (5, "5 seconds"),
        (60, "1 minute"),
        (150, "2 minutes"),
        (3600, "1 hour"),
        (3 * 3600, "3 hours"),
        (49 * 3600, "2 days"),
        (24 * 3600 * 2 - 1, "47 hours"),
        (-3, "0 seconds"),
    ],
)
def test_duration(seconds: float, text: str) -> None:
    assert formatting.duration(seconds) == text


def test_day_duration() -> None:
    assert formatting.duration(48 * 3600 + 5) == "2 days"


def test_trim_percent_parse() -> None:
    assert formatting.trim("x" * 200) == "x" * 126 + "…"
    assert len(formatting.trim("x" * 200)) == formatting.TOOLTIP_MAX
    assert formatting.trim("short") == "short"
    assert formatting.percent(99.9) == 99
    assert formatting.percent(100) == 100
    assert formatting.parse_utc("2026-12-01T06:00:00Z") == dt.datetime(2026, 12, 1, 6, tzinfo=UTC)
    assert formatting.parse_utc("2026-12-01T06:00:00").tzinfo is UTC  # type: ignore[union-attr]
    assert formatting.parse_utc("nonsense") is None
    assert formatting.parse_utc(None) is None


# --- pause ----------------------------------------------------------------------------
def test_pause_values() -> None:
    now = dt.datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    hour = pause.until_value(pause.PauseChoice.HOUR, now)
    assert dt.datetime.fromisoformat(hour) == now + dt.timedelta(hours=1)
    tomorrow = dt.datetime.fromisoformat(pause.until_value(pause.PauseChoice.TOMORROW, now))
    assert tomorrow.astimezone().hour == 6 and tomorrow > now
    assert pause.until_value(pause.PauseChoice.FOREVER, now) == "forever"
    assert pause.paused_until("", now) is None
    assert pause.paused_until("forever", now) == "forever"
    assert pause.paused_until("bad", now) is None
    assert pause.paused_until((now - dt.timedelta(1)).isoformat(), now) is None
    assert pause.paused_until("2027-01-01T00:00:00", now) == dt.datetime(2027, 1, 1, tzinfo=UTC)


def test_pause_resume_settings() -> None:
    s = MemorySettings()
    now = dt.datetime.now(UTC)
    assert not pause.is_paused(s, now)
    pause.pause(s, pause.PauseChoice.HOUR, now)
    assert pause.is_paused(s, now)
    pause.resume(s)
    assert s.get(pause.KEY) == ""


# --- errors ---------------------------------------------------------------------------
def test_bank_error_messages() -> None:
    m = errors.bank_error("ITEM_LOGIN_REQUIRED", "Tartan Bank", "req_1")
    assert "Tartan Bank" in m.text and "Re-login to Tartan Bank" in m.action
    assert m.details == "Error code: ITEM_LOGIN_REQUIRED\nRequest ID: req_1"
    assert "What to do:" in m.body
    assert "tries again" in errors.bank_error("INSTITUTION_DOWN", "B").action
    unknown = errors.bank_error("SOMETHING_NEW", "B")
    assert unknown.details == "Error code: SOMETHING_NEW"
    assert errors.UserMessage("x", "").body == "x"
    assert errors.UserMessage("x", "").details == ""


def _job(code: int, **status: object) -> JobResult:
    st = WorkerStatus(command="sync", exit_code=code, **status)  # type: ignore[arg-type]
    return JobResult("sync", code, st)


def test_job_messages() -> None:
    assert errors.job_message(_job(ExitCode.OK)) is None
    assert errors.job_message(_job(ExitCode.CANCELLED)) is None
    skipped = errors.job_message(_job(ExitCode.SKIPPED_RUNNING))
    assert skipped is not None and not skipped.is_error and skipped.details == ""
    bank = BankStatus("item_x", "Tartan Bank", "needs_user", "ITEM_LOGIN_REQUIRED", "req_9")
    m = errors.job_message(_job(ExitCode.NEEDS_USER, banks=[bank]), {"item_x": "Family login"})
    assert m is not None and "Family login" in m.text and m.request_id == "req_9"
    keyed = errors.job_message(_job(ExitCode.INTERNAL, message_key="worker.internal_error"))
    assert keyed is not None and keyed.error_code == "EXIT_70"
    upd = errors.job_message(
        _job(ExitCode.FAILED, message_key="worker.update_available", update_available="1.2.0")
    )
    assert upd is not None and "1.2.0" in upd.text
    bare = errors.job_message(JobResult("sync", 2, None))
    assert bare is not None and bare.error_code == "EXIT_2"
    weird = errors.job_message(JobResult("sync", 123, None))
    assert weird is not None and weird.text


# --- worker client --------------------------------------------------------------------
def test_parse_worker_status_round_trip() -> None:
    st = WorkerStatus(
        command="replace",
        exit_code=0,
        item_id="item_new",
        banks=[BankStatus("a", "Bank", "ok")],
        account_matches=[AccountMatch("acct_1", "acc_new", "Checking", "0000", 90)],
    )
    back = parse_worker_status(st.to_json())
    assert back == st
    assert parse_worker_status("") is None
    assert parse_worker_status("{") is None
    assert parse_worker_status(json.dumps({"version": 99})) is None
    assert parse_worker_status(json.dumps({"version": 1, "nope": 1})) is None


def test_args_and_command(identity: Identity) -> None:
    assert sync_args(Trigger.MANUAL, refresh=True) == [
        "sync",
        "--trigger",
        "manual",
        "--refresh",
        "--no-jitter",
    ]
    assert sync_args(Trigger.WAKE) == ["sync", "--trigger", "wake"]
    assert item_args(Command.RELOGIN, "i1") == ["relogin", "--item", "i1"]
    frozen = worker_command(identity, frozen=True)
    assert frozen == [str(Path(sys.executable).with_name(identity.exe_worker))]
    assert worker_command(identity, frozen=False)[1:] == ["-m", WORKER_MODULE]


def test_worker_client_lifecycle(tmp_path: Path, identity: Identity) -> None:
    spawner = FakeSpawner()
    client = WorkerClient(identity, spawner=spawner, command=["w"], work_dir=tmp_path)
    seen: list[JobResult] = []
    job = client.start(["sync", "--trigger", "manual"], seen.append, extra_files=[tmp_path / "x"])
    assert job is not None and client.running("sync") and client.running()
    proc = spawner.last
    assert proc.args[:2] == ["w", "sync"] and "--status-file" in proc.args
    assert client.poll() == []
    proc.finish(3, WorkerStatus(command="sync", exit_code=3).__dict__ | {"banks": []})
    (tmp_path / "x").write_text("m")
    done = client.poll()
    assert len(done) == 1 and seen[0].code is ExitCode.NEEDS_USER and not seen[0].ok
    assert not job.status_file.exists() and not (tmp_path / "x").exists()
    assert not client.running()


def test_worker_client_failures(tmp_path: Path, identity: Identity) -> None:
    spawner = FakeSpawner()
    client = WorkerClient(identity, spawner=spawner, command=["w"], work_dir=tmp_path)

    def boom(_r: JobResult) -> None:
        raise RuntimeError("callback")

    client.start(["status"], boom)
    spawner.last.finish(99)
    [result] = client.poll()  # a crashing callback is logged, not raised
    assert result.status is None and result.code is None and result.message_key is None
    spawner.fail = True
    assert client.start(["status"]) is None


# --- data -----------------------------------------------------------------------------
def test_status_from_fixture(data: TrayData) -> None:
    s = data.status()
    assert s.overall.health == "needs_action" and s.overall.needs_action
    names = {b.connection_id: b for b in s.banks}
    assert names["item_tartan"].name == "Family login"
    assert names["item_houndstooth"].health == "login_required"
    assert names["item_platypus_old"].health == "archived"
    assert not names["item_platypus_old"].active
    assert len(s.active_banks) == 3
    assert s.bank("item_tartan") is not None and s.bank("nope") is None
    assert data.connections_ever_linked() == 4


def test_accounts_groups_runs_notices(data: TrayData) -> None:
    accounts = data.accounts()
    assert accounts and all(a.account_key for a in accounts)
    tartan = data.accounts("item_tartan")
    assert tartan and {a.connection_id for a in tartan} == {"item_tartan"}
    assert "Personal" in data.groups()
    runs = data.runs(5)
    assert runs and runs[0].run_id >= runs[-1].run_id
    last = data.last_run()
    assert last is not None and last.run_id == runs[0].run_id
    items = data.run_items([r.run_id for r in data.runs(500)])
    failing = [i for i in items if i.error_code]
    assert failing and failing[0].request_id
    assert data.run_items([]) == []
    notices = data.notices()
    assert notices and notices[0].args.get("merchant") == "StreamFlix"
    assert data.max_notice_id() == notices[0].notice_id
    assert data.notices(after_id=data.max_notice_id()) == []
    assert data.new_transactions_since(FIXTURE_NOW - dt.timedelta(days=2)) >= 0


def test_notice_args_tolerate_bad_json() -> None:
    class Conn:
        def execute(self, sql: str, params: object = ()) -> object:
            rows = [(1, None, "info", None, None, "notice.x", "not json", None)]
            return types.SimpleNamespace(fetchall=lambda: rows)

    [n] = TrayData(Conn()).notices()
    assert n.args == {} and not n.read and n.created_at is None


# --- platform paths, app args, wiring ---------------------------------------------------
def test_paths(identity: Identity) -> None:
    assert app_icon_path().is_file()
    for state in ("ok", "syncing", "warning", "error"):
        assert tray_icon_path(state).is_file()
    lnk = start_menu_shortcut(identity, "C:/Users/x/AppData/Roaming")
    assert lnk.name == "Test App.lnk" and lnk.parent.name == "Programs"
    assert quit_event_name(identity) == "Local\\uitest-quit"


def test_app_args() -> None:
    a = parse_args(["--quit", "--tab", "options", "--unknown"])
    assert a.quit and a.tab == "options"
    assert split_action("relogin:item_1") == ("relogin", "item_1")
    assert split_action("open") == ("open", "")


def test_wiring_helpers(monkeypatch: pytest.MonkeyPatch, identity: Identity) -> None:
    monkeypatch.setitem(wiring.MODULES, "missing", "no_such_package.no_module")
    with pytest.raises(wiring.ServicesNotWired):
        wiring.module("missing")
    assert wiring.optional("missing") is None
    v = wiring.versions()
    assert {"app", "python", "plaid_api"} <= v.keys()
    fake_direct = types.SimpleNamespace(TRIAL_MAX_CONNECTIONS=10, RESERVE_WARNING=3)
    monkeypatch.setattr(wiring, "optional", lambda name: fake_direct)
    assert wiring.limits().warn_when_remaining == 3
    monkeypatch.setattr(wiring, "optional", lambda name: types.SimpleNamespace())
    assert wiring.limits() == wiring.TRIAL_LIMITS
    monkeypatch.setattr(wiring, "optional", lambda name: None)
    assert wiring.limits() == wiring.TRIAL_LIMITS


def test_keys_adapter(identity: Identity) -> None:
    calls: list[tuple[str, object]] = []

    class Keys:
        MIN_BACKUP_PASSPHRASE_LENGTH = 12

        @staticmethod
        def note_typed_secret(v: object) -> None:
            calls.append(("note", v))

        @staticmethod
        def load_plaid_keys(store: object, env: object, ident: object) -> object:
            return None

        @staticmethod
        def save_plaid_keys(*a: object) -> None:
            calls.append(("save", a[1]))

        @staticmethod
        def load_backup_passphrase(store: object, ident: object) -> object:
            return "p"

        @staticmethod
        def save_backup_passphrase(*a: object) -> None:
            calls.append(("pass", None))

    k = wiring.KeysAdapter(Keys, object(), identity)  # type: ignore[arg-type]
    assert k.min_passphrase_length == 12
    k.note_typed_secret("typed")
    assert not k.has_plaid_keys("sandbox")
    k.save_plaid_keys("sandbox", "id", "secret")
    assert k.has_backup_passphrase()
    k.save_backup_passphrase("x" * 12)
    assert [c[0] for c in calls] == ["note", "save", "pass"]
