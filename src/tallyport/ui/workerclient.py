# SPDX-License-Identifier: Apache-2.0
"""The tray's one way to Plaid: start the worker and read what it reports (rule 5).

The tray starts `<app-id>-worker.exe <command> ... --status-file F` with no console
and no inherited streams (rule 19), polls the process without blocking the UI, and
when it exits reads the exit code (`ExitCode`) and the `WorkerStatus` JSON. It
never waits on the worker from the UI thread.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Protocol

from tallyport.branding import Identity
from tallyport.contracts.worker import (
    WORKER_FORMAT_VERSION,
    AccountMatch,
    BankStatus,
    Command,
    ExitCode,
    Trigger,
    WorkerStatus,
)

log = logging.getLogger(__name__)

CREATE_NO_WINDOW: Final = 0x08000000
WORKER_MODULE: Final = __name__.split(".")[0] + ".worker"


def parse_worker_status(text: str | None) -> WorkerStatus | None:
    """Accept the current and the previous format version; anything else is None."""
    if not text:
        return None
    try:
        d: dict[str, Any] = json.loads(text)
        if d.get("version") not in (WORKER_FORMAT_VERSION, WORKER_FORMAT_VERSION - 1):
            return None
        banks = [BankStatus(**b) for b in d.pop("banks", None) or []]
        matches = [AccountMatch(**m) for m in d.pop("account_matches", None) or []]
        return WorkerStatus(**d, banks=banks, account_matches=matches)
    except ValueError, TypeError, AttributeError:
        return None


def worker_command(identity: Identity, *, frozen: bool | None = None) -> list[str]:
    """The worker beside the packed tray, or `python -m tallyport.worker` from source."""
    is_frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if is_frozen:
        return [str(Path(sys.executable).with_name(identity.exe_worker))]
    return [sys.executable, "-m", WORKER_MODULE]


def sync_args(trigger: Trigger, *, refresh: bool = False) -> list[str]:
    args = [Command.SYNC.value, "--trigger", trigger.value]
    if refresh:
        args.append("--refresh")
    if trigger is Trigger.MANUAL or trigger is Trigger.LINK:
        args.append("--no-jitter")  # the user is waiting
    return args


def item_args(command: Command, item_id: str) -> list[str]:
    return [command.value, "--item", item_id]


class Process(Protocol):
    def poll(self) -> int | None: ...


Spawner = Callable[[Sequence[str]], Process]


def spawn_hidden(args: Sequence[str]) -> Process:  # pragma: no cover (starts a real process)
    """No console window, no inherited streams (rule 19)."""
    return subprocess.Popen(  # noqa: S603 (fixed executable, list arguments)
        list(args),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        close_fds=True,
    )


@dataclass
class JobResult:
    command: str
    exit_code: int
    status: WorkerStatus | None

    @property
    def code(self) -> ExitCode | None:
        try:
            return ExitCode(self.exit_code)
        except ValueError:
            return None

    @property
    def ok(self) -> bool:
        return self.exit_code == ExitCode.OK

    @property
    def message_key(self) -> str | None:
        return self.status.message_key if self.status else None


@dataclass
class Job:
    command: str
    process: Process
    status_file: Path
    on_done: Callable[[JobResult], None] | None = None
    extra_files: list[Path] = field(default_factory=list)


class WorkerClient:
    """Starts worker commands and reports each one's result once it exits.

    `poll()` is called from a UI timer; callbacks run on that same thread."""

    def __init__(
        self,
        identity: Identity,
        *,
        spawner: Spawner = spawn_hidden,
        command: Sequence[str] | None = None,
        work_dir: Path | None = None,
    ) -> None:
        self.identity = identity
        self._spawner = spawner
        self.command = list(command) if command is not None else worker_command(identity)
        self._work_dir = work_dir
        self.jobs: list[Job] = []

    def _dir(self) -> Path:
        base = self._work_dir or Path(tempfile.gettempdir())
        base.mkdir(parents=True, exist_ok=True)
        return base

    def new_file(self, stem: str) -> Path:
        return self._dir() / f"{self.identity.app_id}-{stem}-{uuid.uuid4().hex[:12]}.json"

    def running(self, command: str | None = None) -> bool:
        return any(command is None or j.command == command for j in self.jobs)

    def start(
        self,
        args: Sequence[str],
        on_done: Callable[[JobResult], None] | None = None,
        *,
        extra_files: Sequence[Path] = (),
    ) -> Job | None:
        """Start `worker <args> --status-file F`. None if the worker can't be started;
        the caller shows worker.start_failed."""
        status_file = self.new_file("status")
        full = [*self.command, *args, "--status-file", str(status_file)]
        try:
            proc = self._spawner(full)
        except OSError:
            log.exception("could not start the worker for %s", args[0] if args else "?")
            return None
        job = Job(args[0], proc, status_file, on_done, list(extra_files))
        self.jobs.append(job)
        log.info("started worker %s", job.command)
        return job

    def poll(self) -> list[JobResult]:
        """Collect every finished job and run its callback."""
        done: list[JobResult] = []
        for job in list(self.jobs):
            code = job.process.poll()
            if code is None:
                continue
            self.jobs.remove(job)
            result = JobResult(job.command, code, self._read_status(job.status_file))
            for path in [job.status_file, *job.extra_files]:
                with contextlib.suppress(OSError):
                    path.unlink()
            log.info("worker %s exited with %s", job.command, code)
            done.append(result)
            if job.on_done is not None:
                try:
                    job.on_done(result)
                except Exception:
                    log.exception("handling the result of %s failed", job.command)
        return done

    @staticmethod
    def _read_status(path: Path) -> WorkerStatus | None:
        try:
            return parse_worker_status(path.read_text(encoding="utf-8"))
        except OSError:
            return None
