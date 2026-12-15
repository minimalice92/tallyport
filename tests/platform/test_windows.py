# SPDX-License-Identifier: Apache-2.0
"""TaskScheduler, WindowsMutex and FileLock logic, with schtasks and Win32 faked.

Nothing here registers a task or creates a named mutex; FileLock uses a temp file.
"""

from __future__ import annotations

import datetime as dt
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from tallyport import branding
from tallyport.contracts.platform import NamedMutex, Schedule, Scheduler
from tallyport.platform import task_xml, windows

IDENT = branding.Identity(app_id="acme", display_name="Acme")
D5 = (dt.time(0), dt.time(6), dt.time(12), dt.time(18))


class FakeSchtasks:
    """Records schtasks calls; keeps the registered XML like Task Scheduler would."""

    def __init__(self, *, refuse_event_trigger: bool = False, fail_all: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.xml: str | None = None
        self.refuse_event_trigger = refuse_event_trigger
        self.fail_all = fail_all

    def __call__(self, args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        args = list(args)
        self.calls.append(args)
        assert args[0].lower().endswith("system32\\schtasks.exe")
        verb = args[1]

        def done(code: int, out: bytes = b"", err: bytes = b"") -> Any:
            return subprocess.CompletedProcess(args, code, out, err)

        if self.fail_all:
            return done(1, err=b"ERROR: Access is denied.")
        if verb == "/create":
            data = Path(args[args.index("/xml") + 1]).read_bytes()
            assert data.startswith(b"\xff\xfe")  # UTF-16 with BOM
            text = data.decode("utf-16")
            if self.refuse_event_trigger and "EventTrigger" in text:
                return done(1, err=b"ERROR: Access is denied.")
            self.xml = text
            return done(0, b"SUCCESS")
        if verb == "/query":
            if self.xml is None:
                return done(1, err=b"ERROR: The system cannot find the file specified.")
            if "/xml" in args:
                return done(0, self.xml.encode("utf-16"))
            return done(0, b"Folder: \\")
        if verb == "/delete":
            self.xml = None
            return done(0, b"SUCCESS")
        raise AssertionError(args)


def _scheduler(fake: FakeSchtasks, tmp_path: Path) -> windows.TaskScheduler:
    return windows.TaskScheduler(
        IDENT,
        runner=fake,
        user_id="PC\\me",
        clock=lambda: dt.datetime(2026, 12, 15, 7, 30),
        temp_dir=tmp_path,
    )


def test_register_query_next_run_unregister(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    s = _scheduler(fake, tmp_path)
    assert isinstance(s, Scheduler)
    assert not s.is_registered()
    assert s.next_run() is None
    assert s.unregister() is False

    s.register(Schedule(D5), r"C:\Apps\acme-worker.exe")
    create = fake.calls[-1]
    assert create[1:4] == ["/create", "/tn", "acme-sync"]
    assert create[-1] == "/f"
    assert not Path(create[create.index("/xml") + 1]).exists()  # temp XML removed
    assert s.wake_trigger_registered is True
    assert s.is_registered()
    assert s.next_run() == dt.datetime(2026, 12, 15, 12, 0)

    # Options change: re-register replaces the task.
    s.register(Schedule((dt.time(9),), on_wake=False), r"C:\Apps\acme-worker.exe")
    assert s.wake_trigger_registered is None
    assert fake.xml is not None and task_xml.calendar_times(fake.xml) == [dt.time(9)]
    assert s.next_run() == dt.datetime(2026, 12, 15, 9, 0)

    assert s.unregister() is True
    assert not s.is_registered()


def test_wake_trigger_falls_back_when_refused(tmp_path: Path) -> None:
    fake = FakeSchtasks(refuse_event_trigger=True)
    s = _scheduler(fake, tmp_path)
    s.register(Schedule(D5), r"C:\w.exe")
    assert s.wake_trigger_registered is False
    assert fake.xml is not None
    assert not task_xml.has_trigger(fake.xml, "EventTrigger")
    assert task_xml.has_trigger(fake.xml, "LogonTrigger")
    assert sum(c[1] == "/create" for c in fake.calls) == 2


def test_register_failure_raises_without_retry_loop(tmp_path: Path) -> None:
    fake = FakeSchtasks(fail_all=True)
    s = _scheduler(fake, tmp_path)
    with pytest.raises(windows.SchedulerError, match="exit 1"):
        s.register(Schedule(D5, on_wake=False), r"C:\w.exe")
    assert sum(c[1] == "/create" for c in fake.calls) == 1
    assert list(tmp_path.iterdir()) == []


def test_unregister_failure_raises(tmp_path: Path) -> None:
    fake = FakeSchtasks()
    s = _scheduler(fake, tmp_path)
    s.register(Schedule(D5), r"C:\w.exe")
    fake.fail_all = True
    assert s.unregister() is False  # the query fails too: nothing to delete
    fake.fail_all = False

    def refuse_delete(args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
        if args[1] == "/delete":
            return subprocess.CompletedProcess(list(args), 5, b"", b"denied")
        return fake(args)

    s2 = windows.TaskScheduler(IDENT, runner=refuse_delete, user_id="me", temp_dir=tmp_path)
    with pytest.raises(windows.SchedulerError, match="/delete"):
        s2.unregister()


def test_decode_output_and_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    assert windows.decode_output("abc".encode("utf-16")) == "abc"
    assert windows.decode_output(b"plain") == "plain"
    assert windows.decode_output(b"caf\xe9") in ("café", "caf\ufffd")
    monkeypatch.setenv("SYSTEMROOT", r"D:\Win")
    assert windows.schtasks_path() == str(Path(r"D:\Win") / "System32" / "schtasks.exe")
    monkeypatch.setenv("USERDOMAIN", "PC")
    monkeypatch.setenv("USERNAME", "me")
    assert windows.current_user() == "PC\\me"
    monkeypatch.delenv("USERDOMAIN")
    assert windows.current_user() == "me"


def test_run_hidden_uses_no_window_and_no_inherited_streams(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_run(args: list[str], **kw: Any) -> subprocess.CompletedProcess[bytes]:
        seen.update(kw, args=args)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(windows.subprocess, "run", fake_run)
    windows.run_hidden(["x.exe", "/q"])
    assert seen["creationflags"] & windows.CREATE_NO_WINDOW
    assert seen["stdin"] is subprocess.DEVNULL
    assert seen["capture_output"] is True
    assert seen["timeout"] > 0 and seen["check"] is False


class FakeMutexApi:
    """One process-wide namespace; ownership by `owner` id like Win32 thread ownership."""

    owners: dict[str, int | None]

    def __init__(self, namespace: dict[str, int | None], me: int) -> None:
        self.ns = namespace
        self.me = me
        self.closed = 0

    def create(self, name: str) -> Any:
        self.ns.setdefault(name, None)
        return name

    def open(self, name: str) -> Any | None:
        return name if name in self.ns else None

    def wait(self, handle: Any, timeout_ms: int) -> bool:
        if self.ns[handle] in (None, self.me):
            self.ns[handle] = self.me
            return True
        return False

    def release(self, handle: Any) -> None:
        assert self.ns[handle] == self.me
        self.ns[handle] = None

    def close(self, handle: Any) -> None:
        self.closed += 1


def test_windows_mutex_one_holder_at_a_time() -> None:
    ns: dict[str, int | None] = {}
    a = windows.WindowsMutex("Local\\acme-sync", FakeMutexApi(ns, 1))
    b = windows.WindowsMutex("Local\\acme-sync", FakeMutexApi(ns, 2))
    assert isinstance(a, NamedMutex)
    assert not b.is_held_elsewhere()  # nobody has created it yet
    assert a.acquire()
    assert a.acquire()  # idempotent while held
    assert a.held and not a.is_held_elsewhere()
    assert b.is_held_elsewhere()
    assert not b.acquire(timeout_s=0.1)
    a.release()
    a.release()  # no-op
    assert not b.is_held_elsewhere()
    assert ns["Local\\acme-sync"] is None  # the probe released what it took
    assert b.acquire()
    b.release()


def test_file_lock_excludes_a_second_holder(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "db.sqlcipher.sync-lock"
    sleeps: list[float] = []
    a = windows.FileLock(path)
    b = windows.FileLock(path, sleep=sleeps.append)
    assert isinstance(a, NamedMutex)
    assert not b.is_held_elsewhere()
    assert a.acquire()
    assert a.acquire() and a.held
    assert not a.is_held_elsewhere()
    assert b.is_held_elsewhere()
    assert not b.acquire(timeout_s=0.12)
    assert sleeps  # it polled
    a.release()
    a.release()
    assert b.acquire()
    assert a.is_held_elsewhere()
    b.release()


def test_sync_lock_path_sits_beside_the_database() -> None:
    p = windows.sync_lock_path(IDENT, r"C:\Data")
    assert p.parent == IDENT.data_dir(r"C:\Data")
    assert p.name == IDENT.database_path(r"C:\Data").name + ".sync-lock"


# --- Opt-in: real Windows APIs with a throwaway identity (never in CI) ----------------


@pytest.mark.windows_live
def test_live_task_register_and_remove(test_identity: branding.Identity, tmp_path: Path) -> None:
    s = windows.TaskScheduler(test_identity)
    try:
        s.register(Schedule(D5), str(tmp_path / test_identity.exe_worker))
        assert s.is_registered()
        assert s.next_run() is not None
        # Plan, Implementation notes: verify a standard user can register the wake trigger.
        print(f"wake trigger registered: {s.wake_trigger_registered}")
    finally:
        s.unregister()
    assert not s.is_registered()


@pytest.mark.windows_live
def test_live_named_mutex(test_identity: branding.Identity) -> None:
    import threading

    a = windows.WindowsMutex(test_identity.mutex_sync)
    assert a.acquire()
    result: list[bool] = []

    def other_thread() -> None:
        b = windows.WindowsMutex(test_identity.mutex_sync)
        result.extend([b.is_held_elsewhere(), b.acquire(0.1)])

    t = threading.Thread(target=other_thread)
    t.start()
    t.join()
    a.release()
    assert result == [True, False]


@pytest.mark.windows_live
def test_live_process_started_at() -> None:
    started = windows.process_started_at()
    assert started is not None
    assert dt.timedelta(0) <= dt.datetime.now(dt.UTC) - started < dt.timedelta(hours=1)
