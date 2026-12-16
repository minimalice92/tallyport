# SPDX-License-Identifier: Apache-2.0
"""Service interfaces between lanes: sync engine, progress, link sessions, reader,
backup, export, update check and diagnostics."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Final, Protocol, runtime_checkable

BACKUP_FORMAT_VERSION: Final = 1


# --- Sync (lane C engine, lane D drives it) -------------------------------------------


@runtime_checkable
class CancelToken(Protocol):
    def cancelled(self) -> bool: ...


@runtime_checkable
class ProgressSink(Protocol):
    """Fed by the engine; lane D turns it into progress.json (rule 20)."""

    def plan(self, steps: Sequence[tuple[str, str, int]]) -> None:
        """(item_id, step key, expected ms) for every step of the run."""
        ...

    def step_started(self, item_id: str, step: str) -> None: ...
    def step_progress(self, item_id: str, step: str, pages_done: int, has_more: bool) -> None: ...
    def step_finished(self, item_id: str, step: str, duration_ms: int) -> None: ...
    def waiting(self, item_id: str, reason_key: str, retry_in_s: int) -> None: ...
    def committed(self) -> None:
        """Only after the final commit may percent reach 100."""
        ...


@dataclass
class BankResult:
    item_id: str
    result: str  # contracts.worker.RunResult
    added: int = 0
    modified: int = 0
    removed: int = 0
    error_code: str | None = None
    request_id: str | None = None


@dataclass
class SyncResult:
    run_id: int
    result: str  # contracts.worker.RunResult
    banks: list[BankResult] = field(default_factory=list)


@runtime_checkable
class SyncEngine(Protocol):
    """Built by the worker for one run (`sync_engine(run_id)`). The worker begins and
    finishes the run; the engine never calls SyncWriter.begin_run or finish_run, and
    returns SyncResult with the run_id it was given (v3)."""

    def run(
        self,
        trigger: str,
        *,
        refresh: bool,
        cancel: CancelToken,
        progress: ProgressSink,
        max_parallel: int = 4,
    ) -> SyncResult: ...


# --- Link sessions (lane C; the worker hosts the local page) -----------------------------


class LinkMode(StrEnum):
    NEW = "new"
    RELOGIN = "relogin"
    UPDATE_ACCOUNTS = "update_accounts"
    REPLACE = "replace"


@dataclass(frozen=True)
class LinkOutcome:
    mode: LinkMode
    item_id: str | None  # None when abandoned (no Item created)
    exit_status: str | None = None  # Link's onExit status when abandoned
    error_code: str | None = None
    request_id: str | None = None


@runtime_checkable
class LinkSession(Protocol):
    """127.0.0.1 only, random port, one-time path token, Host check, closes after one
    result or at token expiry (4 h new, 30 min update). The public token is exchanged
    and the access token stored before replying to the browser (rule 17)."""

    def run(
        self, mode: LinkMode, item_id: str | None, open_browser: Callable[[str], None]
    ) -> LinkOutcome: ...


# --- Reader (lane A; used by CLI, MCP, export, consumers) -------------------------------


@runtime_checkable
class Reader(Protocol):
    """Read-only connection to views; the key comes from the secret store (F19)."""

    def query(
        self,
        sql: str,
        params: Sequence[Any] | Mapping[str, Any] = (),
        *,
        timeout_s: float = 2.0,
        max_rows: int | None = None,
    ) -> Iterator[dict[str, Any]]: ...
    def views(self) -> list[str]: ...
    def describe(self, name: str) -> list[dict[str, Any]]:
        """Catalog rows for a view/table and its columns (F20)."""
        ...

    def data_as_of(self) -> dt.datetime | None: ...
    def close(self) -> None: ...


# --- Backup and export (lane F) -------------------------------------------------------


@dataclass(frozen=True)
class BackupInfo:
    path: Path
    created_at: dt.datetime
    format_version: int  # BACKUP_FORMAT_VERSION at write time
    schema_version: int
    app_version: str
    item_count: int


@runtime_checkable
class BackupService(Protocol):
    """A backup holds the database and the access tokens, encrypted with the backup
    passphrase (rule 10); restoring never needs a re-link. Every earlier format
    restores in the current release (rule 16). Tokens are found by reading every
    items.item_id from the database and then Identity.cred_item(id) by name; the
    secret store is never listed."""

    def back_up(self, folder: Path) -> BackupInfo: ...
    def list_backups(self, folder: Path) -> list[BackupInfo]: ...
    def restore(
        self, path: Path, passphrase: str, *, drop_newer_connections: bool = False
    ) -> BackupInfo:
        """Refuses (listing them) when the live database has connections the backup
        lacks, unless drop_newer_connections is True; their tokens are always kept (v5)."""
        ...

    def prune(self, folder: Path, keep: int) -> list[Path]:
        """Never deletes the newest backup that verified."""
        ...


@runtime_checkable
class Exporter(Protocol):
    def export_csv(
        self, view: str, start: dt.date | None, end: dt.date | None, dest: Path
    ) -> int: ...


# --- Update check (lane D) and diagnostics (lane E) -------------------------------------


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    url: str
    published_at: dt.datetime
    installer_sha256: str | None
    notes_markdown: str


@runtime_checkable
class UpdateChecker(Protocol):
    def check(self) -> ReleaseInfo | None: ...


@runtime_checkable
class Scrubber(Protocol):
    """Every log path passes through it (rule 4); lane B implements it."""

    def scrub(self, text: str) -> str: ...
