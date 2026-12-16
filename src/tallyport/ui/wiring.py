# SPDX-License-Identifier: Apache-2.0
"""The real tray services, assembled from the other lanes' modules.

Lanes A (user data store), B (Credential Manager, database key, settings store,
keys, scrubber), C (provider limits) and F (backup) are looked up by module name,
so the tray builds before they merge; a missing piece raises ServicesNotWired,
which the tray reports instead of crashing. At the integration gate the
coordinator may replace the lookups with direct imports (plan: Integration gate).

Errors that mean "keys unreadable" (SecretUnavailable and its subclasses, a wrong
database key) propagate: the tray opens the recovery screen (F31).
"""

from __future__ import annotations

import importlib
import logging
import platform
import sys
from types import ModuleType
from typing import Any, Final

import tallyport
from tallyport.branding import Identity
from tallyport.contracts.provider import PLAID_API_VERSION, Limits
from tallyport.platform.windows import TaskScheduler, WindowsMutex
from tallyport.ui.csvexport import Exporter
from tallyport.ui.data import TrayData
from tallyport.ui.options import sync_startup_setting
from tallyport.ui.platform import RunKeyStartup
from tallyport.ui.services import TRIAL_LIMITS, CsvExport, RecoveryKit, Services
from tallyport.ui.workerclient import WorkerClient

log = logging.getLogger(__name__)

PKG: Final = __name__.split(".")[0]  # the top package, never written as a literal
MODULES: Final = {
    "wincred": f"{PKG}.secrets.wincred",
    "dbkey": f"{PKG}.secrets.dbkey",
    "keys": f"{PKG}.secrets.keys",
    "scrubber": f"{PKG}.secrets.scrubber",
    "logsetup": f"{PKG}.secrets.logsetup",
    "settings": f"{PKG}.config.settings_store",
    "userdata": f"{PKG}.storage.userdata",
    "direct": f"{PKG}.providers.direct",
    "backup": f"{PKG}.backup",
    "export": f"{PKG}.export",
    "reader": f"{PKG}.reader",
}
PROCESS_NAME: Final = "tray"


class ServicesNotWired(Exception):
    """A lane's module is missing from this build (before the integration gate)."""


def module(name: str) -> ModuleType:
    try:
        return importlib.import_module(MODULES[name])
    except ImportError as ex:
        raise ServicesNotWired(MODULES[name]) from ex


def optional(name: str) -> ModuleType | None:
    try:
        return module(name)
    except ServicesNotWired:
        return None


def setup_logging() -> None:  # pragma: no cover (process-wide side effects)
    """Scrubbed file logging and crash hooks first (rules 4 and 19). Without lane B's
    module, log nothing rather than log unscrubbed, and give the windowed build
    harmless streams."""
    import os

    mod = optional("logsetup")
    if mod is None:
        for name in ("stdout", "stderr"):
            if getattr(sys, name) is None:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
        logging.getLogger().addHandler(logging.NullHandler())
        return
    mod.setup_logging(PROCESS_NAME)


class KeysAdapter:
    """ui.services.KeyService over lane B's `secrets.keys`."""

    def __init__(self, keys: ModuleType, store: Any, identity: Identity) -> None:
        self._k = keys
        self._store = store
        self._identity = identity
        self.min_passphrase_length = int(getattr(keys, "MIN_BACKUP_PASSPHRASE_LENGTH", 12))

    def _env(self, environment: str) -> Any:
        from tallyport.contracts.provider import Environment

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
    direct = optional("direct")
    if direct is None:
        return TRIAL_LIMITS
    try:
        return Limits(
            max_connections=int(direct.TRIAL_MAX_CONNECTIONS),
            slots_returned_on_removal=False,
            warn_when_remaining=int(direct.RESERVE_WARNING),
            production_request_is_one_way=True,
        )
    except AttributeError, TypeError, ValueError:
        return TRIAL_LIMITS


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


def secret_store(identity: Identity) -> Any:
    return module("wincred").WinCredStore(identity)


def build_services(
    identity: Identity, local_appdata: str | None = None
) -> Services:  # pragma: no cover (real Credential Manager and database)
    store = secret_store(identity)
    conn = module("dbkey").open_database(
        identity.database_path(local_appdata), store, identity, create=True
    )
    keys_mod = optional("keys")
    scrub = optional("scrubber")
    backup = backup_service(store, identity, local_appdata)
    worker = WorkerClient(identity, work_dir=identity.data_dir(local_appdata) / "run")
    startup = RunKeyStartup(identity) if getattr(sys, "frozen", False) else None
    settings = module("settings").DbSettingsStore(conn)
    sync_startup_setting(settings, startup)
    return Services(
        identity=identity,
        data=TrayData(conn),
        settings=settings,
        user_data=module("userdata").UserDataStore(conn),
        worker=worker,
        sync_mutex=WindowsMutex(identity.mutex_sync),
        progress_path=identity.progress_path(local_appdata),
        cancel_path=identity.cancel_path(local_appdata),
        log_dir=identity.log_dir(local_appdata),
        limits=limits(),
        scheduler=TaskScheduler(identity),
        secrets=store,
        keys=KeysAdapter(keys_mod, store, identity) if keys_mod else None,
        backup=backup,
        scrubber=scrub.default_scrubber() if scrub else None,
        startup=startup,
        csv=csv_export(store, identity, local_appdata),
        worker_path=worker.command[0] if len(worker.command) == 1 else "",
        versions=versions(),
        close=conn.close,
    )


def recovery_kit(
    identity: Identity, local_appdata: str | None = None
) -> RecoveryKit:  # pragma: no cover (real Credential Manager)
    """Keys and backup without the database, for the recovery screen (F31)."""
    kit = RecoveryKit(identity)
    try:
        store = secret_store(identity)
        keys_mod = optional("keys")
        kit.keys = KeysAdapter(keys_mod, store, identity) if keys_mod else None
    except Exception:
        log.exception("Credential Manager unavailable for recovery")
        return kit
    try:
        kit.backup = backup_service(store, identity, local_appdata)
    except Exception:
        log.exception("backup service unavailable for recovery")
    return kit


def backup_service(
    store: Any, identity: Identity, local_appdata: str | None = None
) -> Any:  # pragma: no cover (real database and Credential Manager)
    """Lane F's SqlBackupService over the app's database, or None if not built in."""
    backup_mod = optional("backup")
    if backup_mod is None or not hasattr(backup_mod, "SqlBackupService"):
        return None
    return backup_mod.SqlBackupService(
        store, ident=identity, db_path=identity.database_path(local_appdata)
    )


def csv_export(
    store: Any, identity: Identity, local_appdata: str | None = None
) -> CsvExport | None:  # pragma: no cover (real database and Credential Manager)
    """Lane F's CsvExporter over a read-only reader opened for each export."""
    export_mod, reader_mod = optional("export"), optional("reader")
    if export_mod is None or reader_mod is None:
        return None
    path = identity.database_path(local_appdata)

    def open_reader() -> Any:
        return reader_mod.open_reader(store, path=path, ident=identity)

    return Exporter(open_reader, export_mod.CsvExporter)
