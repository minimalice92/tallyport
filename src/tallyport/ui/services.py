# SPDX-License-Identifier: Apache-2.0
"""Everything the tray app uses, behind the contract interfaces.

`ui.wiring.build_services` builds the real ones; tests pass fakes. The tray reads
through `TrayData`, writes user data through `UserDataStore` and settings through
`SettingsStore` (rule 5), and reaches Plaid only by starting the worker.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from tallyport.branding import Identity
from tallyport.contracts.platform import NamedMutex, Scheduler, SecretStore
from tallyport.contracts.provider import Limits
from tallyport.contracts.services import BackupService, Scrubber
from tallyport.contracts.settings import SettingsStore
from tallyport.contracts.storage import UserDataStore
from tallyport.ui.data import TrayData
from tallyport.ui.workerclient import WorkerClient

TRIAL_LIMITS = Limits(
    max_connections=10,
    slots_returned_on_removal=False,
    warn_when_remaining=2,
    production_request_is_one_way=True,
)


@runtime_checkable
class GroupEditor(Protocol):
    """Lane A's user data store also adds and renames groups (Connections tab)."""

    def add_group(self, name: str) -> None: ...
    def rename_group(self, old: str, new: str) -> None: ...


@runtime_checkable
class KeyService(Protocol):
    """Plaid keys and the backup passphrase (lane B's `secrets.keys`). Every value the
    user types goes to `note_typed_secret` first, so the scrubber knows it."""

    min_passphrase_length: int

    def note_typed_secret(self, value: str | None) -> None: ...
    def has_plaid_keys(self, environment: str) -> bool: ...
    def save_plaid_keys(self, environment: str, client_id: str, secret: str) -> None: ...
    def has_backup_passphrase(self) -> bool: ...
    def save_backup_passphrase(self, passphrase: str) -> None: ...


class CsvExport(Protocol):
    def views(self) -> list[str]: ...
    def run(self, req: Any) -> Any: ...


@runtime_checkable
class StartupEntry(Protocol):
    """Start with Windows (F15): the per-user Run entry the installer also writes."""

    def enabled(self) -> bool: ...
    def set(self, enabled: bool) -> None: ...


class SecretContext(Protocol):
    """What the Plaid keys, passphrase and Restore dialogs need. Services has it, and
    so does the recovery kit built when the database can't be opened."""

    @property
    def keys(self) -> KeyService | None: ...
    @property
    def backup(self) -> BackupService | None: ...
    @property
    def settings(self) -> SettingsStore | None: ...


@dataclass
class RecoveryKit:
    """The parts that work without the database (recovery screen, F31)."""

    identity: Identity
    keys: KeyService | None = None
    backup: BackupService | None = None
    settings: SettingsStore | None = None


@dataclass
class Services:
    identity: Identity
    data: TrayData
    settings: SettingsStore
    user_data: UserDataStore
    worker: WorkerClient
    sync_mutex: NamedMutex
    progress_path: Path
    cancel_path: Path
    log_dir: Path
    limits: Limits = TRIAL_LIMITS
    provider_name: str = "direct"
    scheduler: Scheduler | None = None
    secrets: SecretStore | None = None
    keys: KeyService | None = None
    backup: BackupService | None = None
    scrubber: Scrubber | None = None
    startup: StartupEntry | None = None
    csv: CsvExport | None = None  # Export to CSV (F10), through a read-only reader
    worker_path: str = ""
    versions: dict[str, str] = field(default_factory=dict)
    close: Callable[[], None] = lambda: None
    # Close the tray's connection while the worker changes the database key, and open
    # it again with the new key afterwards (review R5).
    suspend_database: Callable[[], None] = lambda: None
    resume_database: Callable[[], None] = lambda: None
