# SPDX-License-Identifier: Apache-2.0
"""What the worker needs from other lanes, in one seam.

The worker's commands (lane D) drive pieces that lanes A, B and C build: the
database and its single writer, the sync engine, the Link session, the reader of
v_status, the settings store. `WorkerServices` names exactly those needs; the
coordinator wires the real ones at the integration gate (`tallyport.worker.wiring`),
and tests use simple fakes. Nothing here is a frozen contract: it is the worker's own
view of the frozen ones.

Run ownership: the worker begins and finishes every sync and Link run itself (so skipped and
paused runs are logged, and progress.json and cancel.request carry the run id from
the first frame). The engine is built for that run id and only commits banks.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from tallyport.branding import Identity
from tallyport.contracts.services import LinkSession, SyncEngine, UpdateChecker
from tallyport.contracts.settings import SettingsStore
from tallyport.contracts.storage import Rebuilder
from tallyport.contracts.worker import AccountMatch, BankStatus


class WorkerServices(Protocol):
    """Opened once per worker process; every method may raise the errors that
    `tallyport.worker.main` maps to exit codes (secrets unavailable, schema too new)."""

    identity: Identity
    settings: SettingsStore

    def open(self) -> None:
        """Load the key, open the database, run pending migrations (backup first)."""
        ...

    def close(self) -> None: ...

    # --- sync runs (single writer) ------------------------------------------------------
    def begin_run(self, trigger: str, *, refresh: bool) -> int:
        """Insert a sync_runs row (result running); return its run_id."""
        ...

    def finish_run(self, run_id: int, result: str, error_summary: str | None) -> None: ...

    def sync_engine(self, run_id: int) -> SyncEngine:
        """The engine for this run. It commits banks but never begins or finishes the
        run itself (the worker does)."""
        ...

    def bank_names(self) -> Mapping[str, str]:
        """item_id -> the connection's nickname, else the bank's name (progress lines)."""
        ...

    def step_phases(self) -> Mapping[str, str]:
        """Step key -> phase, from the product registry (fresh or detail)."""
        ...

    def step_timings(self) -> Sequence[tuple[str, str, int, int]]:
        """sync_step_timings rows: (item_id, step, ewma_ms, samples)."""
        ...

    def save_step_timings(self, rows: Sequence[tuple[str, str, int, int]]) -> None: ...

    # --- status ---------------------------------------------------------------------------
    def bank_statuses(self) -> list[BankStatus]:
        """Per-bank health from v_status (no Plaid calls)."""
        ...

    # --- connections (all Plaid calls go through the provider, rule 5) --------------------
    def link_session(self, run_id: int) -> LinkSession:
        """The Link session for a run the worker began (trigger "link"). It records its
        Plaid calls under that run_id and never begins or finishes the run (R3)."""
        ...

    def record_linked_item(self, run_id: int, item_id: str) -> None:
        """After lane C's LINK_RECORD_FAILED: commit the minimal items row for a
        connection whose access token is already saved (one try; raises on failure).
        Makes no Plaid call and never links again."""
        ...

    def connections_remaining(self) -> int | None:
        """Connection slots left under the provider's limits; None = no fixed limit."""
        ...

    def suggest_matches(self, old_item_id: str, new_item_id: str) -> list[AccountMatch]: ...

    def apply_replacement(
        self, old_item_id: str, new_item_id: str, matches: Sequence[AccountMatch]
    ) -> None:
        """Re-point account keys, archive the old connection, carry overrides across and
        record resync markers, in one transaction (F38)."""
        ...

    def remove_connection(self, item_id: str, *, keep_data: bool) -> None:
        """/item/remove through the provider, then archive (or purge) locally."""
        ...

    # --- updates -------------------------------------------------------------------------
    def update_checker(self) -> UpdateChecker: ...

    # --- uninstall (the installer's uninstall-cleanup, contract v4) -----------------------
    def connection_ids(self) -> list[str]:
        """item_ids of every connection not yet archived (for --disconnect-banks)."""
        ...

    def delete_backups(self) -> list[str]:
        """Delete the backup folder's backup files, only names the backup module (lane F)
        recognises as backups; return the names deleted. Nothing else is touched."""
        ...

    # --- database maintenance (the worker holds the sync mutex for each) ------------------
    def purge_account(self, account_key: str) -> dict[str, int]:
        """Permanently delete the stored Plaid rows of one EXCLUDED account (lane A:
        writer.purge_account) and write its `exclude` resync marker; returns rows
        deleted per table. Raises AccountNotPurgeableError for an unknown or still
        included account (contract v5)."""
        ...

    def finish_interrupted_rotation(self) -> bool:
        """Before `open()`: if a key rotation was interrupted, keep only the key that
        opens the file (lane B: dbkey.finish_interrupted_rotation). True if it changed
        anything. Raises SecretUnavailable (or a key error) if no stored key opens it."""
        ...

    def rotate_database_key(self) -> None:
        """Close the worker's own connection, re-encrypt with a new random key (lane B:
        dbkey.rotate_database_key), reopen. Raises DatabaseInUseError or
        KeyRotationError (translated from lane B's DatabaseInUse / RotationFailed)."""
        ...

    def rebuilder(self) -> Rebuilder:
        """Re-derives normalized tables from plaid_json (N9). Its `rebuild` raises
        ValueError for a table it doesn't know."""
        ...

    def import_upstream(self, ini: Path, db: Path, *, secure_delete: bool) -> UpstreamImport:
        """One-time import from plaid-sync (F18), wired to lane A's
        `storage.importer.run_import_command(ini, conn, store, provider.get_item,
        table_maps, app_version=..., upstream_db=db, delete_leftovers=secure_delete)`:
        tokens to Credential Manager, data to the database, each token checked with
        the provider's get_item. Maps its ImportResult to UpstreamImport (banks from
        item_ids with their health). Raises ImportFailedError for an unusable INI or
        database."""
        ...


class ServicesNotWired(RuntimeError):
    """The real services are wired at the integration gate; until then the packed
    worker has nothing to run against. Exits INTERNAL with this logged."""


@dataclass
class UpstreamImport:
    """What import-upstream reports: the import's run, one line per connection, and
    the importer's warnings (e.g. "not_deleted:<file name>" when a plain-text
    leftover could not be deleted). Warnings are codes and file names, never values."""

    run_id: int | None
    banks: list[BankStatus] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class DatabaseInUseError(RuntimeError):
    """Another program has the database open, so the key can't be rotated now."""


class KeyRotationError(RuntimeError):
    """The rotation didn't complete; the store keeps the key that opens the file."""


class ImportFailedError(RuntimeError):
    """The plaid-sync files couldn't be imported; nothing was half-written."""


class AccountNotPurgeableError(ValueError):
    """purge-account refused: no such account key, or the account is still included."""
