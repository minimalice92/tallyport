# SPDX-License-Identifier: Apache-2.0
"""Windows implementations of the worker's platform seams (rule 14).

- `TaskScheduler` implements `contracts.platform.Scheduler` with schtasks.exe and the
  XML from `task_xml` (per user, `Identity.task_name`).
- `WindowsMutex` implements `contracts.platform.NamedMutex` on a Win32 named mutex
  (`Identity.mutex_sync` for the one-sync-at-a-time rule).
- `FileLock` is the database lock that goes with the mutex: a byte-range lock on a
  file beside the database. `Local\\` mutexes are per logon session, so the file lock
  also keeps two sessions of the same user (fast user switching, remote desktop) from
  syncing one database at once. Windows drops both when the process dies.
- `run_hidden` starts child processes the way rule 19 asks: no console window, no
  inherited standard streams.

Every Win32 and process call goes through a small adapter that tests replace, so the
logic is covered without touching the real Task Scheduler or mutex namespace.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final, Protocol

from tallyport.branding import Identity
from tallyport.contracts.platform import Schedule
from tallyport.platform import task_xml

log = logging.getLogger(__name__)

CREATE_NO_WINDOW: Final = 0x08000000
SCHTASKS_TIMEOUT_S: Final = 30.0

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[bytes]"]


def _system32() -> Path:
    return Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"


def schtasks_path() -> str:
    """Full path, so a schtasks.exe on PATH or in the working folder is never used."""
    return str(_system32() / "schtasks.exe")


def run_hidden(
    args: Sequence[str], *, timeout_s: float = SCHTASKS_TIMEOUT_S
) -> subprocess.CompletedProcess[bytes]:
    """Run a child process with no console and no inherited streams (rule 19).

    Output is captured through pipes (never the parent's absent console); stdin is
    DEVNULL. The windowed worker has no sys.stdout or sys.stderr at all.
    """
    return subprocess.run(  # noqa: S603 (fixed executable path, list arguments)
        list(args),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        creationflags=CREATE_NO_WINDOW,
        timeout=timeout_s,
        check=False,
    )


def decode_output(data: bytes) -> str:
    """schtasks writes the console code page, or UTF-16 for some XML output."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in data[:200]:
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("mbcs" if sys.platform == "win32" else "latin-1", errors="replace")


def current_user() -> str:
    """DOMAIN\\user of this process, for the task principal and the logon trigger."""
    user = os.environ.get("USERNAME") or os.getlogin()
    domain = os.environ.get("USERDOMAIN")
    return f"{domain}\\{user}" if domain else user


class SchedulerError(Exception):
    """schtasks failed. The message carries its exit code and output, never secrets."""


class TaskScheduler:
    """`contracts.platform.Scheduler` on schtasks.exe for the current user."""

    def __init__(
        self,
        identity: Identity,
        *,
        runner: Runner | None = None,
        user_id: str | None = None,
        clock: Callable[[], dt.datetime] | None = None,
        temp_dir: Path | None = None,
    ) -> None:
        self.identity = identity
        self._run: Runner = runner or run_hidden
        self._user = user_id
        self._clock = clock or (lambda: dt.datetime.now().astimezone())
        self._temp_dir = temp_dir
        # False after a standard user could not register the resume-from-sleep event
        # trigger; the tray's power-resume handler covers wake then (plan: verify in M4).
        self.wake_trigger_registered: bool | None = None

    @property
    def task_name(self) -> str:
        return self.identity.task_name

    def _schtasks(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        return self._run([schtasks_path(), *args])

    def _create(self, xml_text: str) -> subprocess.CompletedProcess[bytes]:
        fd, name = tempfile.mkstemp(suffix=".xml", dir=self._temp_dir)
        try:
            with os.fdopen(fd, "wb") as fh:
                # schtasks reads UTF-16 with a BOM most reliably.
                fh.write(('<?xml version="1.0" encoding="UTF-16"?>\n' + xml_text).encode("utf-16"))
            return self._schtasks("/create", "/tn", self.task_name, "/xml", name, "/f")
        finally:
            Path(name).unlink(missing_ok=True)

    def register(self, schedule: Schedule, worker_path: str) -> None:
        """Create or replace the task. Options changes call this again (re-register)."""
        user = self._user or current_user()
        want_wake = schedule.on_wake
        xml_text = task_xml.build_task_xml(
            self.identity, schedule, worker_path, user, wake_trigger=want_wake
        )
        res = self._create(xml_text)
        if res.returncode != 0 and want_wake:
            # A standard user may not be allowed an event trigger on the System log.
            log.warning(
                "task registration with the wake trigger failed (exit %s); retrying without it",
                res.returncode,
            )
            xml_text = task_xml.build_task_xml(
                self.identity, schedule, worker_path, user, wake_trigger=False
            )
            res = self._create(xml_text)
            want_wake = False
        if res.returncode != 0:
            raise SchedulerError(
                f"schtasks /create failed with exit {res.returncode}: "
                f"{decode_output(res.stderr or res.stdout).strip()[:300]}"
            )
        self.wake_trigger_registered = want_wake if schedule.on_wake else None
        log.info(
            "scheduled task registered: %d daily times, logon=%s, wake=%s",
            len(set(schedule.times)),
            schedule.at_logon,
            self.wake_trigger_registered,
        )

    def unregister(self) -> bool:
        if not self.is_registered():
            return False
        res = self._schtasks("/delete", "/tn", self.task_name, "/f")
        if res.returncode != 0:
            raise SchedulerError(f"schtasks /delete failed with exit {res.returncode}")
        return True

    def is_registered(self) -> bool:
        return self._schtasks("/query", "/tn", self.task_name).returncode == 0

    def definition(self) -> str | None:
        """The registered task's XML, or None if there is no task."""
        res = self._schtasks("/query", "/tn", self.task_name, "/xml", "ONE")
        if res.returncode != 0:
            return None
        return decode_output(res.stdout)

    def next_run(self) -> dt.datetime | None:
        """Next scheduled (calendar) run, computed from the registered triggers.

        Logon and wake triggers have no fixed time, so they are not counted. Reading
        the times back from the task avoids parsing schtasks' locale-formatted dates.
        """
        xml_text = self.definition()
        if xml_text is None:
            return None
        return task_xml.next_occurrence(task_xml.calendar_times(xml_text), self._clock())


# --- Named mutex -----------------------------------------------------------------------


class MutexApi(Protocol):
    """The four Win32 calls the mutex needs; `Win32MutexApi` is the real one."""

    def create(self, name: str) -> Any: ...
    def open(self, name: str) -> Any | None: ...
    def wait(self, handle: Any, timeout_ms: int) -> bool:
        """True if this thread now owns the mutex (signalled or abandoned)."""
        ...

    def release(self, handle: Any) -> None: ...
    def close(self, handle: Any) -> None: ...


class Win32MutexApi:  # pragma: no cover (real Win32; opt-in tests in tests/platform)
    SYNCHRONIZE: Final = 0x00100000
    MUTEX_MODIFY_STATE: Final = 0x0001

    def __init__(self) -> None:
        import pywintypes  # type: ignore[import-untyped]
        import win32api  # type: ignore[import-untyped]
        import win32event  # type: ignore[import-untyped]

        self._ev = win32event
        self._api = win32api
        self._error = pywintypes.error

    def create(self, name: str) -> Any:
        return self._ev.CreateMutex(None, False, name)

    def open(self, name: str) -> Any | None:
        try:
            return self._ev.OpenMutex(self.SYNCHRONIZE | self.MUTEX_MODIFY_STATE, False, name)
        except self._error:
            return None  # no such mutex: nobody holds it

    def wait(self, handle: Any, timeout_ms: int) -> bool:
        res = self._ev.WaitForSingleObject(handle, timeout_ms)
        # WAIT_ABANDONED: the last owner died holding it; we own it now.
        return res in (self._ev.WAIT_OBJECT_0, self._ev.WAIT_ABANDONED)

    def release(self, handle: Any) -> None:
        self._ev.ReleaseMutex(handle)

    def close(self, handle: Any) -> None:
        self._api.CloseHandle(handle)


class WindowsMutex:
    """`contracts.platform.NamedMutex` on a Win32 named mutex.

    Win32 mutexes belong to the thread that acquired them: acquire and release on the
    same thread (the worker's main thread). An abandoned mutex (owner crashed) counts
    as acquired, so a crash never blocks syncing until reboot.
    """

    def __init__(self, name: str, api: MutexApi | None = None) -> None:
        self.name = name
        self._api: MutexApi = api or Win32MutexApi()
        self._handle: Any = None

    @property
    def held(self) -> bool:
        return self._handle is not None

    def acquire(self, timeout_s: float = 0.0) -> bool:
        if self._handle is not None:
            return True
        handle = self._api.create(self.name)
        if self._api.wait(handle, max(0, int(timeout_s * 1000))):
            self._handle = handle
            return True
        self._api.close(handle)
        return False

    def release(self) -> None:
        if self._handle is None:
            return
        handle, self._handle = self._handle, None
        try:
            self._api.release(handle)
        finally:
            self._api.close(handle)

    def is_held_elsewhere(self) -> bool:
        if self._handle is not None:
            return False
        handle = self._api.open(self.name)
        if handle is None:
            return False
        try:
            if self._api.wait(handle, 0):
                self._api.release(handle)
                return False
            return True
        finally:
            self._api.close(handle)


# --- Database lock ---------------------------------------------------------------------


class FileLock:
    """A NamedMutex-shaped lock on one byte of `path` (msvcrt byte-range lock).

    Byte-range locks belong to the open handle and vanish when the process exits, so a
    crashed worker never leaves a stale lock. The file holds no data.
    """

    POLL_S: Final = 0.05

    def __init__(self, path: Path, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self.path = path
        self._fd: int | None = None
        self._sleep = sleep

    @property
    def held(self) -> bool:
        return self._fd is not None

    def _try_lock(self) -> int | None:
        import msvcrt

        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            os.close(fd)
            return None
        return fd

    def acquire(self, timeout_s: float = 0.0) -> bool:
        if self._fd is not None:
            return True
        deadline = time.monotonic() + max(0.0, timeout_s)
        while True:
            fd = self._try_lock()
            if fd is not None:
                self._fd = fd
                return True
            if time.monotonic() >= deadline:
                return False
            self._sleep(self.POLL_S)

    def release(self) -> None:
        if self._fd is None:
            return
        import msvcrt

        fd, self._fd = self._fd, None
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)

    def is_held_elsewhere(self) -> bool:
        if self._fd is not None:
            return False
        fd = self._try_lock()
        if fd is None:
            return True
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        os.close(fd)
        return False


def sync_lock_path(identity: Identity, local_appdata: str | None = None) -> Path:
    """The database lock file, beside the database."""
    db = identity.database_path(local_appdata)
    return db.with_name(db.name + ".sync-lock")


def migration_lock_path(identity: Identity, local_appdata: str | None = None) -> Path:
    """The lock that lets one process at a time migrate the database (review R5)."""
    db = identity.database_path(local_appdata)
    return db.with_name(db.name + ".migrate-lock")


# --- Process start time (start-up measurement, plan: Sync performance item 7) ----------


def process_started_at() -> dt.datetime | None:  # pragma: no cover (real Win32)
    """When this process started, in UTC; for a PyInstaller one-file build, when its
    bootloader parent started (unpacking is part of the start-up cost). None if
    Windows won't say."""
    try:
        import win32api
        import win32con  # type: ignore[import-untyped]
        import win32process  # type: ignore[import-untyped]

        handle = win32api.GetCurrentProcess()
        if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
            handle = win32api.OpenProcess(
                win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, os.getppid()
            )
        created = win32process.GetProcessTimes(handle)["CreationTime"]
    except Exception:  # measurement only; never fail a run for it
        return None
    if not isinstance(created, dt.datetime):
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=dt.UTC)
    return created.astimezone(dt.UTC)
