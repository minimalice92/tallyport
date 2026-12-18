# SPDX-License-Identifier: Apache-2.0
"""The worker's commands, exit codes, status files and sync run handling.

Built on fakes only: FakeMutex for both locks, a scripted engine, an in-memory
services object, and a temp folder as %LOCALAPPDATA%. Nothing calls Plaid.
"""

from __future__ import annotations

import datetime as dt
import json
import random
import sys
import types
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from tallyport import branding
from tallyport.contracts.platform import SecretUnavailable
from tallyport.contracts.provider import ProviderError
from tallyport.contracts.services import (
    BankResult,
    CancelToken,
    LinkMode,
    LinkOutcome,
    ProgressSink,
    ReleaseInfo,
    SyncResult,
)
from tallyport.contracts.settings import BY_KEY, Group
from tallyport.contracts.worker import (
    AccountMatch,
    BankStatus,
    ExitCode,
    WorkerStatus,
    parse_progress,
)
from tallyport.storage.keys import KeyMissing
from tallyport.storage.migrator import SchemaTooNew
from tallyport.testing.fakes import FakeMutex, FakeScheduler
from tallyport.worker import main as wm
from tallyport.worker import schedule as sch
from tallyport.worker.cancel import request_cancel
from tallyport.worker.services import (
    AccountNotPurgeableError,
    DatabaseInUseError,
    ImportFailedError,
    KeyRotationError,
    UpstreamImport,
)

IDENT = branding.Identity(app_id="acme", display_name="Acme")


class Settings:
    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    def get(self, key: str) -> Any:
        return self.values.get(key, BY_KEY[key].default)

    def set(self, key: str, value: Any) -> None:
        self.values[key] = value

    def restore_defaults(self, group: Group | None = None) -> None:
        self.values.clear()

    def export(self) -> dict[str, Any]:
        return dict(self.values)

    def import_(self, values: Mapping[str, Any]) -> list[str]:
        return []


class Engine:
    def __init__(self, svc: Services, run_id: int) -> None:
        self.svc, self.run_id = svc, run_id

    def run(
        self,
        trigger: str,
        *,
        refresh: bool,
        cancel: CancelToken,
        progress: ProgressSink,
        max_parallel: int = 4,
    ) -> SyncResult:
        self.svc.engine_calls.append((trigger, refresh))
        if self.svc.engine_error is not None:
            raise self.svc.engine_error
        progress.plan([("item-a", "transactions", 1000), ("item-b", "transactions", 1000)])
        for item in ("item-a", "item-b"):
            progress.step_started(item, "transactions")
            progress.step_progress(item, "transactions", 1, False)
            if self.svc.cancel_mid_run and cancel.cancelled():
                return SyncResult(self.run_id, "cancelled", [BankResult(item, "cancelled")])
            progress.step_finished(item, "transactions", 800)
        progress.committed()
        return SyncResult(self.run_id, self.svc.result, list(self.svc.banks))


class Link:
    def __init__(self, svc: Services) -> None:
        self.svc = svc

    def run(
        self, mode: LinkMode, item_id: str | None, open_browser: Callable[[str], None]
    ) -> LinkOutcome:
        self.svc.link_calls.append((mode, item_id))
        open_browser("http://127.0.0.1:1/x/link.html")
        out = self.svc.link_outcome
        if isinstance(out, Exception):
            raise out
        return out


class Checker:
    def __init__(self, svc: Services) -> None:
        self.svc = svc

    def check(self) -> ReleaseInfo | None:
        self.svc.update_checks += 1
        if isinstance(self.svc.release, Exception):
            raise self.svc.release
        return self.svc.release


class Services:
    def __init__(self) -> None:
        self.identity = IDENT
        self.settings = Settings()
        self.runs: dict[int, list[Any]] = {}
        self.engine_calls: list[tuple[str, bool]] = []
        self.engine_error: BaseException | None = None
        self.result = "ok"
        self.banks = [BankResult("item-a", "ok", added=3), BankResult("item-b", "ok")]
        self.cancel_mid_run = False
        self.saved_timings: list[tuple[str, str, int, int]] = []
        self.link_calls: list[tuple[LinkMode, str | None]] = []
        self.link_runs: list[int] = []
        self.recorded_links: list[tuple[int, str]] = []
        self.purged: list[str] = []
        self.accounts = {"key-x": False, "key-in": True}  # account_key -> included
        self.record_error: Exception | None = None
        self.link_outcome: LinkOutcome | ProviderError = LinkOutcome(LinkMode.NEW, "item-new")
        self.remaining: int | None = 5
        self.applied: list[Any] = []
        self.removed: list[tuple[str, bool]] = []
        self.release: ReleaseInfo | Exception | None = None
        self.update_checks = 0
        self.opened = self.closed = False
        self.open_error: BaseException | None = None
        self.timings_error = False
        self.connections = ["item-a", "item-b"]
        self.remove_errors: dict[str, ProviderError] = {}
        self.backups_deleted: list[str] = []
        self.backup_error: Exception | None = None
        self.calls: list[str] = []
        self.rotation_pending = False
        self.rotate_error: Exception | None = None
        self.rebuild_error: Exception | None = None
        self.rebuilt: list[Sequence[str] | None] = []
        self.import_error: Exception | None = None
        self.imported: list[BankStatus] = [BankStatus("item-u", "Upstream Bank", "ok")]
        self.import_warnings: list[str] = []

    def finish_interrupted_rotation(self) -> bool:
        self.calls.append("finish_rotation")
        assert IDENT.mutex_sync in FakeMutex.held  # done under the sync mutex
        return self.rotation_pending

    def rotate_database_key(self) -> None:
        self.calls.append("rotate")
        if self.rotate_error is not None:
            raise self.rotate_error

    def rebuilder(self) -> Services:
        return self

    def rebuild(self, tables: Sequence[str] | None = None) -> dict[str, int]:
        if self.rebuild_error is not None:
            raise self.rebuild_error
        self.rebuilt.append(tables)
        return {"transactions": 12}

    def import_upstream(self, ini: Path, db: Path, *, secure_delete: bool) -> UpstreamImport:
        self.calls.append(f"import:{ini.name}:{db.name}:{secure_delete}")
        if self.import_error is not None:
            raise self.import_error
        return UpstreamImport(41, list(self.imported), list(self.import_warnings))

    def open(self) -> None:
        self.calls.append("open")
        if self.open_error is not None:
            raise self.open_error
        self.opened = True

    def close(self) -> None:
        self.closed = True

    def begin_run(self, trigger: str, *, refresh: bool) -> int:
        run_id = len(self.runs) + 1
        self.runs[run_id] = [trigger, refresh, "running", None]
        return run_id

    def finish_run(self, run_id: int, result: str, error_summary: str | None) -> None:
        self.runs[run_id][2:] = [result, error_summary]

    def close_interrupted_runs(self) -> int:
        stale = [r for r in self.runs.values() if r[2] == "running"]
        for r in stale:
            r[2:] = ["failed", "interrupted"]
        return len(stale)

    def sync_engine(self, run_id: int) -> Engine:
        return Engine(self, run_id)

    def bank_names(self) -> Mapping[str, str]:
        return {"item-a": "Example Bank"}

    def step_phases(self) -> Mapping[str, str]:
        return {"transactions": "fresh"}

    def step_timings(self) -> Sequence[tuple[str, str, int, int]]:
        return [("item-a", "transactions", 900, 2)]

    def save_step_timings(self, rows: Sequence[tuple[str, str, int, int]]) -> None:
        if self.timings_error:
            raise OSError("disk full")
        self.saved_timings.extend(rows)

    def bank_statuses(self) -> list[BankStatus]:
        return [BankStatus("item-a", "Example Bank", "ok")]

    def link_session(self, run_id: int) -> Link:
        assert self.runs[run_id][2] == "running"  # begun by the worker first
        self.link_runs.append(run_id)
        return Link(self)

    def record_linked_item(self, run_id: int, item_id: str) -> None:
        self.recorded_links.append((run_id, item_id))
        if self.record_error is not None:
            raise self.record_error

    def purge_account(self, account_key: str) -> dict[str, int]:
        assert IDENT.mutex_sync in FakeMutex.held  # under the sync lock
        if account_key not in self.accounts:
            raise AccountNotPurgeableError("unknown account")
        if self.accounts[account_key]:
            raise AccountNotPurgeableError("account is still included")
        self.purged.append(account_key)
        return {"transactions": 42, "balances": 3}

    def connections_remaining(self) -> int | None:
        return self.remaining

    def suggest_matches(self, old: str, new: str) -> list[AccountMatch]:
        return [AccountMatch("key-1", "acc-9", "Checking", "1234", 90)]

    def apply_replacement(self, old: str, new: str, matches: Sequence[AccountMatch]) -> None:
        self.applied.append((old, new, list(matches)))

    def remove_connection(self, item_id: str, *, keep_data: bool) -> None:
        self.removed.append((item_id, keep_data))
        if item_id in self.remove_errors:
            raise self.remove_errors[item_id]

    def connection_ids(self) -> list[str]:
        assert IDENT.mutex_sync in FakeMutex.held  # disconnects run under the sync lock
        return list(self.connections)

    def delete_backups(self) -> list[str]:
        if self.backup_error is not None:
            raise self.backup_error
        self.backups_deleted = ["backup-1.tpbak"]
        return list(self.backups_deleted)

    def update_checker(self) -> Checker:
        return Checker(self)


@pytest.fixture(autouse=True)
def _clean_mutexes() -> Iterator[None]:
    FakeMutex.held.clear()
    yield
    FakeMutex.held.clear()


class Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.svc = Services()
        self.sleeps: list[float] = []
        self.browsed: list[str] = []
        self.now = dt.datetime(2026, 12, 15, 6, 2).astimezone()
        self.env = wm.Env(
            identity=IDENT,
            local_appdata=str(tmp_path),
            mutex=FakeMutex,
            db_lock=lambda p: FakeMutex(str(p)),
            sleep=self.sleeps.append,
            now=lambda: self.now,
            rng=random.Random(1),
            open_browser=self.browsed.append,
            scheduler=lambda ident: self.scheduler,
            worker_path=lambda: r"C:\Apps\acme-worker.exe",
            progress_ticker=False,
        )
        self.status_path = tmp_path / "status.json"
        self.scheduler = FakeScheduler()

    def run(self, *argv: str, status: bool = True) -> int:
        args = list(argv) + (["--status-file", str(self.status_path)] if status else [])
        return wm.run(args, env=self.env, services_factory=lambda env: self.svc)

    def status(self) -> dict[str, Any]:
        d: dict[str, Any] = json.loads(self.status_path.read_text(encoding="utf-8"))
        assert set(d) == set(WorkerStatus("x", 0).__dataclass_fields__)
        return d

    def progress(self) -> Any:
        return parse_progress(IDENT.progress_path(str(self.tmp)).read_text(encoding="utf-8"))


@pytest.fixture
def h(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def test_sync_now_runs_and_shows_100_only_at_the_end(h: Harness) -> None:
    assert h.run("sync", "--trigger", "manual", "--refresh") == ExitCode.OK
    assert h.svc.engine_calls == [("manual", True)]
    assert h.svc.runs == {1: ["manual", True, "ok", None]}
    assert h.sleeps == []  # Sync now never waits
    st = h.status()
    assert st["command"] == "sync" and st["exit_code"] == 0 and st["run_id"] == 1
    assert [b["item_id"] for b in st["banks"]] == ["item-a", "item-b"]
    assert st["banks"][0]["institution_name"] == "Example Bank"
    p = h.progress()
    assert p.run_id == 1 and p.percent == 100.0 and p.state == "done"
    assert {b.state for b in p.banks} == {"done"}
    assert ("item-a", "transactions", 870, 3) in h.svc.saved_timings  # EWMA of 900 and 800
    assert h.svc.update_checks == 1  # daily check after the run
    assert h.svc.opened and h.svc.closed
    assert FakeMutex.held == set()  # both locks released


def test_scheduled_sync_waits_jitter_and_is_classified(h: Harness) -> None:
    assert h.run("sync", "--trigger", "schedule") == ExitCode.OK
    assert len(h.sleeps) == 1 and 0 <= h.sleeps[0] <= sch.JITTER_MAX_S
    assert h.svc.engine_calls == [("schedule", False)]
    h.now = h.now.replace(hour=9)
    assert h.run("sync", "--trigger", "schedule", "--no-jitter", "--refresh") == ExitCode.OK
    assert len(h.sleeps) == 1
    assert h.svc.engine_calls[-1] == ("catch-up", False)  # refresh is never scheduled


def test_pause_skips_automatic_runs_but_not_sync_now(h: Harness) -> None:
    h.svc.settings.set("schedule.paused_until", sch.PAUSED_FOREVER)
    assert h.run("sync", "--trigger", "logon") == ExitCode.SKIPPED_PAUSED
    assert h.status()["message_key"] == wm.MessageKey.SKIPPED_PAUSED
    assert h.svc.runs[1][2:] == ["skipped", "paused"]
    assert h.svc.engine_calls == [] and h.sleeps == []
    assert h.run("sync", "--trigger", "manual") == ExitCode.OK


def test_pause_set_during_jitter_is_honoured(h: Harness) -> None:
    def pause_while_waiting(seconds: float) -> None:
        h.svc.settings.set("schedule.paused_until", sch.PAUSED_FOREVER)

    h.env.sleep = pause_while_waiting
    assert h.run("sync", "--trigger", "wake") == ExitCode.SKIPPED_PAUSED
    assert h.svc.engine_calls == []


def test_second_sync_is_skipped_while_one_runs(h: Harness) -> None:
    other = FakeMutex(IDENT.mutex_sync)
    assert other.acquire()
    assert h.run("sync", "--no-jitter") == ExitCode.SKIPPED_RUNNING
    assert h.svc.runs[1][2:] == ["skipped", "running"]
    assert h.status()["message_key"] == wm.MessageKey.SKIPPED_RUNNING
    other.release()


def test_skip_never_fails_when_the_database_stays_locked(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R5: the running sync may hold the write lock past the busy timeout; the
    second worker still exits skipped_running, not internal_error."""
    import sqlite3

    def locked(*a: Any, **kw: Any) -> int:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(h.svc, "begin_run", locked)
    other = FakeMutex(IDENT.mutex_sync)
    assert other.acquire()
    try:
        assert h.run("sync", "--no-jitter") == ExitCode.SKIPPED_RUNNING
        assert h.status()["message_key"] == wm.MessageKey.SKIPPED_RUNNING
        assert h.status()["run_id"] is None
    finally:
        other.release()


def test_database_lock_alone_also_blocks_and_mutex_is_released(h: Harness) -> None:
    from tallyport.platform.windows import sync_lock_path

    other = FakeMutex(str(sync_lock_path(IDENT, str(h.tmp))))
    assert other.acquire()
    assert h.run("sync") == ExitCode.SKIPPED_RUNNING
    assert IDENT.mutex_sync not in FakeMutex.held
    other.release()


@pytest.mark.parametrize(
    ("result", "code", "state"),
    [
        ("partial", ExitCode.PARTIAL, "done"),
        ("needs_user", ExitCode.NEEDS_USER, "done"),
        ("failed", ExitCode.FAILED, "failed"),
        ("weird", ExitCode.FAILED, "failed"),
    ],
)
def test_run_results_map_to_exit_codes(h: Harness, result: str, code: ExitCode, state: str) -> None:
    h.svc.result = result
    h.svc.banks = [
        BankResult("item-a", "ok"),
        BankResult("item-b", "needs_user", error_code="ITEM_LOGIN_REQUIRED", request_id="req-1"),
        BankResult("item-c", "bogus"),
    ]
    assert h.run("sync") == code
    assert h.svc.runs[1][3] == "ITEM_LOGIN_REQUIRED"
    p = h.progress()
    assert p.state == state
    assert {b.connection_id: b.state for b in p.banks}["item-b"] == "failed"
    st = h.status()
    assert st["banks"][1]["request_id"] == "req-1"


def test_cancel_request_for_this_run(h: Harness) -> None:
    h.svc.cancel_mid_run = True
    request_cancel(IDENT.cancel_path(str(h.tmp)), 1)
    assert h.run("sync") == ExitCode.CANCELLED
    p = h.progress()
    assert p.state == "cancelled" and p.percent < 100
    assert not IDENT.cancel_path(str(h.tmp)).exists()


def test_stale_cancel_from_another_run_is_ignored(h: Harness) -> None:
    h.svc.cancel_mid_run = True
    request_cancel(IDENT.cancel_path(str(h.tmp)), 99)
    assert h.run("sync") == ExitCode.OK


def test_engine_crash_finishes_run_failed_and_releases_locks(h: Harness) -> None:
    h.svc.engine_error = RuntimeError("boom")
    assert h.run("sync") == ExitCode.INTERNAL
    assert h.svc.runs[1][2:] == ["failed", "internal error"]
    assert h.progress().state == "failed"
    assert h.status()["message_key"] == wm.MessageKey.INTERNAL
    assert FakeMutex.held == set()


def test_timings_and_update_check_failures_never_fail_a_run(h: Harness) -> None:
    h.svc.timings_error = True
    h.svc.release = RuntimeError("offline")
    assert h.run("sync") == ExitCode.OK


def test_link_new_bank(h: Harness) -> None:
    assert h.run("link") == ExitCode.OK
    assert h.svc.link_calls == [(LinkMode.NEW, None)]
    assert h.browsed and h.status()["item_id"] == "item-new"
    assert FakeMutex.held == set()


def test_link_refused_when_no_slots_left(h: Harness) -> None:
    h.svc.remaining = 0
    assert h.run("link") == ExitCode.BUDGET_EXHAUSTED
    assert h.svc.link_calls == []
    assert h.run("replace", "--old-item", "item-a") == ExitCode.BUDGET_EXHAUSTED
    h.svc.remaining = None  # provider with no fixed limit
    assert h.run("link") == ExitCode.OK


def test_link_abandoned_and_failed(h: Harness) -> None:
    h.svc.link_outcome = LinkOutcome(LinkMode.NEW, None, exit_status="requires_credentials")
    assert h.run("link") == ExitCode.LINK_ABANDONED
    assert h.status()["message_key"] == wm.MessageKey.LINK_ABANDONED
    assert h.status()["banks"] == []
    h.svc.link_outcome = ProviderError("/link/token/get", "LINK_EXPIRED", request_id="r9")
    assert h.run("link") == ExitCode.LINK_ABANDONED
    assert h.status()["banks"][0]["request_id"] == "r9"
    h.svc.link_outcome = LinkOutcome(LinkMode.NEW, None, error_code="INTERNAL_SERVER_ERROR")
    assert h.run("link") == ExitCode.FAILED  # an Item may exist: not "abandoned"
    assert h.status()["message_key"] == wm.MessageKey.LINK_FAILED
    h.svc.link_outcome = ProviderError("/link/token/create", "INVALID_API_KEYS")
    assert h.run("link") == ExitCode.INTERNAL
    assert len(h.svc.link_calls) == 4  # never retried


def test_relogin_and_update_accounts(h: Harness) -> None:
    h.svc.link_outcome = LinkOutcome(LinkMode.RELOGIN, "item-a")
    assert h.run("relogin", "--item", "item-a") == ExitCode.OK
    assert h.run("update-accounts", "--item", "item-a") == ExitCode.OK
    assert h.svc.link_calls == [
        (LinkMode.RELOGIN, "item-a"),
        (LinkMode.UPDATE_ACCOUNTS, "item-a"),
    ]
    h.svc.remaining = 0  # update mode creates no Item: never blocked by the budget
    assert h.run("relogin", "--item", "item-a") == ExitCode.OK


def test_connection_commands_wait_for_a_running_sync(h: Harness) -> None:
    other = FakeMutex(IDENT.mutex_sync)
    other.acquire()
    assert h.run("relogin", "--item", "item-a") == ExitCode.SKIPPED_RUNNING
    assert h.status()["message_key"] == wm.MessageKey.BUSY
    assert h.svc.link_calls == []
    other.release()


def test_replace_then_apply(h: Harness) -> None:
    h.svc.link_outcome = LinkOutcome(LinkMode.REPLACE, "item-new")
    assert h.run("replace", "--old-item", "item-a") == ExitCode.OK
    st = h.status()
    assert st["item_id"] == "item-new"
    assert st["account_matches"][0]["old_account_key"] == "key-1"

    matches = h.tmp / "matches.json"
    matches.write_text(json.dumps({"matches": st["account_matches"]}), encoding="utf-8")
    args = ["replace-apply", "--old-item", "item-a", "--new-item", "item-new"]
    assert h.run(*args, "--matches-file", str(matches)) == ExitCode.OK
    assert h.svc.applied[0][2][0] == AccountMatch("key-1", "acc-9", "Checking", "1234", 90)

    h.svc.link_outcome = LinkOutcome(LinkMode.REPLACE, None)
    assert h.run("replace", "--old-item", "item-a") == ExitCode.LINK_ABANDONED
    assert h.status()["account_matches"] == []


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        json.dumps([{"old_account_key": "k"}]),
        json.dumps(
            [
                {"old_account_key": "a", "new_account_id": "x"},
                {"old_account_key": "b", "new_account_id": "x"},
            ]
        ),
        json.dumps(
            [
                {"old_account_key": "a", "new_account_id": None},
                {"old_account_key": "a", "new_account_id": "y"},
            ]
        ),
    ],
)
def test_bad_matches_files_are_usage_errors(h: Harness, content: str) -> None:
    matches = h.tmp / "m.json"
    matches.write_text(content, encoding="utf-8")
    args = ["replace-apply", "--old-item", "a", "--new-item", "b", "--matches-file", str(matches)]
    assert h.run(*args) == ExitCode.USAGE
    assert h.svc.applied == []


def test_remove_status_and_check_update(h: Harness) -> None:
    assert h.run("remove", "--item", "item-a", "--keep-data") == ExitCode.OK
    assert h.svc.removed == [("item-a", True)]
    assert h.run("status") == ExitCode.OK
    assert h.status()["banks"][0]["health"] == "ok"
    assert h.run("check-update") == ExitCode.OK
    assert h.status()["update_available"] is None
    h.svc.release = ReleaseInfo(
        "1.2.0", "https://github.com/o/r", dt.datetime(2026, 1, 1), None, ""
    )
    assert h.run("check-update") == ExitCode.OK
    st = h.status()
    assert st["update_available"] == "1.2.0" and st["message_key"] == wm.MessageKey.UPDATE_AVAILABLE


@pytest.mark.parametrize(
    "argv",
    [[], ["frobnicate"], ["relogin"], ["sync", "--trigger", "nope"], ["sync", "-h"]],
)
def test_bad_arguments_exit_usage_without_printing(
    h: Harness, argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert h.run(*argv, status=False) == ExitCode.USAGE
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""


def test_usage_error_still_writes_status_when_known(h: Harness) -> None:
    missing = h.tmp / "missing.json"
    args = ["replace-apply", "--old-item", "a", "--new-item", "b", "--matches-file", str(missing)]
    assert h.run(*args) == ExitCode.USAGE
    assert h.status()["message_key"] == wm.MessageKey.USAGE


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (SecretUnavailable("x"), ExitCode.SECRETS_UNAVAILABLE),
        (KeyMissing("x"), ExitCode.SECRETS_UNAVAILABLE),
        (SchemaTooNew("x"), ExitCode.SCHEMA_TOO_NEW),
        (RuntimeError("x"), ExitCode.INTERNAL),
    ],
)
def test_startup_errors_map_to_exit_codes(h: Harness, error: Exception, code: ExitCode) -> None:
    h.svc.open_error = error
    assert h.run("status") == code
    assert h.status()["exit_code"] == code
    assert h.svc.closed


def test_close_failure_is_logged_not_raised(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    def bad_close() -> None:
        raise OSError("x")

    monkeypatch.setattr(h.svc, "close", bad_close)
    assert h.run("status") == ExitCode.OK


def test_default_services_are_the_real_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tallyport.testing.fakes import MemorySecretStore
    from tallyport.worker import wiring

    store = MemorySecretStore()
    monkeypatch.setattr(wiring, "secret_store", lambda ident: store)  # never the real vault
    env = wm.Env(identity=IDENT, local_appdata=str(tmp_path))
    services = wm.default_services(env)
    assert isinstance(services, wiring.RealWorkerServices)
    assert services.store is store and services.local_appdata == str(tmp_path)


def test_message_keys_are_glossary_style() -> None:
    keys = wm.MessageKey.all()
    assert len(keys) >= 10 and all(k.startswith("worker.") for k in keys)


def test_setup_logging_fallback_replaces_missing_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_module(name: str) -> Any:
        raise ImportError(name)

    monkeypatch.setattr(wm.importlib, "import_module", no_module)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    wm.setup_logging()
    assert sys.stdout is not None and sys.stderr is not None
    print("a stray print must not crash a windowed build")
    sys.stdout.close()
    sys.stderr.close()


def test_setup_logging_uses_the_secrets_lane_when_present(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []
    fake = types.SimpleNamespace(setup_logging=called.append)
    monkeypatch.setattr(wm.importlib, "import_module", lambda name: fake)
    wm.setup_logging()
    assert called == ["worker"]


def test_main_sets_up_logging_first(monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    monkeypatch.setattr(wm, "setup_logging", lambda: order.append("log"))
    monkeypatch.setattr(wm, "_log_startup", lambda: order.append("startup"))
    monkeypatch.setattr(wm, "run", lambda: order.append("run") or 0)
    assert wm.main() == 0
    assert order == ["log", "startup", "run"]


def test_log_startup_measures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        wm, "process_started_at", lambda: dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1)
    )
    wm._log_startup()
    monkeypatch.setattr(wm, "process_started_at", lambda: None)
    wm._log_startup()


def test_open_browser_uses_webbrowser(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(wm.webbrowser, "open", lambda url: opened.append(url) or True)
    wm._open_browser("http://127.0.0.1:1/x")
    assert opened == ["http://127.0.0.1:1/x"]


def test_interrupted_rotation_is_settled_before_the_database_opens(h: Harness) -> None:
    h.svc.rotation_pending = True
    assert h.run("status") == ExitCode.OK
    assert h.svc.calls[:2] == ["finish_rotation", "open"]
    assert FakeMutex.held == set()


def test_interrupted_rotation_check_skipped_while_a_sync_runs(h: Harness) -> None:
    other = FakeMutex(IDENT.mutex_sync)
    other.acquire()
    assert h.run("status") == ExitCode.OK
    assert "finish_rotation" not in h.svc.calls
    other.release()


def test_rotation_errors_needing_recovery_map_to_secrets_unavailable(h: Harness) -> None:
    def broken() -> bool:
        raise SecretUnavailable("no key opens the file")

    h.svc.finish_interrupted_rotation = broken  # type: ignore[method-assign]
    assert h.run("status") == ExitCode.SECRETS_UNAVAILABLE
    assert FakeMutex.held == set()


def test_rotate_key(h: Harness) -> None:
    assert h.run("rotate-key") == ExitCode.OK
    assert h.status()["message_key"] == wm.MessageKey.KEY_ROTATED
    assert "rotate" in h.svc.calls
    h.svc.rotate_error = DatabaseInUseError()
    assert h.run("rotate-key") == ExitCode.FAILED
    assert h.status()["message_key"] == wm.MessageKey.DATABASE_IN_USE
    h.svc.rotate_error = KeyRotationError()
    assert h.run("rotate-key") == ExitCode.FAILED
    assert h.status()["message_key"] == wm.MessageKey.KEY_ROTATION_FAILED
    assert FakeMutex.held == set()


def test_rotate_key_never_waits_for_a_sync(h: Harness) -> None:
    other = FakeMutex(IDENT.mutex_sync)
    other.acquire()
    assert h.run("rotate-key") == ExitCode.SKIPPED_RUNNING
    assert "rotate" not in h.svc.calls
    other.release()


def test_rebuild(h: Harness) -> None:
    assert h.run("rebuild") == ExitCode.OK
    assert h.run("rebuild", "--tables", "transactions, balances") == ExitCode.OK
    assert h.svc.rebuilt == [None, ["transactions", "balances"]]
    assert h.status()["message_key"] == wm.MessageKey.REBUILT
    assert h.run("rebuild", "--tables", " , ") == ExitCode.USAGE
    h.svc.rebuild_error = ValueError("unknown table nope")
    assert h.run("rebuild", "--tables", "nope") == ExitCode.USAGE
    assert h.status()["command"] == "rebuild"
    assert FakeMutex.held == set()


def test_rebuild_waits_its_turn_behind_a_sync(h: Harness) -> None:
    other = FakeMutex(IDENT.mutex_sync)
    other.acquire()
    assert h.run("rebuild") == ExitCode.SKIPPED_RUNNING
    assert h.svc.rebuilt == []
    other.release()


def test_import_upstream(h: Harness) -> None:
    ini, db = h.tmp / "plaid.ini", h.tmp / "transactions.db"
    ini.write_text("[x]", encoding="utf-8")
    db.write_bytes(b"")
    args = ["import-upstream", "--ini", str(ini), "--db", str(db)]
    assert h.run(*args, "--secure-delete") == ExitCode.OK
    assert "import:plaid.ini:transactions.db:True" in h.svc.calls
    st = h.status()
    assert st["banks"][0]["item_id"] == "item-u" and st["message_key"] == wm.MessageKey.IMPORTED
    assert st["run_id"] == 41
    h.svc.import_warnings = ["not_deleted:plaid.ini.bkp", "skipped_unknown_table"]
    assert h.run(*args, "--secure-delete") == ExitCode.OK
    assert h.status()["message_key"] == wm.MessageKey.IMPORTED_LEFTOVERS
    h.svc.import_warnings = []
    h.svc.imported.append(BankStatus("item-v", "Other", "login_required", "ITEM_LOGIN_REQUIRED"))
    assert h.run(*args) == ExitCode.NEEDS_USER
    h.svc.import_error = ImportFailedError()
    assert h.run(*args) == ExitCode.FAILED
    assert h.status()["message_key"] == wm.MessageKey.IMPORT_FAILED
    assert FakeMutex.held == set()


def test_import_upstream_missing_files_are_usage_errors(h: Harness) -> None:
    args = ["import-upstream", "--ini", str(h.tmp / "no.ini"), "--db", str(h.tmp / "no.db")]
    assert h.run(*args) == ExitCode.USAGE
    assert not any(c.startswith("import:") for c in h.svc.calls)
    assert h.run("import-upstream", "--ini", "x") == ExitCode.USAGE


def test_link_commands_own_their_run(h: Harness) -> None:
    assert h.run("link") == ExitCode.OK
    assert h.svc.link_runs == [1]
    assert h.svc.runs[1] == ["link", False, "ok", None]
    assert h.status()["run_id"] == 1

    h.svc.link_outcome = LinkOutcome(LinkMode.RELOGIN, None, exit_status="requires_credentials")
    assert h.run("relogin", "--item", "item-a") == ExitCode.LINK_ABANDONED
    assert h.svc.runs[2] == ["link", False, "cancelled", "requires_credentials"]
    assert h.status()["run_id"] == 2

    h.svc.link_outcome = LinkOutcome(
        LinkMode.UPDATE_ACCOUNTS, None, error_code="INTERNAL_SERVER_ERROR"
    )
    assert h.run("update-accounts", "--item", "item-a") == ExitCode.FAILED
    assert h.svc.runs[3][2:] == ["failed", "INTERNAL_SERVER_ERROR"]

    h.svc.link_outcome = ProviderError("/link/token/get", "LINK_EXPIRED")
    assert h.run("replace", "--old-item", "item-a") == ExitCode.LINK_ABANDONED
    assert h.svc.runs[4][2:] == ["cancelled", "LINK_EXPIRED"]

    h.svc.link_outcome = ProviderError("/link/token/create", "INVALID_API_KEYS")
    assert h.run("link") == ExitCode.INTERNAL
    assert h.svc.runs[5][2:] == ["failed", "INVALID_API_KEYS"]

    h.svc.link_outcome = RuntimeError("crash")  # type: ignore[assignment]
    assert h.run("link") == ExitCode.INTERNAL
    assert h.svc.runs[6][2:] == ["failed", "internal error"]
    assert all(r[2] != "running" for r in h.svc.runs.values())  # every run finished


def test_budget_refusal_begins_no_run(h: Harness) -> None:
    h.svc.remaining = 0
    assert h.run("link") == ExitCode.BUDGET_EXHAUSTED
    assert h.svc.runs == {}


# --- installer commands (contract v4) ---------------------------------------------------


class RefusingScheduler(FakeScheduler):
    def register(self, schedule: Any, worker_path: str) -> None:
        from tallyport.platform.windows import SchedulerError

        raise SchedulerError("schtasks /create failed with exit 1")

    def unregister(self) -> bool:
        from tallyport.platform.windows import SchedulerError

        raise SchedulerError("schtasks /delete failed with exit 5")


def test_register_task_uses_settings(h: Harness) -> None:
    h.svc.settings.set("schedule.times", ["07:15"])
    assert h.run("register-task") == ExitCode.OK
    assert h.scheduler.schedule is not None
    assert h.scheduler.schedule.times == (dt.time(7, 15),)
    assert h.scheduler.worker_path == r"C:\Apps\acme-worker.exe"
    assert h.status()["message_key"] == wm.MessageKey.TASK_REGISTERED
    assert h.svc.closed


@pytest.mark.parametrize("error", [KeyMissing("x"), SchemaTooNew("x"), FileNotFoundError("db")])
def test_register_task_before_the_database_exists_uses_defaults(
    h: Harness, error: Exception
) -> None:
    h.svc.open_error = error
    assert h.run("register-task") == ExitCode.OK
    assert h.scheduler.schedule is not None
    assert len(h.scheduler.schedule.times) == 4  # D5 defaults


def test_register_task_with_broken_times_falls_back_to_defaults(h: Harness) -> None:
    h.svc.settings.set("schedule.times", ["junk"])
    assert h.run("register-task") == ExitCode.OK
    assert h.scheduler.schedule is not None and len(h.scheduler.schedule.times) == 4


def test_register_task_failures(h: Harness) -> None:
    h.scheduler = RefusingScheduler()
    assert h.run("register-task") == ExitCode.FAILED
    assert h.status()["message_key"] == wm.MessageKey.TASK_FAILED
    h.env.worker_path = lambda: None  # running from source
    assert h.run("register-task") == ExitCode.USAGE


def test_unregister_task_succeeds_when_absent_and_needs_no_database(h: Harness) -> None:
    h.svc.open_error = KeyMissing("x")
    assert h.run("unregister-task") == ExitCode.OK  # nothing registered: still OK
    h.scheduler.register(sch.schedule_from_settings(h.svc.settings), "w.exe")
    assert h.run("unregister-task") == ExitCode.OK
    assert not h.scheduler.is_registered()
    assert h.status()["message_key"] == wm.MessageKey.TASK_UNREGISTERED
    assert not h.svc.opened
    h.scheduler = RefusingScheduler()
    assert h.run("unregister-task") == ExitCode.FAILED


def test_uninstall_cleanup_by_default_touches_no_bank_and_no_backup(h: Harness) -> None:
    h.scheduler.register(sch.schedule_from_settings(h.svc.settings), "w.exe")
    assert h.run("uninstall-cleanup") == ExitCode.OK
    assert not h.scheduler.is_registered()
    assert h.svc.removed == [] and h.svc.backups_deleted == []
    assert not h.svc.opened  # nothing asked of the database
    assert h.status()["message_key"] == wm.MessageKey.CLEANUP_DONE


def test_uninstall_cleanup_disconnects_and_deletes_when_ticked(h: Harness) -> None:
    h.svc.remove_errors = {"item-b": ProviderError("/item/remove", "ITEM_NOT_FOUND")}
    assert h.run("uninstall-cleanup", "--disconnect-banks", "--delete-backups") == ExitCode.OK
    assert h.svc.removed == [("item-a", True), ("item-b", True)]
    assert h.svc.backups_deleted == ["backup-1.tpbak"]
    assert [b["health"] for b in h.status()["banks"]] == ["disconnected", "disconnected"]
    assert FakeMutex.held == set() and h.svc.closed


def test_uninstall_cleanup_partial_failures(h: Harness) -> None:
    h.svc.remove_errors = {
        "item-a": ProviderError("/item/remove", "INTERNAL_SERVER_ERROR", request_id="r1")
    }
    assert h.run("uninstall-cleanup", "--disconnect-banks") == ExitCode.PARTIAL
    st = h.status()
    assert st["message_key"] == wm.MessageKey.CLEANUP_PARTIAL
    assert st["banks"][0]["error_code"] == "INTERNAL_SERVER_ERROR"
    assert st["banks"][0]["request_id"] == "r1"
    assert [r[0] for r in h.svc.removed] == ["item-a", "item-b"]  # one try each, never retried

    h.svc.remove_errors = {}
    h.svc.backup_error = OSError("locked")
    assert h.run("uninstall-cleanup", "--delete-backups") == ExitCode.PARTIAL


def test_uninstall_cleanup_when_database_or_task_unavailable(h: Harness) -> None:
    h.svc.open_error = KeyMissing("x")
    assert h.run("uninstall-cleanup", "--disconnect-banks") == ExitCode.PARTIAL
    assert h.svc.removed == []
    h.scheduler = RefusingScheduler()
    assert h.run("uninstall-cleanup", "--disconnect-banks") == ExitCode.FAILED
    h.svc.open_error = None
    assert h.run("uninstall-cleanup") == ExitCode.FAILED


def test_uninstall_cleanup_waits_for_a_running_sync(h: Harness) -> None:
    other = FakeMutex(IDENT.mutex_sync)
    other.acquire()
    assert h.run("uninstall-cleanup", "--disconnect-banks") == ExitCode.PARTIAL
    assert h.svc.removed == []
    other.release()


def test_registry_defaults_store() -> None:
    d = wm.RegistryDefaults()
    assert d.get("schedule.at_logon") is True
    with pytest.raises(RuntimeError):
        d.set("schedule.at_logon", False)
    d.restore_defaults()
    assert d.export() == {} and d.import_({"a": 1}) == ["a"]


def test_frozen_worker_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert wm._frozen_worker_path() is None
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert wm._frozen_worker_path() == sys.executable


@pytest.mark.parametrize("code", ["LINK_NOT_SAVED", "LINK_MAY_EXIST"])
def test_link_failures_that_may_leave_an_item_are_failed(h: Harness, code: str) -> None:
    h.svc.link_outcome = LinkOutcome(LinkMode.NEW, None, error_code=code)
    assert h.run("link") == ExitCode.FAILED
    st = h.status()
    assert st["message_key"] == wm.MessageKey.LINK_FAILED
    assert st["banks"][0]["error_code"] == code
    assert len(h.svc.link_calls) == 1  # never linked again


def test_link_record_failed_is_recorded_again_once(h: Harness) -> None:
    h.svc.link_outcome = LinkOutcome(LinkMode.NEW, "item-new", error_code="LINK_RECORD_FAILED")
    assert h.run("link") == ExitCode.OK
    assert h.svc.recorded_links == [(1, "item-new")]
    assert h.svc.runs[1][2:] == ["ok", None]
    assert h.status()["item_id"] == "item-new"
    assert len(h.svc.link_calls) == 1


def test_link_record_failed_twice_is_reported_not_relinked(h: Harness) -> None:
    h.svc.link_outcome = LinkOutcome(
        LinkMode.NEW, "item-new", error_code="LINK_RECORD_FAILED", request_id="r5"
    )
    h.svc.record_error = RuntimeError("database locked")
    assert h.run("link") == ExitCode.FAILED
    st = h.status()
    assert st["message_key"] == wm.MessageKey.LINK_RECORD_FAILED
    assert st["item_id"] == "item-new"
    assert st["banks"][0]["error_code"] == "LINK_RECORD_FAILED"
    assert h.svc.recorded_links == [(1, "item-new")]  # one more try, no more
    assert h.svc.runs[1][2:] == ["failed", "LINK_RECORD_FAILED"]
    assert len(h.svc.link_calls) == 1  # never linked again
    assert FakeMutex.held == set()


def test_purge_account(h: Harness, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    assert h.run("purge-account", "--account-key", "key-x") == ExitCode.OK
    assert h.svc.purged == ["key-x"]
    assert h.status()["message_key"] == wm.MessageKey.ACCOUNT_PURGED
    assert "transactions=42" in caplog.text
    assert FakeMutex.held == set()


@pytest.mark.parametrize("key", ["key-in", "key-nope"])
def test_purge_account_refuses_included_or_unknown(h: Harness, key: str) -> None:
    assert h.run("purge-account", "--account-key", key) == ExitCode.USAGE
    assert h.status()["command"] == "purge-account"
    assert h.svc.purged == []
    assert h.run("purge-account") == ExitCode.USAGE


def test_purge_account_waits_its_turn_behind_a_sync(h: Harness) -> None:
    other = FakeMutex(IDENT.mutex_sync)
    other.acquire()
    assert h.run("purge-account", "--account-key", "key-x") == ExitCode.SKIPPED_RUNNING
    assert h.svc.purged == []
    other.release()


def test_a_run_left_running_by_a_killed_worker_is_closed(h: Harness) -> None:
    """A worker killed mid-run leaves its sync_runs row running, and the tray showed
    "running since" for good. The next worker that holds the locks closes it."""
    h.svc.runs[1] = ["manual", False, "running", None]  # the killed worker's run
    other = FakeMutex(IDENT.mutex_sync)
    assert other.acquire()
    assert h.run("sync", "--no-jitter") == ExitCode.SKIPPED_RUNNING
    assert h.svc.runs[1][2:] == ["running", None]  # without the locks: left alone
    other.release()
    assert h.run("sync", "--no-jitter") == ExitCode.OK
    assert h.svc.runs[1][2:] == ["failed", "interrupted"]
    assert all(r[2] != "running" for r in h.svc.runs.values())
