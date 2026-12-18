# SPDX-License-Identifier: Apache-2.0
"""The real WorkerServices, assembled from lanes A, B, C and F (integration gate).

One object per worker process (`build_services`):

- secrets: Credential Manager (`secrets.wincred.WinCredStore`), or a store a test
  passes in; the database key through `secrets.dbkey`, the one key loader;
- database: one connection on the worker's thread (reads, settings, user-data
  writes, maintenance) and one more owned by the single writer thread
  (`ThreadedSyncWriter`), which every Plaid-data write goes through (rule 21);
- migrations: run on open, after an encrypted pre-migration snapshot (rule 9). The
  tray and a worker may open an old database at the same time: the migration lock
  beside the database lets one of them snapshot and migrate while the other waits,
  then finds nothing pending (review R5);
- provider: built on first use, never at open, with the environment from
  `worker.environment.resolve_environment` and the keys for that environment. Direct
  builds its own httpx.Client with timeouts and pool limits (rule 12). Missing keys
  raise SecretUnavailable (exit SECRETS_UNAVAILABLE, the tray's recovery screen);
- lane errors are translated here into the worker's own (DatabaseInUse ->
  DatabaseInUseError, RotationFailed -> KeyRotationError, UpstreamImportError ->
  ImportFailedError, WriterError on purge -> AccountNotPurgeableError).

After a sync run finishes, the scheduled backup runs if due (backup.schedule): a
failed backup is logged and never fails the sync.
"""

from __future__ import annotations

import configparser
import datetime as dt
import logging
import sqlite3
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from tallyport import __version__
from tallyport.backup import format as backup_format
from tallyport.backup.schedule import run_if_due
from tallyport.backup.service import SqlBackupService
from tallyport.branding import Identity
from tallyport.config.settings_store import DbSettingsStore
from tallyport.contracts.platform import SecretStore, SecretUnavailable
from tallyport.contracts.products import ErrorAction, TableMap, classify
from tallyport.contracts.provider import ConnectionProvider, Environment, ProviderError
from tallyport.contracts.services import LinkSession, SyncEngine, UpdateChecker
from tallyport.contracts.settings import SettingsStore
from tallyport.contracts.storage import ItemUpdate, Rebuilder
from tallyport.contracts.worker import AccountMatch, BankStatus, RunResult, Trigger
from tallyport.link.page import DEFAULT_TEXT
from tallyport.link.session import LocalLinkSession
from tallyport.platform.windows import FileLock, migration_lock_path
from tallyport.products import ACCOUNTS, REGISTRY
from tallyport.providers.direct import DirectProvider
from tallyport.secrets import dbkey
from tallyport.secrets import keys as secret_keys
from tallyport.storage import db
from tallyport.storage.cipher import Connection, DatabaseBusy, DatabaseError
from tallyport.storage.importer import UpstreamImportError, run_import_command
from tallyport.storage.migrator import SqlMigrator, pre_migration_backup
from tallyport.storage.rebuild import SqlRebuilder
from tallyport.storage.userdata import UserDataStore
from tallyport.storage.writer import DbSyncWriter, ThreadedSyncWriter, WriterError
from tallyport.sync import health
from tallyport.sync.engine import Engine
from tallyport.sync.replace import suggest_from_db
from tallyport.sync.state import SqlStateSource
from tallyport.ui import glossary
from tallyport.worker.environment import resolve_environment
from tallyport.worker.services import (
    AccountNotPurgeableError,
    DatabaseInUseError,
    ImportFailedError,
    KeyRotationError,
    UpstreamImport,
)
from tallyport.worker.timings import StepTimings
from tallyport.worker.update_check import GitHubUpdateChecker

log = logging.getLogger(__name__)

SNAPSHOT_FOLDER: Final = "pre-migration"  # under the data folder: encrypted, same key
MIGRATION_LOCK_WAIT_S: Final = 120.0  # another process's migration: wait this long
CLIENT_USER_ID: Final = "internal.client_user_id"
# Runs that change a connection without syncing (remove, replace-apply) are logged
# under the connection trigger: sync_runs.trigger allows no other value for them.
CONNECTION_TRIGGER: Final = Trigger.LINK.value
SYNC_TRIGGERS: Final = frozenset(t.value for t in Trigger) - {Trigger.LINK.value}
# An unusable INI or upstream database; the importer has written nothing (F18).
IMPORT_FAILURES: Final = (
    UpstreamImportError,
    configparser.Error,
    sqlite3.DatabaseError,
    UnicodeDecodeError,
)
BACKUP_AFTER: Final = frozenset({RunResult.OK, RunResult.PARTIAL, RunResult.NEEDS_USER})

ProviderFactory = Callable[[Environment, secret_keys.PlaidKeys], ConnectionProvider]


def direct_provider(environment: Environment, plaid: secret_keys.PlaidKeys) -> DirectProvider:
    """Direct with the environment passed explicitly; it builds its own httpx.Client
    with timeouts and pool limits (rule 12)."""
    return DirectProvider(plaid.client_id, plaid.secret, environment)


def secret_store(identity: Identity) -> SecretStore:
    """The real store: Credential Manager under the app's own targets (rule 4)."""
    from tallyport.secrets.wincred import WinCredStore  # Windows-only import, kept late

    return WinCredStore(identity)


def link_text(key: str) -> str:
    """The Link page's text from the glossary (rule 22), its own default otherwise."""
    return glossary.t(key) if glossary.has(key) else DEFAULT_TEXT.get(key, key)


def table_maps() -> list[TableMap]:
    """Every product module's field maps, accounts first."""
    return [tm for m in (ACCOUNTS, *REGISTRY) for tm in m.tables]


def maps_by_table() -> dict[str, TableMap]:
    out: dict[str, TableMap] = {}
    for tm in table_maps():
        out.setdefault(tm.table, tm)
    return out


def snapshot_folder(identity: Identity, local_appdata: str | None = None) -> Path:
    return identity.data_dir(local_appdata) / SNAPSHOT_FOLDER


class MigrationBusy(DatabaseBusy):
    """Another process kept the database busy while this one tried to migrate it:
    nothing was changed here; open again shortly (the tray retries)."""


def open_app_database(
    store: SecretStore,
    identity: Identity,
    local_appdata: str | None = None,
    *,
    lock_wait_s: float = MIGRATION_LOCK_WAIT_S,
) -> Connection:
    """Open (creating on first run) the app's database and run pending migrations
    after an encrypted snapshot (rule 9). Shared by the worker and the tray. Raises
    what storage.db.open_database raises, SchemaTooNew, and MigrationBusy.

    Migrating holds the migration lock, and whether anything is pending is decided
    again once it is held: of two processes opening an old database together, one
    snapshots and migrates, the other waits and then finds nothing to do (R5)."""
    path = identity.database_path(local_appdata)
    conn = db.open_database(store, path=path, ident=identity, create=True)
    try:
        migrator = SqlMigrator(conn, __version__)
        if _needs_migrator(migrator):
            lock = FileLock(migration_lock_path(identity, local_appdata))
            if not lock.acquire(lock_wait_s):
                raise MigrationBusy("another process is migrating the database")
            try:
                if _needs_migrator(migrator):
                    stored = dbkey.read_key(store, identity)
                    key = stored.current if stored is not None else None
                    migrator.migrate(
                        pre_migration_backup(conn, key, snapshot_folder(identity, local_appdata))
                    )
            except DatabaseError as ex:
                if not _is_busy(ex):
                    raise
                raise MigrationBusy("the database stayed busy during a migration") from None
            finally:
                lock.release()
    except BaseException:
        conn.close()
        raise
    return conn


def _needs_migrator(migrator: SqlMigrator) -> bool:
    current = migrator.current_version()
    return current != migrator.latest_version()


def _is_busy(ex: BaseException) -> bool:
    text = str(ex).lower()
    return "locked" in text or "busy" in text


def _rows(conn: Any, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in conn.execute(sql, tuple(params)).fetchall()]


class RealWorkerServices:
    """WorkerServices over the real pieces. `store`, `provider_factory` and
    `update_checker_factory` exist for tests (memory store, FakeProvider, no network)."""

    def __init__(
        self,
        identity: Identity,
        local_appdata: str | None = None,
        *,
        store: SecretStore | None = None,
        provider_factory: ProviderFactory = direct_provider,
        update_checker_factory: Callable[[Any], UpdateChecker] | None = None,
        backup_service: Any = None,
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    ) -> None:
        self.identity = identity
        self.local_appdata = local_appdata
        self.store: SecretStore = store if store is not None else secret_store(identity)
        self.db_path = identity.database_path(local_appdata)
        self._provider_factory = provider_factory
        self._update_checker_factory = update_checker_factory or GitHubUpdateChecker
        self._backup = backup_service
        self._clock = clock
        self._conn: Connection | None = None
        self._writer: ThreadedSyncWriter | None = None
        self._provider: ConnectionProvider | None = None
        self._run_triggers: dict[int, str] = {}

    settings: SettingsStore  # set by open()

    # --- open and close ------------------------------------------------------------------
    @property
    def conn(self) -> Connection:
        if self._conn is None:
            raise RuntimeError("the worker's services are not open")
        return self._conn

    @property
    def writer(self) -> ThreadedSyncWriter:
        if self._writer is None:
            raise RuntimeError("the worker's services are not open")
        return self._writer

    def open(self) -> None:
        self._conn = open_app_database(self.store, self.identity, self.local_appdata)
        self.settings = DbSettingsStore(self._conn)
        self._open_writer()
        if not self.settings.get(CLIENT_USER_ID):
            self.settings.set(CLIENT_USER_ID, str(uuid.uuid4()))  # never personal data

    def _open_writer(self) -> None:
        def factory() -> DbSyncWriter:  # runs on the writer thread, on its own connection
            return DbSyncWriter(
                db.open_database(self.store, path=self.db_path, ident=self.identity)
            )

        self._writer = ThreadedSyncWriter(factory)

    def _close_database(self) -> None:
        if self._writer is not None:
            self._writer.close()
            self._writer = None
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def close(self) -> None:
        try:
            if self._provider is not None:
                self._provider.close()
                self._provider = None
        finally:
            self._close_database()

    # --- provider (built on first use) -----------------------------------------------------
    def provider(self) -> ConnectionProvider:
        if self._provider is None:
            environment = resolve_environment(self.settings, self.store, self.identity)
            plaid = secret_keys.load_plaid_keys(self.store, environment, self.identity)
            if plaid is None:
                raise SecretUnavailable(f"no Plaid keys are stored for {environment.value}")
            self._provider = self._provider_factory(environment, plaid)
            if self._provider.environment is not environment:
                raise RuntimeError("the provider's environment differs from the one chosen")
            log.info("provider %s in %s", self._provider.name, environment.value)
        return self._provider

    # --- runs ------------------------------------------------------------------------------
    def begin_run(self, trigger: str, *, refresh: bool) -> int:
        run_id = self.writer.begin_run(trigger, __version__, refresh=refresh)
        self._run_triggers[run_id] = trigger
        return run_id

    def close_interrupted_runs(self) -> int:
        return self.writer.close_interrupted_runs()

    def finish_run(self, run_id: int, result: str, error_summary: str | None) -> None:
        self.writer.finish_run(run_id, result, error_summary)
        trigger = self._run_triggers.pop(run_id, "")
        if trigger in SYNC_TRIGGERS and result in BACKUP_AFTER:
            self._backup_if_due()

    def _backup_if_due(self) -> None:
        """The scheduled backup (F11) after a sync; it never fails the sync."""
        try:
            folder = str(self.settings.get("backup.folder") or "")
            if not folder:
                return
            info = run_if_due(
                self.backup_service(),
                Path(folder),
                str(self.settings.get("backup.schedule")),
                int(self.settings.get("backup.keep")),
                self._clock(),
            )
            if info is not None:
                log.info("scheduled backup written")
        except Exception as ex:
            log.error("scheduled backup failed: %s", type(ex).__name__)

    def backup_service(self) -> Any:
        if self._backup is None:
            self._backup = SqlBackupService(self.store, ident=self.identity, db_path=self.db_path)
        return self._backup

    def sync_engine(self, run_id: int) -> SyncEngine:
        timings = StepTimings(self.step_timings())

        def learned(item_id: str, step: str) -> int | None:
            return timings.expected_ms(item_id, step) if timings.get(item_id, step) else None

        return Engine(
            run_id,
            self.provider(),
            self.writer,
            SqlStateSource(self.conn),
            self.store,
            identity=self.identity,
            timings=learned,
        )

    def bank_names(self) -> Mapping[str, str]:
        return {
            str(r[0]): str(r[1] or "")
            for r in _rows(
                self.conn,
                "SELECT connection_id, connection_name FROM v_status WHERE scope = 'bank'",
            )
        }

    def step_phases(self) -> Mapping[str, str]:
        return {m.name: m.phase.value for m in REGISTRY}

    def step_timings(self) -> Sequence[tuple[str, str, int, int]]:
        return [
            (str(r[0]), str(r[1]), int(r[2]), int(r[3]))
            for r in _rows(
                self.conn, "SELECT item_id, step, ewma_ms, samples FROM sync_step_timings"
            )
        ]

    def save_step_timings(self, rows: Sequence[tuple[str, str, int, int]]) -> None:
        if not rows:
            return
        now = db.utc_now()
        with db.transaction(self.conn):
            self.conn.executemany(
                "INSERT INTO sync_step_timings (item_id, step, ewma_ms, samples, updated_at)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT (item_id, step) DO UPDATE SET"
                " ewma_ms = excluded.ewma_ms, samples = excluded.samples,"
                " updated_at = excluded.updated_at",
                [(*r, now) for r in rows],
            )

    # --- status ------------------------------------------------------------------------------
    def bank_statuses(self) -> list[BankStatus]:
        return [
            BankStatus(str(r[0]), str(r[1] or ""), str(r[2]), r[3])
            for r in _rows(
                self.conn,
                "SELECT connection_id, bank, health, error_code FROM v_status"
                " WHERE scope = 'bank' AND health <> 'archived' ORDER BY connection_name",
            )
        ]

    # --- connections -------------------------------------------------------------------------
    def _items_used(self) -> int:
        """Connections ever linked in the provider's environment, removed and archived
        ones included: a removal never gives a slot back (rule 3)."""
        env = self.provider().environment.value
        row = self.conn.execute("SELECT COUNT(*) FROM items WHERE plaid_env = ?", (env,)).fetchone()
        return int(row[0])

    def _open_accounts(self, item_id: str) -> frozenset[str]:
        return frozenset(
            str(r[0])
            for r in _rows(
                self.conn,
                "SELECT account_id FROM accounts WHERE item_id = ? AND closed_at IS NULL"
                " AND replaced_by_account_id IS NULL",
                (item_id,),
            )
        )

    def _account_keys(self, item_id: str, account_ids: Sequence[str] | None = None) -> list[str]:
        keys = [
            (str(r[0]), str(r[1]))
            for r in _rows(
                self.conn,
                "SELECT account_id, account_key FROM accounts WHERE item_id = ?"
                " AND account_key IS NOT NULL",
                (item_id,),
            )
        ]
        wanted = None if account_ids is None else set(account_ids)
        return sorted({k for a, k in keys if wanted is None or a in wanted})

    def _exclude_deselected(self, item_id: str, account_ids: Sequence[str]) -> None:
        """Update mode: accounts no longer shared are excluded, their history kept;
        the tray offers to purge them (F25)."""
        users = UserDataStore(self.conn)
        for key in self._account_keys(item_id, account_ids):
            users.set_account_fields(key, included=False)
        log.info("excluded %d accounts no longer shared", len(account_ids))

    def link_session(self, run_id: int) -> LinkSession:
        return LocalLinkSession(
            run_id,
            self.provider(),
            self.store,
            self.writer,
            client_user_id=str(self.settings.get(CLIENT_USER_ID)),
            items_used=self._items_used,
            open_accounts=self._open_accounts,
            on_deselected=self._exclude_deselected,
            identity=self.identity,
            text=link_text,
        )

    def record_linked_item(self, run_id: int, item_id: str) -> None:
        provider = self.provider()
        update = ItemUpdate(run_id=run_id, item_id=item_id, phase="link")
        update.item_fields = {
            "provider": provider.name,
            "plaid_env": provider.environment.value,
            "status": "active",
            "plaid_json": "{}",
        }
        self.writer.commit_item(update)

    def connections_remaining(self) -> int | None:
        limit = self.provider().limits().max_connections
        return None if limit is None else max(0, limit - self._items_used())

    def suggest_matches(self, old_item_id: str, new_item_id: str) -> list[AccountMatch]:
        conn: Any = self.conn  # sqlcipher3 and sqlite3 connections share one API
        return suggest_from_db(conn, old_item_id, new_item_id)

    def apply_replacement(
        self, old_item_id: str, new_item_id: str, matches: Sequence[AccountMatch]
    ) -> None:
        run_id = self.begin_run(CONNECTION_TRIGGER, refresh=False)
        try:
            self.writer.apply_replace(run_id, old_item_id, new_item_id, matches)
        except BaseException:
            self.finish_run(run_id, RunResult.FAILED.value, "replace")
            raise
        self.finish_run(run_id, RunResult.OK.value, None)

    def remove_connection(self, item_id: str, *, keep_data: bool) -> None:
        """/item/remove once (never retried), then archive locally in one commit with
        the call's request_id. ITEM_NOT_FOUND means it is already gone at Plaid. Without
        keep_data, every account's stored Plaid rows are purged as well."""
        row = self.conn.execute("SELECT 1 FROM items WHERE item_id = ?", (item_id,)).fetchone()
        if row is None:
            raise KeyError("no such bank connection")
        token = secret_keys.load_access_token(self.store, item_id, self.identity)
        run_id = self.begin_run(CONNECTION_TRIGGER, refresh=False)
        try:
            update = ItemUpdate(run_id=run_id, item_id=item_id, phase="link")
            if token:
                try:
                    update.calls.append(self.provider().remove_item(token))
                except ProviderError as err:
                    if classify(err.error_code) is not ErrorAction.DISCONNECTED:
                        raise
                    update.calls.append(health.error_response(err))
            update.item_fields = {"status": "removed", "archived_at": db.utc_now()}
            self.writer.commit_item(update)
            if not keep_data:
                users = UserDataStore(self.conn)
                for key in self._account_keys(item_id):
                    users.set_account_fields(key, included=False)
                    self.writer.purge_account(key)
            secret_keys.delete_access_token(self.store, item_id, self.identity)
        except ProviderError as err:
            self.finish_run(run_id, RunResult.FAILED.value, err.error_code)
            raise
        except BaseException:
            self.finish_run(run_id, RunResult.FAILED.value, "internal error")
            raise
        self.finish_run(run_id, RunResult.OK.value, None)
        log.info("connection removed (keep data: %s)", keep_data)

    # --- updates -----------------------------------------------------------------------------
    def update_checker(self) -> UpdateChecker:
        return self._update_checker_factory(self.settings)

    # --- uninstall ---------------------------------------------------------------------------
    def connection_ids(self) -> list[str]:
        return [
            str(r[0])
            for r in _rows(
                self.conn,
                "SELECT item_id FROM items WHERE archived_at IS NULL AND status <> 'removed'"
                " ORDER BY item_id",
            )
        ]

    def delete_backups(self) -> list[str]:
        folder = str(self.settings.get("backup.folder") or "")
        if not folder:
            return []
        deleted = []
        for path in backup_format.backup_files(self.identity, Path(folder)):
            path.unlink()
            deleted.append(path.name)
        return deleted

    # --- database maintenance ----------------------------------------------------------------
    def purge_account(self, account_key: str) -> dict[str, int]:
        try:
            return self.writer.purge_account(account_key)
        except WriterError as ex:
            raise AccountNotPurgeableError(str(ex)) from None

    def finish_interrupted_rotation(self) -> bool:
        if not self.db_path.exists():
            return False
        return dbkey.finish_interrupted_rotation(self.db_path, self.store, self.identity)

    def rotate_database_key(self) -> None:
        self._close_database()  # rotation needs the file to itself
        try:
            dbkey.rotate_database_key(self.db_path, self.store, self.identity)
        except dbkey.DatabaseInUse:
            raise DatabaseInUseError("another program has the database open") from None
        except dbkey.RotationFailed:
            raise KeyRotationError("the database key could not be rotated") from None
        finally:
            self.open()

    def rebuilder(self) -> Rebuilder:
        stored = dbkey.read_key(self.store, self.identity)
        backup = pre_migration_backup(
            self.conn,
            stored.current if stored is not None else None,
            snapshot_folder(self.identity, self.local_appdata),
        )
        return SqlRebuilder(self.conn, table_maps(), backup=backup)

    def import_upstream(self, ini: Path, db_file: Path, *, secure_delete: bool) -> UpstreamImport:
        # Built lazily: the import may itself store the Plaid keys the provider needs.
        def get_item(access_token: str) -> Any:
            return self.provider().get_item(access_token)

        try:
            result = run_import_command(
                ini,
                self.conn,
                self.store,
                get_item,
                maps_by_table(),
                app_version=__version__,
                upstream_db=db_file,
                delete_leftovers=secure_delete,
                ident=self.identity,
            )
        except IMPORT_FAILURES as ex:
            raise ImportFailedError(type(ex).__name__) from None
        statuses = {b.item_id: b for b in self.bank_statuses()}
        banks = [statuses.get(i, BankStatus(i, "", "error")) for i in result.item_ids]
        return UpstreamImport(result.run_id, banks, list(result.warnings))


def build_services(
    identity: Identity, local_appdata: str | None = None, **kw: Any
) -> RealWorkerServices:
    """The worker's services. Nothing is opened here: the worker settles an
    interrupted key rotation first, then calls open()."""
    return RealWorkerServices(identity, local_appdata, **kw)
