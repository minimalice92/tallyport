# SPDX-License-Identifier: Apache-2.0
"""The tray's brain, without wx: polls the worker, progress.json and the database,
and tells the tray and the window what to show.

A wx timer calls `tick()`; it returns how long to wait before the next tick: 250 ms
while a sync holds the worker's mutex (plan: How progress reaches the screen),
otherwise one second. The tooltip changes at most once a second, to avoid flicker.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final, Protocol

from tallyport.contracts.services import ReleaseInfo
from tallyport.contracts.worker import Command, ExitCode, Trigger
from tallyport.ui import pause as pause_mod
from tallyport.ui.data import RunRow, StatusSnapshot
from tallyport.ui.errors import UserMessage, job_message
from tallyport.ui.glossary import t
from tallyport.ui.progresswatch import ProgressView, ProgressWatcher
from tallyport.ui.services import Services
from tallyport.ui.traystate import TrayInput, TrayModel, model
from tallyport.ui.workerclient import JobResult, item_args, sync_args
from tallyport.worker.cancel import request_cancel

log = logging.getLogger(__name__)

SYNC_POLL_MS: Final = 250
IDLE_POLL_MS: Final = 1000
STATUS_EVERY_S: Final = 60.0
TOOLTIP_EVERY_S: Final = 1.0
REFRESH_COOLDOWN_S: Final = 60.0  # /transactions/refresh: 2 a minute per Item


class TraySink(Protocol):
    def show(self, tray: TrayModel) -> None: ...


class Listener(Protocol):
    """The window, while open. Every method runs on the UI thread."""

    def status_changed(self) -> None: ...
    def progress_changed(self) -> None: ...
    def message(self, msg: UserMessage) -> None: ...


class TrayController:
    def __init__(
        self,
        services: Services,
        tray: TraySink,
        *,
        now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
        mono: Callable[[], float] = time.monotonic,
    ) -> None:
        self.s = services
        self.tray = tray
        self.now = now
        self.mono = mono
        self.watcher = ProgressWatcher(services.progress_path)
        self.listeners: list[Listener] = []
        self.status = StatusSnapshot()
        self.last_run: RunRow | None = None
        self.progress: ProgressView | None = None
        self.syncing = False
        self.recovery = False
        self.on_recovery: Callable[[], None] | None = None
        self.on_restore: Callable[[], None] | None = None  # restore with the data closed
        self.holding = False  # syncs held while the assign-accounts dialog is open
        self.release: ReleaseInfo | None = None  # a newer release, from the update check
        self.ai: Any = None  # the AI access host (aiaccess.AiHost), set once the tray is up
        self.data_closed = False  # the tray's connection is closed for a key change (R5)
        self.on_job_done: list[Callable[[JobResult], None]] = []
        self._last_status = float("-inf")
        self._last_tooltip = float("-inf")
        self._shown: TrayModel | None = None
        self._last_refresh = float("-inf")

    # --- polling -------------------------------------------------------------------------
    def tick(self) -> int:
        self.s.worker.poll()
        was = self.syncing
        held = self._mutex_held()
        self.syncing = held or self.s.worker.running(Command.SYNC.value)
        if self.syncing or was:
            p = self.watcher.read()
            if p is not None and (self.syncing or p.finished):
                changed = p != self.progress
                self.progress = p
                if changed:
                    self._emit("progress_changed")
        if was and not self.syncing:
            self.refresh_status()
            self._emit("progress_changed")
        elif self.mono() - self._last_status >= STATUS_EVERY_S:
            self.refresh_status()
        self._update_tray()
        return SYNC_POLL_MS if self.syncing else IDLE_POLL_MS

    def _mutex_held(self) -> bool:
        try:
            return self.s.sync_mutex.is_held_elsewhere()
        except OSError:
            log.exception("could not check the sync mutex")
            return False

    def refresh_status(self) -> None:
        self._last_status = self.mono()
        if self.data_closed:
            return
        try:
            self.status = self.s.data.status()
            self.last_run = self.s.data.last_run()
        except Exception:
            log.exception("could not read status")
            return
        self._emit("status_changed")

    def paused(self) -> bool:
        if self.data_closed:
            return False
        try:
            return pause_mod.is_paused(self.s.settings, self.now())
        except Exception:
            log.exception("could not read the pause setting")
            return False

    def tray_input(self) -> TrayInput:
        return TrayInput(
            status=self.status,
            progress=self.progress if self.syncing else None,
            syncing=self.syncing,
            paused=self.paused(),
            last_run=self.last_run,
            now=self.now(),
            recovery=self.recovery,
        )

    def tray_model(self) -> TrayModel:
        return model(self.tray_input())

    def _update_tray(self, *, force: bool = False) -> None:
        m = self.tray_model()
        if m == self._shown:
            return
        icon_changed = self._shown is None or m.icon != self._shown.icon
        if not (force or icon_changed) and self.mono() - self._last_tooltip < TOOLTIP_EVERY_S:
            return
        self._last_tooltip = self.mono()
        self._shown = m
        self.tray.show(m)

    def _emit(self, name: str, *args: object) -> None:
        for listener in list(self.listeners):
            try:
                getattr(listener, name)(*args)
            except Exception:
                log.exception("window update %s failed", name)

    def emit_status(self) -> None:
        self._emit("status_changed")

    def tell(self, msg: UserMessage) -> None:
        self._emit("message", msg)

    # --- actions -------------------------------------------------------------------------
    def refresh_allowed(self) -> bool:
        return self.mono() - self._last_refresh >= REFRESH_COOLDOWN_S

    def sync_now(self, *, refresh: bool = False, trigger: Trigger = Trigger.MANUAL) -> bool:
        """Start a sync. False if one is already running, syncs are held, or the
        worker won't start."""
        if self.holding or self.syncing or self.s.worker.running(Command.SYNC.value):
            return False
        if refresh:
            if not self.refresh_allowed():
                refresh = False
            else:
                self._last_refresh = self.mono()
        manual = trigger is Trigger.MANUAL
        job = self.s.worker.start(
            sync_args(trigger, refresh=refresh), lambda r: self._sync_done(r, manual)
        )
        if job is None:
            self.tell(UserMessage(t("worker.start_failed"), "", "WORKER_START"))
            return False
        self.syncing = True
        self.progress = None
        self._update_tray(force=True)
        self._emit("progress_changed")
        return True

    def _sync_done(self, result: JobResult, manual: bool) -> None:
        self._after_job(result)
        if result.code is ExitCode.SECRETS_UNAVAILABLE or not manual:
            return
        # Automatic triggers never speak up; the user asked for this one, so a skip or
        # a failure is told in the window (never a notification for success).
        msg = job_message(result, self.bank_names())
        if msg is not None:
            self.tell(msg)

    def _after_job(self, result: JobResult) -> None:
        if result.code is ExitCode.SECRETS_UNAVAILABLE:
            self.enter_recovery()
        self.refresh_status()
        for cb in list(self.on_job_done):
            try:
                cb(result)
            except Exception:
                log.exception("job listener failed")

    def enter_recovery(self) -> None:
        if not self.recovery:
            self.recovery = True
            self._update_tray(force=True)
            if self.on_recovery is not None:
                self.on_recovery()

    def leave_recovery(self) -> None:
        self.recovery = False
        self.refresh_status()
        self._update_tray(force=True)

    def hold_syncs(self) -> bool:
        """Keep every sync off while the user chooses accounts after a link (F12):
        the tray's own syncs are refused and the sync mutex is held, so a scheduled
        or wake run skips. True if the mutex was taken."""
        self.holding = True
        try:
            return bool(self.s.sync_mutex.acquire(0.0))
        except OSError:
            log.exception("could not hold the sync mutex")
            return False

    def release_syncs(self) -> None:
        self.holding = False
        try:
            self.s.sync_mutex.release()
        except OSError:
            log.exception("could not release the sync mutex")

    def on_wake(self) -> None:
        """Resume from sleep (backup for the task's wake trigger, which Modern Standby
        PCs may never fire). The worker skips it if the task already started a run."""
        try:
            wanted = bool(self.s.settings.get("schedule.after_wake"))
        except Exception:
            wanted = True
        if wanted and not self.paused():
            log.info("resumed from sleep: starting a catch-up sync")
            self.sync_now(trigger=Trigger.WAKE)

    def cancel_sync(self) -> bool:
        run_id = self.progress.run_id if self.progress else None
        if run_id is None:
            p = self.watcher.read()
            run_id = p.run_id if p else None
        if run_id is None:
            return False
        ok = request_cancel(self.s.cancel_path, run_id)
        log.info("cancel requested for run %s", run_id)
        return ok

    def run_command(
        self,
        args: Sequence[str],
        on_done: Callable[[JobResult], None] | None = None,
        *,
        quiet: bool = False,
        extra_files: Sequence[Path] = (),
        before_done: Callable[[], None] | None = None,
    ) -> bool:
        """Start any worker command; its failure is told in words (unless `quiet`: the
        caller tells), then `on_done` runs. `extra_files` are deleted when it ends.
        `before_done` runs first, before the status is read again."""

        def done(result: JobResult) -> None:
            if before_done is not None:
                before_done()
            self._after_job(result)
            msg = None if quiet else job_message(result, self.bank_names())
            if msg is not None and result.code is not ExitCode.SECRETS_UNAVAILABLE:
                self.tell(msg)
            if on_done is not None:
                on_done(result)

        job = self.s.worker.start(list(args), done, extra_files=extra_files)
        if job is None:
            self.tell(UserMessage(t("worker.start_failed"), "", "WORKER_START"))
            return False
        return True

    def start_item_command(
        self, command: Command, item_id: str, on_done: Callable[[JobResult], None] | None = None
    ) -> bool:
        return self.run_command(item_args(command, item_id), on_done)

    def rotate_key(self, on_done: Callable[[JobResult], None] | None = None) -> bool:
        """Change database key. The worker needs the database to itself (it leaves WAL
        to re-encrypt), so the tray closes its own connection and stops AI access
        (the HTTP child's reader) first, and opens both again when the job ends,
        whatever its outcome (review R5)."""
        if self.busy():
            return False
        self._close_data()
        started = self.run_command(
            [Command.ROTATE_KEY.value], on_done, before_done=self._reopen_data
        )
        if not started:
            self._reopen_data()
        return started

    def _close_data(self) -> None:
        self.data_closed = True
        if self.ai is not None:
            self.ai.suspend()
        try:
            self.s.suspend_database()
        except Exception:
            log.exception("could not close the database before a key change")

    def _reopen_data(self) -> None:
        try:
            self.s.resume_database()
        except Exception as ex:
            log.error("could not open the database after a key change: %s", type(ex).__name__)
            self.enter_recovery()  # keys or file unusable: Restore or new keys (F31)
            return
        self.data_closed = False
        if self.ai is not None:
            self.ai.resume()

    def is_busy(self) -> bool:
        """A worker command or a sync is running. Says nothing: for background checks."""
        return bool(self.syncing or self.s.worker.running())

    def busy(self) -> bool:
        """is_busy for something the user asked for: tells them to wait."""
        if self.is_busy():
            self.tell(UserMessage(t("worker.busy"), "", is_error=False))
            return True
        return False

    def relogin(self, item_id: str) -> bool:
        if self.busy():
            return False
        return self.start_item_command(Command.RELOGIN, item_id)

    def pause(self, choice: pause_mod.PauseChoice) -> None:
        pause_mod.pause(self.s.settings, choice, self.now())
        self._update_tray(force=True)

    def resume(self) -> None:
        pause_mod.resume(self.s.settings)
        self._update_tray(force=True)

    def bank_names(self) -> dict[str, str]:
        return {b.connection_id: b.name for b in self.status.banks}
