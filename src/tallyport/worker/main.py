# SPDX-License-Identifier: Apache-2.0
"""`<app-id>-worker.exe <command>`: the headless worker (M4; contracts.worker).

Windowed build, so nothing goes to a console (rule 19): logging is set up first,
argparse never prints, and results go to the exit code (`ExitCode`), the database,
progress.json and, when asked, `--status-file` (`WorkerStatus`, temp file + rename).

Sync runs follow the plan's Scheduling section:

1. Automatic runs while Pause syncing is on are logged "skipped: paused" (exit 5).
   Sync now and the first sync after a link are explicit and run anyway.
2. Automatic runs wait 0-5 minutes at random (jitter), unless `--no-jitter`.
3. One sync at a time: the named mutex `Identity.mutex_sync` plus the database lock
   file. A run that finds either held is logged "skipped" (exit 4).
4. The worker begins the run, writes progress.json from the first frame, watches
   cancel.request, lets the engine commit bank by bank, saves the learned step
   timings, finishes the run, and only then shows 100%.
5. After the run, the daily release check (at most once a day; never fails a run).

Commands that change connections (link, relogin, update-accounts, replace,
replace-apply, remove) take the same locks, waiting up to two minutes for a running
sync to end, so Plaid data still has one writer at a time (rule 21).

Database maintenance also holds the sync mutex: `rotate-key` (no waiting: exit 4 if a
sync runs), `rebuild` and `import-upstream`. Before the database opens, every command
settles a key rotation a crash interrupted (contract v3).
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib
import json
import logging
import os
import random
import sys
import time
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, NoReturn

from tallyport import __version__, branding
from tallyport.contracts.platform import NamedMutex, Scheduler, SecretUnavailable
from tallyport.contracts.products import ErrorAction, classify
from tallyport.contracts.provider import ProviderError
from tallyport.contracts.services import LinkMode, LinkOutcome
from tallyport.contracts.settings import BY_KEY, Group
from tallyport.contracts.worker import (
    AccountMatch,
    BankStatus,
    Command,
    ExitCode,
    ProgressState,
    RunResult,
    Trigger,
    WorkerStatus,
)
from tallyport.platform.windows import (
    FileLock,
    SchedulerError,
    TaskScheduler,
    WindowsMutex,
    process_started_at,
    sync_lock_path,
)
from tallyport.storage.cipher import WrongKeyError
from tallyport.storage.keys import KeyInvalid, KeyMissing
from tallyport.storage.migrator import SchemaTooNew
from tallyport.worker import schedule as sch
from tallyport.worker.cancel import FileCancel
from tallyport.worker.files import write_atomic
from tallyport.worker.progress import ProgressFile
from tallyport.worker.services import (
    AccountNotPurgeableError,
    DatabaseInUseError,
    ImportFailedError,
    KeyRotationError,
    WorkerServices,
)
from tallyport.worker.timings import StepTimings

log = logging.getLogger(__name__)

# Lane C's outcome when the access token is saved but the connection could not be
# recorded in the database: the outcome carries the new item_id (R3).
LINK_RECORD_FAILED: Final = "LINK_RECORD_FAILED"
LOCK_WAIT_S: Final = 120.0  # connection commands wait this long for a running sync
PROCESS_NAME: Final = "worker"
# Lane B's log setup, named from this package so no app name is written here (rule 25).
LOGSETUP_MODULE: Final = __name__.split(".")[0] + ".secrets.logsetup"

RESULT_EXIT: Final = {
    RunResult.OK: ExitCode.OK,
    RunResult.PARTIAL: ExitCode.PARTIAL,
    RunResult.FAILED: ExitCode.FAILED,
    RunResult.NEEDS_USER: ExitCode.NEEDS_USER,
    RunResult.CANCELLED: ExitCode.CANCELLED,
    RunResult.SKIPPED: ExitCode.SKIPPED_RUNNING,
}
BANK_PROGRESS_STATE: Final = {
    RunResult.OK: ProgressState.DONE,
    RunResult.CANCELLED: ProgressState.CANCELLED,
}


class MessageKey:
    """Glossary keys the tray shows for a status file (rule 22: the text lives in the
    glossary, lane E). Kept together so lane E can check every one is defined."""

    SKIPPED_RUNNING = "worker.skipped_running"
    SKIPPED_PAUSED = "worker.skipped_paused"
    BUSY = "worker.busy"
    LINK_ABANDONED = "worker.link_abandoned"
    LINK_FAILED = "worker.link_failed"
    LINK_RECORD_FAILED = "worker.link_record_failed"
    ACCOUNT_PURGED = "worker.account_purged"
    BUDGET_EXHAUSTED = "worker.budget_exhausted"
    SECRETS_UNAVAILABLE = "worker.secrets_unavailable"
    SCHEMA_TOO_NEW = "worker.schema_too_new"
    USAGE = "worker.usage"
    INTERNAL = "worker.internal_error"
    UPDATE_AVAILABLE = "worker.update_available"
    UP_TO_DATE = "worker.up_to_date"
    KEY_ROTATED = "worker.key_rotated"
    KEY_ROTATION_FAILED = "worker.key_rotation_failed"
    DATABASE_IN_USE = "worker.database_in_use"
    REBUILT = "worker.rebuilt"
    IMPORTED = "worker.imported"
    IMPORT_FAILED = "worker.import_failed"
    TASK_REGISTERED = "worker.task_registered"
    TASK_UNREGISTERED = "worker.task_unregistered"
    TASK_FAILED = "worker.task_failed"
    CLEANUP_DONE = "worker.uninstall_cleanup_done"
    CLEANUP_PARTIAL = "worker.uninstall_cleanup_partial"
    IMPORTED_LEFTOVERS = "worker.imported_leftovers_not_deleted"

    @classmethod
    def all(cls) -> frozenset[str]:
        return frozenset(v for k, v in vars(cls).items() if k.isupper())


def _bank_state(result: str) -> str:
    try:
        return str(BANK_PROGRESS_STATE.get(RunResult(result), ProgressState.FAILED))
    except ValueError:
        return str(ProgressState.FAILED)


def _frozen_worker_path() -> str | None:
    """The packed worker's own path; None when running from source (a task pointing
    at python.exe would run nothing useful)."""
    return sys.executable if getattr(sys, "frozen", False) else None


def _open_browser(url: str) -> None:
    webbrowser.open(url)  # os.startfile on Windows: no console window


class UsageError(Exception):
    """Bad arguments. Never printed: windowed builds have no console."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise UsageError(message)

    def exit(self, status: int = 0, message: str | None = None) -> NoReturn:
        raise UsageError(message or f"exit {status}")


def _table_list(text: str) -> list[str]:
    tables = [t.strip() for t in text.split(",") if t.strip()]
    if not tables:
        raise argparse.ArgumentTypeError("--tables needs at least one table name")
    return tables


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="worker", add_help=False)
    sub = p.add_subparsers(dest="command", required=True, parser_class=_Parser)

    def cmd(c: Command) -> argparse.ArgumentParser:
        s = sub.add_parser(c.value, add_help=False)
        s.add_argument("--status-file", type=Path)
        return s

    s = cmd(Command.SYNC)
    s.add_argument("--trigger", choices=[t.value for t in Trigger], default=Trigger.MANUAL.value)
    s.add_argument("--refresh", action="store_true")
    s.add_argument("--no-jitter", action="store_true")
    cmd(Command.LINK)
    for c in (Command.RELOGIN, Command.UPDATE_ACCOUNTS):
        cmd(c).add_argument("--item", required=True)
    cmd(Command.REPLACE).add_argument("--old-item", required=True)
    s = cmd(Command.REPLACE_APPLY)
    s.add_argument("--old-item", required=True)
    s.add_argument("--new-item", required=True)
    s.add_argument("--matches-file", type=Path, required=True)
    s = cmd(Command.REMOVE)
    s.add_argument("--item", required=True)
    s.add_argument("--keep-data", action="store_true")
    cmd(Command.STATUS)
    cmd(Command.CHECK_UPDATE)
    cmd(Command.ROTATE_KEY)
    cmd(Command.REBUILD).add_argument("--tables", type=_table_list)
    s = cmd(Command.IMPORT_UPSTREAM)
    s.add_argument("--ini", type=Path, required=True)
    s.add_argument("--db", type=Path, required=True)
    s.add_argument("--secure-delete", action="store_true")
    cmd(Command.PURGE_ACCOUNT).add_argument("--account-key", required=True)
    cmd(Command.REGISTER_TASK)
    cmd(Command.UNREGISTER_TASK)
    s = cmd(Command.UNINSTALL_CLEANUP)
    s.add_argument("--disconnect-banks", action="store_true")
    s.add_argument("--delete-backups", action="store_true")
    return p


@dataclass
class Env:
    """Everything platform- or time-dependent, so tests run without Windows objects."""

    identity: branding.Identity = field(default_factory=branding.identity)
    local_appdata: str | None = None
    mutex: Callable[[str], NamedMutex] = WindowsMutex
    db_lock: Callable[[Path], NamedMutex] = FileLock
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], dt.datetime] = lambda: dt.datetime.now().astimezone()
    rng: random.Random = field(default_factory=random.SystemRandom)
    open_browser: Callable[[str], None] = _open_browser
    progress_ticker: bool = True
    clock: Callable[[], float] = time.monotonic
    scheduler: Callable[[branding.Identity], Scheduler] = TaskScheduler
    worker_path: Callable[[], str | None] = _frozen_worker_path


@dataclass
class Outcome:
    code: ExitCode
    status: WorkerStatus


class _Locks:
    """The sync mutex plus the database lock, both or neither."""

    def __init__(self, env: Env) -> None:
        self._mutex = env.mutex(env.identity.mutex_sync)
        self._file = env.db_lock(sync_lock_path(env.identity, env.local_appdata))

    def acquire(self, timeout_s: float) -> bool:
        if not self._mutex.acquire(timeout_s):
            return False
        if self._file.acquire(timeout_s):
            return True
        self._mutex.release()
        return False

    def release(self) -> None:
        self._file.release()
        self._mutex.release()


class Worker:
    def __init__(self, services: WorkerServices, env: Env) -> None:
        self.s = services
        self.env = env

    def _status(self, command: Command, code: ExitCode, **kw: Any) -> Outcome:
        return Outcome(code, WorkerStatus(command=command.value, exit_code=int(code), **kw))

    # --- sync ----------------------------------------------------------------------------
    def _paused(self) -> bool:
        return sch.is_paused(
            str(self.s.settings.get("schedule.paused_until") or ""), self.env.now()
        )

    def _skip(self, trigger: str, refresh: bool, reason: str) -> int | None:
        """Log the skipped run in sync_runs. Never fails: the sync that holds the locks
        may keep the database busy past the timeout, and a skip is still a skip (R5)."""
        try:
            run_id = self.s.begin_run(trigger, refresh=refresh)
            self.s.finish_run(run_id, RunResult.SKIPPED.value, reason)
        except Exception as ex:
            log.warning("sync skipped (%s); not recorded: %s", reason, type(ex).__name__)
            return None
        log.info("sync %s skipped: %s", run_id, reason)
        return run_id

    def _times(self) -> list[dt.time]:
        try:
            return sch.parse_times(self.s.settings.get("schedule.times"))
        except ValueError:
            return []

    def sync(self, args: argparse.Namespace) -> Outcome:
        trigger = sch.classify_trigger(args.trigger, self.env.now(), self._times())
        refresh = bool(args.refresh)
        if refresh and trigger != Trigger.MANUAL:
            log.warning("bank refresh is only for Sync now; ignored for %s", trigger)
            refresh = False  # cost guard: refresh is never scheduled
        automatic = sch.is_automatic(trigger)
        if automatic and self._paused():
            run_id = self._skip(trigger, refresh, "paused")
            return self._status(
                Command.SYNC,
                ExitCode.SKIPPED_PAUSED,
                run_id=run_id,
                message_key=MessageKey.SKIPPED_PAUSED,
            )
        if not args.no_jitter:
            wait = sch.jitter_seconds(trigger, self.env.rng)
            if wait > 0:
                log.info("waiting %.0f s before an automatic sync", wait)
                self.env.sleep(wait)
                if automatic and self._paused():
                    run_id = self._skip(trigger, refresh, "paused")
                    return self._status(
                        Command.SYNC,
                        ExitCode.SKIPPED_PAUSED,
                        run_id=run_id,
                        message_key=MessageKey.SKIPPED_PAUSED,
                    )
        locks = _Locks(self.env)
        if not locks.acquire(0.0):
            run_id = self._skip(trigger, refresh, "running")
            return self._status(
                Command.SYNC,
                ExitCode.SKIPPED_RUNNING,
                run_id=run_id,
                message_key=MessageKey.SKIPPED_RUNNING,
            )
        try:
            self._close_interrupted()
            outcome = self._run_sync(trigger, refresh)
        finally:
            locks.release()
        self._daily_update_check()
        return outcome

    def _run_sync(self, trigger: str, refresh: bool) -> Outcome:
        ident, appdata = self.env.identity, self.env.local_appdata
        run_id = self.s.begin_run(trigger, refresh=refresh)
        log.info("sync %s started (trigger %s, refresh %s)", run_id, trigger, refresh)
        cancel = FileCancel(ident.cancel_path(appdata), run_id, clock=self.env.clock)
        cancel.clear_stale()
        timings = StepTimings(self.s.step_timings())
        progress = ProgressFile(
            ident.progress_path(appdata),
            run_id,
            bank_names=self.s.bank_names(),
            timings=timings,
            cancel=cancel,
            step_phases=self.s.step_phases(),
            clock=self.env.clock,
        )
        progress.start(ticker=self.env.progress_ticker)
        try:
            result = self.s.sync_engine(run_id).run(
                trigger, refresh=refresh, cancel=cancel, progress=progress
            )
        except BaseException:
            log.exception("sync %s failed unexpectedly", run_id)
            self.s.finish_run(run_id, RunResult.FAILED.value, "internal error")
            progress.finish(ProgressState.FAILED)
            raise
        try:
            run_result = RunResult(result.result)
        except ValueError:
            log.error("engine returned an unknown result %r", result.result)
            run_result = RunResult.FAILED
        try:
            self.s.save_step_timings(timings.changed())
        except Exception:  # timings only steer the bar; never fail a run for them
            log.exception("could not save step timings")
        codes = sorted({b.error_code for b in result.banks if b.error_code})
        self.s.finish_run(run_id, run_result.value, ",".join(codes) or None)
        bank_states = {b.item_id: _bank_state(b.result) for b in result.banks}
        if run_result is RunResult.CANCELLED:
            final = ProgressState.CANCELLED
        elif run_result is RunResult.FAILED:
            final = ProgressState.FAILED
        else:
            final = ProgressState.DONE  # after the final commit and the status write
        progress.finish(final, bank_states)
        cancel.finish()
        log.info(
            "sync %s finished: %s (%d banks, errors %s)",
            run_id,
            run_result.value,
            len(result.banks),
            ",".join(codes) or "none",
        )
        banks = [
            BankStatus(
                item_id=b.item_id,
                institution_name=self.s.bank_names().get(b.item_id, ""),
                health=b.result,
                error_code=b.error_code,
                request_id=b.request_id,
            )
            for b in result.banks
        ]
        return self._status(Command.SYNC, RESULT_EXIT[run_result], run_id=run_id, banks=banks)

    def _daily_update_check(self) -> None:
        try:
            self.s.update_checker().check()  # answers from cache within a day
        except Exception:
            log.exception("release check failed")

    # --- connections ---------------------------------------------------------------------
    def _close_interrupted(self) -> None:
        """With the locks held no other run can be going: any still marked running was
        cut off. Never fails the command for it."""
        try:
            closed = self.s.close_interrupted_runs()
        except Exception as ex:
            log.warning("could not close interrupted runs: %s", type(ex).__name__)
            return
        if closed:
            log.info("closed %s interrupted run(s)", closed)

    def _with_locks(
        self, command: Command, fn: Callable[[], Outcome], wait_s: float = LOCK_WAIT_S
    ) -> Outcome:
        locks = _Locks(self.env)
        if not locks.acquire(wait_s):
            return self._status(command, ExitCode.SKIPPED_RUNNING, message_key=MessageKey.BUSY)
        try:
            self._close_interrupted()
            return fn()
        finally:
            locks.release()

    def _budget_ok(self) -> bool:
        remaining = self.s.connections_remaining()
        return remaining is None or remaining > 0

    def _link(self, command: Command, mode: LinkMode, item_id: str | None) -> Outcome:
        """Run one Link session. Never retried: a retry could create a second Item."""
        if mode in (LinkMode.NEW, LinkMode.REPLACE) and not self._budget_ok():
            return self._status(
                command, ExitCode.BUDGET_EXHAUSTED, message_key=MessageKey.BUDGET_EXHAUSTED
            )
        # The worker owns the run (R3): begun here, finished with the outcome below,
        # so the session's Plaid calls are recorded under it.
        run_id = self.s.begin_run(Trigger.LINK.value, refresh=False)
        try:
            out: LinkOutcome = self.s.link_session(run_id).run(mode, item_id, self.env.open_browser)
        except ProviderError as ex:
            if classify(ex.error_code) is not ErrorAction.LINK_ABANDONED:
                self.s.finish_run(run_id, RunResult.FAILED.value, ex.error_code)
                raise
            out = LinkOutcome(mode, None, error_code=ex.error_code, request_id=ex.request_id)
        except BaseException:
            self.s.finish_run(run_id, RunResult.FAILED.value, "internal error")
            raise
        if out.item_id is None:
            abandoned = out.error_code is None or (
                classify(out.error_code) is ErrorAction.LINK_ABANDONED
            )
            # Abandoned is the user's choice, not an error: recorded as cancelled. Any
            # other failure (e.g. LINK_NOT_SAVED, LINK_MAY_EXIST) may leave an Item at
            # Plaid, so it is FAILED, never "no Item created".
            self.s.finish_run(
                run_id,
                (RunResult.CANCELLED if abandoned else RunResult.FAILED).value,
                out.error_code or out.exit_status,
            )
            banks = (
                [BankStatus(item_id or "", "", "error", out.error_code, out.request_id)]
                if out.error_code
                else []
            )
            log.info("link (%s) ended without a connection: %s", mode.value, out.error_code)
            return self._status(
                command,
                ExitCode.LINK_ABANDONED if abandoned else ExitCode.FAILED,
                run_id=run_id,
                item_id=item_id,
                banks=banks,
                message_key=MessageKey.LINK_ABANDONED if abandoned else MessageKey.LINK_FAILED,
            )
        if out.error_code == LINK_RECORD_FAILED:
            return self._record_link_again(command, mode, run_id, out)
        self.s.finish_run(run_id, RunResult.OK.value, None)
        log.info("link (%s) finished in run %s", mode.value, run_id)
        return self._status(command, ExitCode.OK, run_id=run_id, item_id=out.item_id)

    def _record_link_again(
        self, command: Command, mode: LinkMode, run_id: int, out: LinkOutcome
    ) -> Outcome:
        """The connection exists and its key is saved, but its items row didn't commit.
        Try recording the minimal row once more; never link again (rule 3)."""
        assert out.item_id is not None
        try:
            self.s.record_linked_item(run_id, out.item_id)
        except Exception:
            log.exception("recording the new connection failed again")
            self.s.finish_run(run_id, RunResult.FAILED.value, LINK_RECORD_FAILED)
            return self._status(
                command,
                ExitCode.FAILED,
                run_id=run_id,
                item_id=out.item_id,
                banks=[BankStatus(out.item_id, "", "error", LINK_RECORD_FAILED, out.request_id)],
                message_key=MessageKey.LINK_RECORD_FAILED,
            )
        log.info("link (%s): connection recorded on the second try", mode.value)
        self.s.finish_run(run_id, RunResult.OK.value, None)
        return self._status(command, ExitCode.OK, run_id=run_id, item_id=out.item_id)

    def link(self, args: argparse.Namespace) -> Outcome:
        return self._with_locks(Command.LINK, lambda: self._link(Command.LINK, LinkMode.NEW, None))

    def relogin(self, args: argparse.Namespace) -> Outcome:
        return self._with_locks(
            Command.RELOGIN, lambda: self._link(Command.RELOGIN, LinkMode.RELOGIN, args.item)
        )

    def update_accounts(self, args: argparse.Namespace) -> Outcome:
        return self._with_locks(
            Command.UPDATE_ACCOUNTS,
            lambda: self._link(Command.UPDATE_ACCOUNTS, LinkMode.UPDATE_ACCOUNTS, args.item),
        )

    def replace(self, args: argparse.Namespace) -> Outcome:
        def run() -> Outcome:
            out = self._link(Command.REPLACE, LinkMode.REPLACE, args.old_item)
            if out.code is ExitCode.OK and out.status.item_id:
                out.status.account_matches = self.s.suggest_matches(
                    args.old_item, out.status.item_id
                )
            return out

        return self._with_locks(Command.REPLACE, run)

    def replace_apply(self, args: argparse.Namespace) -> Outcome:
        matches = read_matches(args.matches_file)

        def run() -> Outcome:
            self.s.apply_replacement(args.old_item, args.new_item, matches)
            log.info("replacement applied (%d account matches)", len(matches))
            return self._status(Command.REPLACE_APPLY, ExitCode.OK, item_id=args.new_item)

        return self._with_locks(Command.REPLACE_APPLY, run)

    def remove(self, args: argparse.Namespace) -> Outcome:
        def run() -> Outcome:
            self.s.remove_connection(args.item, keep_data=bool(args.keep_data))
            return self._status(Command.REMOVE, ExitCode.OK, item_id=args.item)

        return self._with_locks(Command.REMOVE, run)

    # --- read-only -----------------------------------------------------------------------
    def status(self, args: argparse.Namespace) -> Outcome:
        return self._status(Command.STATUS, ExitCode.OK, banks=self.s.bank_statuses())

    def check_update(self, args: argparse.Namespace) -> Outcome:
        rel = self.s.update_checker().check()
        return self._status(
            Command.CHECK_UPDATE,
            ExitCode.OK,
            update_available=rel.version if rel else None,
            message_key=MessageKey.UPDATE_AVAILABLE if rel else MessageKey.UP_TO_DATE,
        )

    # --- database maintenance ------------------------------------------------------------
    def rotate_key(self, args: argparse.Namespace) -> Outcome:
        """No waiting: a sync in progress means try later (exit 4), per the contract."""

        def run() -> Outcome:
            try:
                self.s.rotate_database_key()
            except DatabaseInUseError:
                log.warning("key rotation refused: the database is open elsewhere")
                return self._status(
                    Command.ROTATE_KEY, ExitCode.FAILED, message_key=MessageKey.DATABASE_IN_USE
                )
            except KeyRotationError:
                log.error("key rotation did not complete")
                return self._status(
                    Command.ROTATE_KEY,
                    ExitCode.FAILED,
                    message_key=MessageKey.KEY_ROTATION_FAILED,
                )
            log.info("database key rotated")
            return self._status(Command.ROTATE_KEY, ExitCode.OK, message_key=MessageKey.KEY_ROTATED)

        return self._with_locks(Command.ROTATE_KEY, run, wait_s=0.0)

    def rebuild(self, args: argparse.Namespace) -> Outcome:
        def run() -> Outcome:
            try:
                counts = self.s.rebuilder().rebuild(args.tables)
            except ValueError as ex:
                raise UsageError(f"rebuild: {ex}") from None
            log.info("rebuilt %s", ", ".join(f"{t}={n}" for t, n in sorted(counts.items())))
            return self._status(Command.REBUILD, ExitCode.OK, message_key=MessageKey.REBUILT)

        return self._with_locks(Command.REBUILD, run)

    def import_upstream(self, args: argparse.Namespace) -> Outcome:
        for path in (args.ini, args.db):
            if not path.is_file():
                raise UsageError(f"import-upstream: {path.name} not found")

        def run() -> Outcome:
            try:
                result = self.s.import_upstream(
                    args.ini, args.db, secure_delete=bool(args.secure_delete)
                )
            except ImportFailedError as ex:
                log.error("upstream import failed: %s", type(ex).__name__)
                return self._status(
                    Command.IMPORT_UPSTREAM, ExitCode.FAILED, message_key=MessageKey.IMPORT_FAILED
                )
            for warning in result.warnings:
                log.warning("upstream import: %s", warning)
            log.info("imported %d connections from plaid-sync", len(result.banks))
            needs_user = any(b.health != "ok" for b in result.banks)
            leftovers = any(w.startswith("not_deleted:") for w in result.warnings)
            return self._status(
                Command.IMPORT_UPSTREAM,
                ExitCode.NEEDS_USER if needs_user else ExitCode.OK,
                run_id=result.run_id,
                banks=result.banks,
                # Plain-text plaid-sync files left behind are the more urgent message.
                message_key=MessageKey.IMPORTED_LEFTOVERS if leftovers else MessageKey.IMPORTED,
            )

        return self._with_locks(Command.IMPORT_UPSTREAM, run)

    def purge_account(self, args: argparse.Namespace) -> Outcome:
        """Delete one excluded account's Plaid rows (contract v5), under the sync locks
        so no sync writes that account meanwhile. The tray has already confirmed."""

        def run() -> Outcome:
            try:
                counts = self.s.purge_account(args.account_key)
            except AccountNotPurgeableError as ex:
                raise UsageError(f"purge-account: {ex}") from None
            # WorkerStatus has no field for the counts (contract v5): they go to the log.
            log.info(
                "purged an excluded account: %s",
                ", ".join(f"{t}={n}" for t, n in sorted(counts.items())) or "nothing stored",
            )
            return self._status(
                Command.PURGE_ACCOUNT, ExitCode.OK, message_key=MessageKey.ACCOUNT_PURGED
            )

        return self._with_locks(Command.PURGE_ACCOUNT, run)

    def dispatch(self, args: argparse.Namespace) -> Outcome:
        handlers: dict[str, Callable[[argparse.Namespace], Outcome]] = {
            Command.SYNC: self.sync,
            Command.LINK: self.link,
            Command.RELOGIN: self.relogin,
            Command.UPDATE_ACCOUNTS: self.update_accounts,
            Command.REPLACE: self.replace,
            Command.REPLACE_APPLY: self.replace_apply,
            Command.REMOVE: self.remove,
            Command.STATUS: self.status,
            Command.CHECK_UPDATE: self.check_update,
            Command.ROTATE_KEY: self.rotate_key,
            Command.REBUILD: self.rebuild,
            Command.IMPORT_UPSTREAM: self.import_upstream,
            Command.PURGE_ACCOUNT: self.purge_account,
        }
        return handlers[args.command](args)


def read_matches(path: Path) -> list[AccountMatch]:
    """The tray's confirmed matches: a JSON list of AccountMatch objects (or
    {"matches": [...]}). Each new account may take at most one old account key."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data = data["matches"]
        matches = [AccountMatch(**m) for m in data]
    except (OSError, ValueError, TypeError, KeyError) as ex:
        raise UsageError(f"matches file unreadable: {type(ex).__name__}") from None
    taken = [m.new_account_id for m in matches if m.new_account_id is not None]
    if len(taken) != len(set(taken)):
        raise UsageError("matches file assigns one new account to two old accounts")
    if len({m.old_account_key for m in matches}) != len(matches):
        raise UsageError("matches file lists an old account twice")
    return matches


# --- process setup -----------------------------------------------------------------------


def setup_logging() -> None:
    """File logging and crash hooks before anything else (rule 19), scrubbed (rule 4).

    Lane B's `tallyport.secrets.logsetup` does this for every process. Until it is
    present, fall back to writing nothing at all: no log beats an unscrubbed one, and
    missing standard streams are replaced so nothing crashes on a stray write.
    """
    try:
        mod = importlib.import_module(LOGSETUP_MODULE)
    except ImportError:
        for name in ("stdout", "stderr"):
            if getattr(sys, name) is None:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
        logging.getLogger().addHandler(logging.NullHandler())
        return
    mod.setup_logging(PROCESS_NAME)


def _log_startup() -> None:
    started = process_started_at()
    if started is not None:
        ms = (dt.datetime.now(dt.UTC) - started).total_seconds() * 1000
        log.info("worker %s start-up took %.0f ms", __version__, ms)


def default_services(env: Env) -> WorkerServices:
    """The real services (`tallyport.worker.wiring`)."""
    from tallyport.worker import wiring

    return wiring.build_services(env.identity, env.local_appdata)


def finish_interrupted_rotation(services: WorkerServices, env: Env) -> None:
    """Before the database opens: settle a key rotation a crash interrupted (lane B),
    holding the sync mutex. If a sync holds it, that process has already done this."""
    locks = _Locks(env)
    if not locks.acquire(0.0):
        return
    try:
        if services.finish_interrupted_rotation():
            log.warning("finished an interrupted database key rotation")
    finally:
        locks.release()


SECRETS_ERRORS: Final = (SecretUnavailable, KeyMissing, KeyInvalid, WrongKeyError)


def run(
    argv: Sequence[str] | None = None,
    *,
    env: Env | None = None,
    services_factory: Callable[[Env], WorkerServices] | None = None,
) -> int:
    env = env or Env()
    status_file: Path | None = None
    command = ""
    services: WorkerServices | None = None
    try:
        args = build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))
        command, status_file = args.command, args.status_file
        if command in INSTALLER_COMMANDS:
            outcome = installer_command(args, env, services_factory or default_services)
            return _finish(outcome, status_file)
        services = (services_factory or default_services)(env)
        finish_interrupted_rotation(services, env)
        services.open()
        outcome = Worker(services, env).dispatch(args)
    except UsageError as ex:
        log.error("bad arguments: %s", ex)
        outcome = _failure(command, ExitCode.USAGE, MessageKey.USAGE)
    except SECRETS_ERRORS as ex:
        log.error("secrets unavailable: %s", type(ex).__name__)
        outcome = _failure(command, ExitCode.SECRETS_UNAVAILABLE, MessageKey.SECRETS_UNAVAILABLE)
    except SchemaTooNew:
        log.error("the database is from a newer version")
        outcome = _failure(command, ExitCode.SCHEMA_TOO_NEW, MessageKey.SCHEMA_TOO_NEW)
    except Exception:
        log.exception("worker command %s crashed", command or "?")
        outcome = _failure(command, ExitCode.INTERNAL, MessageKey.INTERNAL)
    finally:
        if services is not None:
            try:
                services.close()
            except Exception:
                log.exception("closing services failed")
    return _finish(outcome, status_file)


def _finish(outcome: Outcome, status_file: Path | None) -> int:
    if status_file is not None:
        write_atomic(status_file, outcome.status.to_json(), durable=True, attempts=20)
    return int(outcome.code)


# --- installer commands (contract v4, lane H calls them) ----------------------------------

INSTALLER_COMMANDS: Final = frozenset(
    {Command.REGISTER_TASK, Command.UNREGISTER_TASK, Command.UNINSTALL_CLEANUP}
)
OPEN_FAILURES: Final = (*SECRETS_ERRORS, SchemaTooNew, FileNotFoundError)


class RegistryDefaults:
    """Settings at their registry defaults, for register-task before the database
    exists (first install) or when it can't be opened."""

    def get(self, key: str) -> Any:
        return BY_KEY[key].default

    def set(self, key: str, value: Any) -> None:
        raise RuntimeError("registry defaults are read-only")

    def restore_defaults(self, group: Group | None = None) -> None:
        return None

    def export(self) -> dict[str, Any]:
        return {}

    def import_(self, values: Mapping[str, Any]) -> list[str]:
        return list(values)


def _open_services(env: Env, factory: Callable[[Env], WorkerServices]) -> WorkerServices | None:
    """Services for an installer command, or None if they can't be had (logged)."""
    services: WorkerServices | None = None
    try:
        services = factory(env)
        finish_interrupted_rotation(services, env)
        services.open()
        return services
    except OPEN_FAILURES as ex:
        log.warning("installer command: database unavailable (%s)", type(ex).__name__)
    if services is not None:
        _close(services)
    return None


def _close(services: WorkerServices) -> None:
    try:
        services.close()
    except Exception:
        log.exception("closing services failed")


def installer_command(
    args: argparse.Namespace, env: Env, factory: Callable[[Env], WorkerServices]
) -> Outcome:
    command = Command(args.command)
    scheduler = env.scheduler(env.identity)

    def status(code: ExitCode, key: str, **kw: Any) -> Outcome:
        return Outcome(
            code, WorkerStatus(command=command.value, exit_code=int(code), message_key=key, **kw)
        )

    if command is Command.REGISTER_TASK:
        path = env.worker_path()
        if path is None:
            raise UsageError("register-task needs the packed worker executable")
        services = _open_services(env, factory)
        settings = services.settings if services is not None else RegistryDefaults()
        try:
            try:
                sch.apply_schedule(settings, scheduler, path)
            except ValueError:
                log.warning("schedule settings unreadable; registering the defaults")
                sch.apply_schedule(RegistryDefaults(), scheduler, path)
        except SchedulerError:
            log.exception("task registration failed")
            return status(ExitCode.FAILED, MessageKey.TASK_FAILED)
        finally:
            if services is not None:
                _close(services)
        return status(ExitCode.OK, MessageKey.TASK_REGISTERED)

    task_ok = True
    try:
        removed = scheduler.unregister()  # absent is fine: False, not an error
        log.info("scheduled task %s", "removed" if removed else "was not registered")
    except SchedulerError:
        log.exception("task removal failed")
        task_ok = False
    if command is Command.UNREGISTER_TASK:
        if not task_ok:
            return status(ExitCode.FAILED, MessageKey.TASK_FAILED)
        return status(ExitCode.OK, MessageKey.TASK_UNREGISTERED)

    # uninstall-cleanup: every part runs; any part that fails makes the result partial.
    parts_ok = [task_ok]
    banks: list[BankStatus] = []
    if args.disconnect_banks or args.delete_backups:
        services = _open_services(env, factory)
        if services is None:
            parts_ok.append(False)
        else:
            try:
                if args.disconnect_banks:
                    ok, banks = _disconnect_all(services, env)
                    parts_ok.append(ok)
                if args.delete_backups:
                    parts_ok.append(_delete_backups(services))
            finally:
                _close(services)
    if all(parts_ok):
        return status(ExitCode.OK, MessageKey.CLEANUP_DONE, banks=banks)
    code = ExitCode.PARTIAL if any(parts_ok) else ExitCode.FAILED
    return status(code, MessageKey.CLEANUP_PARTIAL, banks=banks)


def _disconnect_all(services: WorkerServices, env: Env) -> tuple[bool, list[BankStatus]]:
    """The user ticked "disconnect every bank": /item/remove for each connection, once
    each (never retried), under the sync locks. A connection Plaid no longer knows
    (ITEM_NOT_FOUND) counts as disconnected. Slots are not given back (rule 3)."""
    locks = _Locks(env)
    if not locks.acquire(LOCK_WAIT_S):
        log.error("disconnect: a sync is still running")
        return False, []
    banks: list[BankStatus] = []
    try:
        for item_id in services.connection_ids():
            try:
                services.remove_connection(item_id, keep_data=True)
                banks.append(BankStatus(item_id, "", "disconnected"))
            except ProviderError as ex:
                if ex.error_code == "ITEM_NOT_FOUND":
                    banks.append(BankStatus(item_id, "", "disconnected"))
                else:
                    log.error("disconnect failed: %s", ex)
                    banks.append(BankStatus(item_id, "", "error", ex.error_code, ex.request_id))
    finally:
        locks.release()
    log.info(
        "disconnected %d of %d connections",
        sum(b.health == "disconnected" for b in banks),
        len(banks),
    )
    return all(b.health == "disconnected" for b in banks), banks


def _delete_backups(services: WorkerServices) -> bool:
    try:
        deleted = services.delete_backups()
    except OSError:
        log.exception("deleting backups failed")
        return False
    log.info("deleted %d backup files", len(deleted))
    return True


def _failure(command: str, code: ExitCode, key: str) -> Outcome:
    return Outcome(code, WorkerStatus(command=command, exit_code=int(code), message_key=key))


def main() -> int:
    setup_logging()
    _log_startup()
    return run()
