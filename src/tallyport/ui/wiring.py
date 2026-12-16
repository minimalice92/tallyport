# SPDX-License-Identifier: Apache-2.0
"""The real tray services, assembled from the other lanes' modules by direct import.

Lanes A (user data store), B (Credential Manager, database key, settings store,
keys, scrubber, logging), C (provider limits), F (backup, CSV export) and the
reader. The database is opened, and migrated if needed, by the same helper the
worker uses (`tallyport.worker.wiring.open_app_database`). The tray never calls
Plaid (rule 5) and never hosts the MCP HTTP server: AI access runs lane I's
`HttpChild` in its own process (`ui.aiaccess`).

Errors that mean "keys unreadable" (SecretUnavailable and its subclasses, a wrong
database key) propagate: the tray opens the recovery screen (F31). A database kept
busy by another process's migration (the logon worker after an upgrade) is a short
retry, never a crash (review R5).

The tray's one connection is a `TrayConnection`: "Change database key" closes it
(and stops AI access) while the worker re-encrypts the file, then opens it again
with the new key (review R5).
"""

from __future__ import annotations

import logging
import platform
import sys
import time
from collections.abc import Callable
from typing import Any, Final

import tallyport
from tallyport.backup.service import SqlBackupService
from tallyport.branding import Identity
from tallyport.config.settings_store import DbSettingsStore
from tallyport.contracts.platform import SecretStore
from tallyport.contracts.provider import PLAID_API_VERSION, Environment, Limits
from tallyport.export.csv_export import CsvExporter
from tallyport.platform.windows import TaskScheduler, WindowsMutex
from tallyport.providers import direct
from tallyport.reader import SqlReader, open_reader
from tallyport.secrets import keys as secret_keys
from tallyport.secrets import logsetup, scrubber
from tallyport.storage.cipher import DatabaseBusy
from tallyport.storage.userdata import UserDataStore
from tallyport.ui.csvexport import Exporter
from tallyport.ui.data import TrayData
from tallyport.ui.options import sync_startup_setting
from tallyport.ui.platform import RunKeyStartup
from tallyport.ui.services import CsvExport, RecoveryKit, Services
from tallyport.ui.workerclient import WorkerClient
from tallyport.worker import wiring as worker_wiring

log = logging.getLogger(__name__)

PROCESS_NAME: Final = "tray"
OPEN_ATTEMPTS: Final = 6  # a migration elsewhere: retry this often...
OPEN_RETRY_S: Final = 5.0  # ...this far apart, then tell the user (pages.start_services)


def setup_logging() -> None:  # pragma: no cover (process-wide side effects)
    """Scrubbed file logging and crash hooks first (rules 4 and 19)."""
    logsetup.setup_logging(PROCESS_NAME)


class KeysAdapter:
    """ui.services.KeyService over lane B's `secrets.keys`."""

    def __init__(self, keys: Any, store: SecretStore, identity: Identity) -> None:
        self._k = keys
        self._store = store
        self._identity = identity
        self.min_passphrase_length = int(getattr(keys, "MIN_BACKUP_PASSPHRASE_LENGTH", 12))

    def _env(self, environment: str) -> Environment:
        return Environment(environment)

    def note_typed_secret(self, value: str | None) -> None:
        self._k.note_typed_secret(value)

    def has_plaid_keys(self, environment: str) -> bool:
        found = self._k.load_plaid_keys(self._store, self._env(environment), self._identity)
        return found is not None

    def save_plaid_keys(self, environment: str, client_id: str, secret: str) -> None:
        self._k.save_plaid_keys(
            self._store, self._env(environment), client_id, secret, self._identity
        )

    def has_backup_passphrase(self) -> bool:
        return self._k.load_backup_passphrase(self._store, self._identity) is not None

    def save_backup_passphrase(self, passphrase: str) -> None:
        self._k.save_backup_passphrase(self._store, passphrase, self._identity)


def limits() -> Limits:
    """The Direct provider's Trial limits (the tray never builds a provider)."""
    return Limits(
        max_connections=direct.TRIAL_MAX_CONNECTIONS,
        slots_returned_on_removal=False,
        warn_when_remaining=direct.RESERVE_WARNING,
        production_request_is_one_way=True,
    )


def versions() -> dict[str, str]:
    """For About and diagnostics: versions only, nothing personal."""
    out = {
        "app": tallyport.__version__,
        "python": platform.python_version(),
        "windows": platform.platform(),
        "plaid_api": PLAID_API_VERSION,
    }
    try:
        import wx

        out["wx"] = str(getattr(wx, "version")())  # noqa: B009 (untyped in the stubs)
    except ImportError:
        pass
    return out


def secret_store(identity: Identity) -> SecretStore:
    return worker_wiring.secret_store(identity)


class TrayConnection:
    """The tray's database connection, which can be closed for a while and opened
    again: "Change database key" needs every connection closed (the worker can't
    leave WAL otherwise), and the new key must be read when it reopens. While closed,
    any use raises DatabaseBusy, which every reader in the tray already treats as
    "try again later"."""

    def __init__(self, opener: Callable[[], Any]) -> None:
        self._opener = opener
        self._conn: Any = opener()

    @property
    def is_open(self) -> bool:
        return self._conn is not None

    def __getattr__(self, name: str) -> Any:
        conn = self.__dict__.get("_conn")
        if conn is None:
            raise DatabaseBusy("tray connection closed")  # glossary: ok (log only)
        return getattr(conn, name)

    def suspend(self) -> None:
        """Close the connection (idempotent)."""
        conn, self._conn = self._conn, None
        if conn is not None:
            conn.close()

    def resume(self) -> None:
        """Open it again, with whatever key is stored now (idempotent)."""
        if self._conn is None:
            self._conn = self._opener()

    def close(self) -> None:
        self.suspend()


def open_with_retry(
    opener: Callable[[], Any],
    *,
    attempts: int = OPEN_ATTEMPTS,
    wait_s: float = OPEN_RETRY_S,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """Open the database, waiting out another process's migration (R5). Raises the
    last DatabaseBusy (MigrationBusy is one) if it never frees up."""
    for attempt in range(1, attempts + 1):
        try:
            return opener()
        except DatabaseBusy:
            if attempt == attempts:
                raise
            log.warning("the database is busy (attempt %d of %d); retrying", attempt, attempts)
            sleep(wait_s)
    raise AssertionError("unreachable")  # pragma: no cover


def open_tray_database(
    store: SecretStore,
    identity: Identity,
    local_appdata: str | None = None,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> TrayConnection:
    """The tray's connection: opened (and migrated) through the worker's helper, with
    a retry while another process migrates; reopened the same way after a key change."""

    def opener() -> Any:
        return open_with_retry(
            lambda: worker_wiring.open_app_database(store, identity, local_appdata), sleep=sleep
        )

    return TrayConnection(opener)


def build_services(
    identity: Identity, local_appdata: str | None = None
) -> Services:  # pragma: no cover (real Credential Manager and database)
    store = secret_store(identity)
    conn = open_tray_database(store, identity, local_appdata)
    backup = backup_service(store, identity, local_appdata)
    worker = WorkerClient(identity, work_dir=identity.data_dir(local_appdata) / "run")
    startup = RunKeyStartup(identity) if getattr(sys, "frozen", False) else None
    settings = DbSettingsStore(conn)
    sync_startup_setting(settings, startup)
    return Services(
        identity=identity,
        data=TrayData(conn),
        settings=settings,
        user_data=UserDataStore(conn),
        worker=worker,
        sync_mutex=WindowsMutex(identity.mutex_sync),
        progress_path=identity.progress_path(local_appdata),
        cancel_path=identity.cancel_path(local_appdata),
        log_dir=identity.log_dir(local_appdata),
        limits=limits(),
        scheduler=TaskScheduler(identity),
        secrets=store,
        keys=KeysAdapter(secret_keys, store, identity),
        backup=backup,
        scrubber=scrubber.default_scrubber(),
        startup=startup,
        csv=csv_export(store, identity, local_appdata),
        worker_path=worker.command[0] if len(worker.command) == 1 else "",
        versions=versions(),
        close=conn.close,
        suspend_database=conn.suspend,
        resume_database=conn.resume,
    )


def recovery_kit(
    identity: Identity, local_appdata: str | None = None
) -> RecoveryKit:  # pragma: no cover (real Credential Manager)
    """Keys and backup without the database, for the recovery screen (F31)."""
    kit = RecoveryKit(identity)
    try:
        store = secret_store(identity)
        kit.keys = KeysAdapter(secret_keys, store, identity)
    except Exception:
        log.exception("Credential Manager unavailable for recovery")
        return kit
    kit.backup = backup_service(store, identity, local_appdata)
    return kit


def backup_service(
    store: SecretStore, identity: Identity, local_appdata: str | None = None
) -> SqlBackupService:
    """Lane F's SqlBackupService over the app's database."""
    return SqlBackupService(store, ident=identity, db_path=identity.database_path(local_appdata))


def csv_export(
    store: SecretStore, identity: Identity, local_appdata: str | None = None
) -> CsvExport:
    """Lane F's CsvExporter over a read-only reader opened for each export."""
    path = identity.database_path(local_appdata)

    def open_db_reader() -> SqlReader:
        return open_reader(store, path=path, ident=identity)

    return Exporter(open_db_reader, CsvExporter)
