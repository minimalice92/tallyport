# SPDX-License-Identifier: Apache-2.0
"""Encrypted backups that carry the bank connections (rules 10 and 16, F11, F31).

`SqlBackupService` implements contracts.services.BackupService. The file format is
in `backup.format`. Plain text of the database or a token never touches the disk:
the database is exported straight into an encrypted copy, and the tokens are written
into a second encrypted database.

Restore must run while no other process holds the database open (the tray asks the
worker to stop and closes its own connections first); it checks that before it
changes anything. It keeps the database it replaces next to it as
``<name>.before-restore-<time>``, encrypted with the key it already had, and never
deletes a stored token.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import re
import secrets
import shutil
import tempfile
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

from tallyport import __version__
from tallyport.backup import format as fmt
from tallyport.backup.format import (
    BackupCorrupt,
    BackupError,
    BackupTooNew,
    DerivedKeys,
    KdfParams,
    Manifest,
    PassphraseMissing,
    WrongPassphrase,
)
from tallyport.branding import Identity, identity
from tallyport.contracts.platform import SecretStore, SecretUnavailable
from tallyport.contracts.services import BACKUP_FORMAT_VERSION, BackupInfo
from tallyport.secrets import dbkey
from tallyport.secrets import keys as secret_keys
from tallyport.storage import cipher, migrations

log = logging.getLogger(__name__)

BEFORE_RESTORE: Final = ".before-restore-"
# WAL files move before the main file, so a failure part-way leaves the main file
# in place; every move is undone on failure anyway.
_SIDE_FILES: Final = ("-wal", "-shm", "")
INACTIVE_STATUSES: Final = ("removed", "archived")  # no token expected
STALE_TEMP_AGE_S: Final = 24 * 3600
_TEMP_DIR = re.compile(r"(?:bk|vf|rs)-[a-z0-9_]{8}")
CLIENT_ID_META: Final = "client_id_sha256"

# Glossary key names for lane E (ui/glossary.py owns the text).
GLOSSARY_TOKEN_MISSING: Final = "backup.error.token_missing"  # noqa: S105 (a key name)
GLOSSARY_NEWER_CONNECTIONS: Final = "backup.restore.newer_connections"
GLOSSARY_CLIENT_ID_MISMATCH: Final = "backup.restore.client_id_mismatch"
GLOSSARY_RESTORE_BUSY: Final = "backup.restore.busy"


class RestoreBusy(BackupError):
    """The live database is open in another process; close it and try again."""

    glossary_key = GLOSSARY_RESTORE_BUSY


class TokenMissing(BackupError):
    """A connection that should have a sign-in has no stored token, so the backup
    would not carry it (rule 10). Nothing is written. `connections` holds the
    connection names (nickname, else bank name); never a token."""

    glossary_key = GLOSSARY_TOKEN_MISSING

    def __init__(self, connections: list[str]) -> None:
        super().__init__(f"{len(connections)} bank connection(s) have no stored sign-in")
        self.connections = connections


class NewerConnections(BackupError):
    """The current database has connections the backup doesn't know: restoring would
    drop them from the app. Raised unless restore gets drop_newer_connections=True.
    Their tokens stay in the store either way. `connections` holds their names."""

    glossary_key = GLOSSARY_NEWER_CONNECTIONS

    def __init__(self, connections: list[str]) -> None:
        super().__init__(f"{len(connections)} bank connection(s) were added after this backup")
        self.connections = connections


_CONNECTIONS_SQL: Final = (
    "SELECT i.item_id, i.status,"
    " COALESCE(NULLIF(cs.nickname, ''), NULLIF(i.institution_name, ''), i.item_id)"
    " FROM items i LEFT JOIN connection_settings cs ON cs.item_id = i.item_id"
    " ORDER BY i.item_id"
)


def client_id_fingerprint(client_id: str) -> str:
    """SHA-256 of the Plaid client ID, kept inside the encrypted token store so a
    restore can tell whether the keys on this PC belong to the same Plaid account."""
    return hashlib.sha256(b"plaid-client-id:" + client_id.strip().encode("utf-8")).hexdigest()


def _clean_stale(folder: Path, now: float) -> None:
    """Remove staging folders a crash left behind (only our own names, a day old)."""
    if not folder.is_dir():
        return
    for child in folder.iterdir():
        try:
            if (
                child.is_dir()
                and _TEMP_DIR.fullmatch(child.name)
                and now - child.stat().st_mtime > STALE_TEMP_AGE_S
            ):
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            continue


def _raw(key: bytes) -> str:
    """ATTACH ... KEY value for a raw 256-bit key (hex only, so nothing to quote)."""
    if len(key) != cipher.KEY_BYTES:
        raise ValueError("key must be 32 bytes")
    return f"x'{key.hex()}'"


def _export(conn: Any, dest: Path, key: bytes, before: Callable[[], None] | None = None) -> None:
    """Copy the whole database behind `conn` into a new file encrypted with `key`.

    The export runs in one read transaction, so the copy is consistent while the
    worker writes; `before` runs inside the same transaction (e.g. to read item IDs
    that match the copy). ATTACH and DETACH must stay outside the transaction."""
    conn.execute("ATTACH DATABASE ? AS backup_copy KEY ?", (str(dest), _raw(key)))
    try:
        conn.execute("BEGIN")
        try:
            if before is not None:
                before()
            conn.execute("SELECT sqlcipher_export('backup_copy')")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
    finally:
        conn.execute("DETACH DATABASE backup_copy")


def _quick_check(conn: Any) -> None:
    rows = conn.execute("PRAGMA quick_check").fetchall()
    if [r[0] for r in rows] != ["ok"]:
        raise BackupCorrupt("the backup's database failed its integrity check")


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(microsecond=0)


class SqlBackupService:
    """BackupService over the app's SQLCipher database and a SecretStore.

    Tokens are found by reading every items.item_id from the database and then
    Identity.cred_item(id) by name; the store is never listed."""

    def __init__(
        self,
        store: SecretStore,
        *,
        ident: Identity | None = None,
        db_path: Path | None = None,
        app_version: str = __version__,
        kdf: KdfParams | None = None,
        clock: Callable[[], dt.datetime] = _utc_now,
    ) -> None:
        self.store = store
        self.ident = ident or identity()
        self.db_path = db_path or self.ident.database_path()
        self.app_version = app_version
        self.kdf = kdf or KdfParams()
        self.clock = clock

    # --- Back up --------------------------------------------------------------------

    def _passphrase(self) -> str:
        passphrase = secret_keys.load_backup_passphrase(self.store, self.ident)
        if not passphrase:
            raise PassphraseMissing("no backup passphrase is set")
        secret_keys.note_typed_secret(passphrase)
        return passphrase

    def _client_fingerprint(self) -> str | None:
        try:
            client_id = self.store.get(self.ident.cred_client_id)
        except SecretUnavailable:
            return None
        return client_id_fingerprint(client_id) if client_id else None

    def back_up(self, folder: Path) -> BackupInfo:
        """Write, then verify, a new backup in `folder`. Nothing is left in `folder`
        unless the backup verified, so a backup file on disk always verified when it
        was written."""
        passphrase = self._passphrase()
        params = KdfParams(
            log2_n=self.kdf.log2_n, r=self.kdf.r, p=self.kdf.p, salt=secrets.token_bytes(16)
        )
        derived = fmt.derive_keys(passphrase, params)
        created = self.clock()
        folder.mkdir(parents=True, exist_ok=True)
        _clean_stale(folder, time.time())
        with tempfile.TemporaryDirectory(prefix="bk-", dir=folder) as tmp:
            stage = Path(tmp)
            schema_version, connections = self._export_database(stage / fmt.DATABASE, derived)
            tokens = self._read_tokens(connections)
            manifest = Manifest(
                format_version=BACKUP_FORMAT_VERSION,
                schema_version=schema_version,
                app_version=self.app_version,
                created_at=created,
                item_count=len(tokens),
                kdf=params,
                sha256={fmt.DATABASE: fmt.sha256_file(stage / fmt.DATABASE), fmt.TOKENS: ""},
            )
            extra = {}
            if (fingerprint := self._client_fingerprint()) is not None:
                extra[CLIENT_ID_META] = fingerprint
            self._write_tokens(stage / fmt.TOKENS, derived.tokens, tokens, manifest, extra)
            manifest.sha256[fmt.TOKENS] = fmt.sha256_file(stage / fmt.TOKENS)
            dest = self._free_name(folder, created)
            part = stage / (dest.name + ".part")
            with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED) as z:
                z.writestr(fmt.MANIFEST, manifest.to_json())
                for member in fmt.MEMBERS:
                    z.write(stage / member, member)
            with part.open("rb+") as f:
                os.fsync(f.fileno())
            self._verify(part, derived)
            part.replace(dest)
        log.info(
            "backup written: format %d, schema %d, %d connection(s)",
            manifest.format_version,
            manifest.schema_version,
            manifest.item_count,
        )
        return self._info(dest, manifest)

    def _export_database(
        self, dest: Path, derived: DerivedKeys
    ) -> tuple[int, list[tuple[str, str, str]]]:
        conn = dbkey.open_database(self.db_path, self.store, self.ident)
        seen: dict[str, Any] = {}

        def read_ids() -> None:
            seen["schema"] = migrations.current_version(conn)
            seen["items"] = [tuple(r) for r in conn.execute(_CONNECTIONS_SQL)]

        try:
            _export(conn, dest, derived.database, read_ids)
        finally:
            conn.close()
        return int(seen["schema"]), list(seen["items"])

    def _read_tokens(self, connections: list[tuple[str, str, str]]) -> dict[str, str]:
        """Every stored token for an item in the database. A removed or archived
        connection may have none; any other connection without one fails the backup
        (TokenMissing), so a backup never silently loses a connection that older
        backups still carry. SecretUnavailable propagates for the same reason."""
        tokens: dict[str, str] = {}
        missing: list[str] = []
        for item_id, status, name in connections:
            token = secret_keys.load_access_token(self.store, item_id, self.ident)
            if token:
                tokens[item_id] = token
            elif status not in INACTIVE_STATUSES:
                missing.append(name)
        if missing:
            raise TokenMissing(missing)
        return tokens

    @staticmethod
    def _write_tokens(
        path: Path, key: bytes, tokens: dict[str, str], manifest: Manifest, extra: dict[str, str]
    ) -> None:
        conn = cipher.open_encrypted(path, key)
        try:
            conn.execute("PRAGMA journal_mode = DELETE")  # one self-contained file
            conn.execute("BEGIN")
            for statement in fmt.TOKEN_STORE_SCHEMA:
                conn.execute(statement)
            conn.executemany("INSERT INTO tokens VALUES (?, ?)", sorted(tokens.items()))
            meta = {**extra, **manifest.authenticated_fields()}
            conn.executemany("INSERT INTO meta VALUES (?, ?)", sorted(meta.items()))
            conn.execute("COMMIT")
        finally:
            conn.close()

    def _free_name(self, folder: Path, created: dt.datetime) -> Path:
        seq = 0
        while (dest := folder / fmt.backup_name(self.ident, created, seq)).exists():
            seq += 1
        return dest

    # --- Verify and read ------------------------------------------------------------

    def _verify(self, path: Path, derived: DerivedKeys) -> dict[str, str]:
        """Full check with the keys: structure, both members open, meta matches the
        manifest, database passes quick_check. Returns the tokens."""
        manifest = fmt.check_structure(path, BACKUP_FORMAT_VERSION)
        with tempfile.TemporaryDirectory(prefix="vf-", dir=path.parent) as tmp:
            stage = Path(tmp)
            fmt.extract(path, manifest, stage)
            tokens, _ = _open_tokens(stage / fmt.TOKENS, derived.tokens, manifest)
            conn = _open_member(stage / fmt.DATABASE, derived.database)
            try:
                _quick_check(conn)
            finally:
                conn.close()
        return tokens

    def verify(self, path: Path, passphrase: str) -> BackupInfo:
        """Check a backup completely with its passphrase, changing nothing."""
        secret_keys.note_typed_secret(passphrase)
        manifest = fmt.check_structure(path, BACKUP_FORMAT_VERSION)
        self._verify(path, fmt.derive_keys(passphrase, manifest.kdf))
        return self._info(path, manifest)

    def list_backups(self, folder: Path) -> list[BackupInfo]:
        """Readable backups in `folder`, newest first. A damaged or crafted file is
        skipped and logged by name, never allowed to stop the listing."""
        found: list[BackupInfo] = []
        for path in fmt.backup_files(self.ident, folder):
            try:
                found.append(self._info(path, fmt.read_manifest(path, BACKUP_FORMAT_VERSION)))
            except Exception:  # read_manifest only raises BackupError; belt and braces
                log.warning("unreadable backup skipped: %s", path.name)
        return found

    @staticmethod
    def _info(path: Path, manifest: Manifest) -> BackupInfo:
        return BackupInfo(
            path=path,
            created_at=manifest.created_at,
            format_version=manifest.format_version,
            schema_version=manifest.schema_version,
            app_version=manifest.app_version,
            item_count=manifest.item_count,
        )

    # --- Restore ----------------------------------------------------------------------

    def restore(
        self, path: Path, passphrase: str, *, drop_newer_connections: bool = False
    ) -> BackupInfo:
        """Put the backup's database in place and every token back in the store.

        Order: everything is checked (backup structure, passphrase, integrity, that
        no other process holds the database, newer connections) before the key, a
        token or the database file changes.

        - Works on a new PC and from the recovery screen (F31): a missing or
          unreadable database key is replaced by a new one.
        - If the current database has connections the backup lacks, NewerConnections
          is raised unless drop_newer_connections=True (the user confirmed). Their
          tokens stay in the store either way; no token is ever deleted.
        - The current database, if any, is kept beside the restored one.
        - A backup from an older schema is restored as is; the normal start-up
          migration brings it forward (with its own backup first, rule 9).
        - `last_warnings` lists glossary keys to show afterwards, e.g. when the
          backup was made with a different Plaid client ID than the one stored."""
        self.last_warnings = []
        secret_keys.note_typed_secret(passphrase)
        manifest = fmt.check_structure(path, BACKUP_FORMAT_VERSION)
        if manifest.schema_version > int(migrations.LATEST):
            raise BackupTooNew("this backup comes from a newer version of the app")
        derived = fmt.derive_keys(passphrase, manifest.kdf)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        _clean_stale(self.db_path.parent, time.time())
        with tempfile.TemporaryDirectory(prefix="rs-", dir=self.db_path.parent) as tmp:
            stage = Path(tmp)
            fmt.extract(path, manifest, stage)
            tokens, meta = _open_tokens(stage / fmt.TOKENS, derived.tokens, manifest)
            src = _open_member(stage / fmt.DATABASE, derived.database, writable=True)
            try:
                _quick_check(src)
                backup_items = {str(r[0]) for r in src.execute("SELECT item_id FROM items")}
                self._check_not_busy()
                newer = [
                    name
                    for item_id, status, name in self._live_connections()
                    if item_id not in backup_items and status not in INACTIVE_STATUSES
                ]
                if newer and not drop_newer_connections:
                    raise NewerConnections(newer)
                live_key = self._live_key()
                fresh = stage / "restored.db"
                _export(src, fresh, live_key)
            finally:
                src.close()
            check = cipher.open_encrypted(fresh, live_key)
            try:
                _quick_check(check)
                check.execute("PRAGMA journal_mode = DELETE")
            finally:
                check.close()
            for item_id, token in tokens.items():
                secret_keys.save_access_token(self.store, item_id, token, self.ident)
            self._swap_in(fresh)
        self._keep_passphrase(passphrase)
        current = self._client_fingerprint()
        if CLIENT_ID_META in meta and current is not None and meta[CLIENT_ID_META] != current:
            log.warning("the backup was made with a different Plaid client ID")
            self.last_warnings.append(GLOSSARY_CLIENT_ID_MISMATCH)
        if newer:
            log.warning("restore dropped %d newer connection(s); tokens kept", len(newer))
        log.info(
            "backup restored: format %d, schema %d, %d connection(s)",
            manifest.format_version,
            manifest.schema_version,
            len(tokens),
        )
        return self._info(path, manifest)

    last_warnings: list[str]

    def _live_connections(self) -> list[tuple[str, str, str]]:
        """Connections in the current database, read-only, without changing the
        key. Empty if there is no database or it can't be opened (then nothing in it
        can be lost to the restore that isn't already lost)."""
        if not self.db_path.exists():
            return []
        try:
            conn = dbkey.open_database(self.db_path, self.store, self.ident, read_only=True)
        except Exception:
            return []
        try:
            return [(str(a), str(b), str(c)) for a, b, c in conn.execute(_CONNECTIONS_SQL)]
        except cipher.DatabaseError:
            return []
        finally:
            conn.close()

    def _check_not_busy(self) -> None:
        """Rename each live file to a probe name and back. Windows refuses the rename
        while any process (SQLite included) has the file open, so this finds a
        running tray or worker before anything changes."""
        for side in _SIDE_FILES:
            live = Path(str(self.db_path) + side)
            if not live.exists():
                continue
            probe = live.with_name(live.name + ".busy-check")
            try:
                live.replace(probe)
            except OSError:
                raise RestoreBusy("the database is in use; close the app and try again") from None
            for attempt in range(20):
                try:
                    probe.replace(live)
                    break
                except OSError:
                    if attempt == 19:
                        raise
                    time.sleep(0.05)

    def _live_key(self) -> bytes:
        """The key the restored database will use (rotation-aware, lane B's dbkey).

        - A readable stored key is kept, so the database moved aside stays readable.
        - An interrupted rotation is settled first on the key that opens the current
          database; if neither does, or there is no database, on the newer key.
        - A missing or unreadable key is replaced by a new one: the current
          database could not be opened with it anyway (recovery screen, F31)."""
        target = self.ident.cred_db_key
        try:
            stored = dbkey.read_key(self.store, self.ident)
        except SecretUnavailable:
            log.warning("database key unreadable; a new key is made for the restore")
            self.store.delete(target)
            stored = None
        if stored is None:
            return dbkey.create_key(self.store, self.ident)
        if stored.rotating:
            try:
                dbkey.finish_interrupted_rotation(self.db_path, self.store, self.ident)
            except cipher.WrongKeyError, cipher.DatabaseError, OSError:
                self.store.set(target, dbkey.encode_key(stored.current))
            settled = dbkey.read_key(self.store, self.ident)
            return settled.current if settled is not None else stored.current
        return stored.current

    def _aside_base(self) -> str:
        """A moved-aside name no existing file has: microseconds plus a counter."""
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")
        seq = 0
        while True:
            base = f"{self.db_path}{BEFORE_RESTORE}{stamp}" + (f"-{seq}" if seq else "")
            if not any(Path(base + side).exists() for side in _SIDE_FILES):
                return base
            seq += 1

    def _swap_in(self, fresh: Path) -> None:
        """Move the current database (WAL files first) aside, then the new one in.
        Any failure puts every moved file back."""
        base = self._aside_base()
        moved: list[tuple[Path, Path]] = []
        try:
            for side in _SIDE_FILES:
                live = Path(str(self.db_path) + side)
                if live.exists():
                    aside = Path(base + side)
                    live.replace(aside)
                    moved.append((aside, live))
            fresh.replace(self.db_path)
        except OSError as ex:
            for aside, live in reversed(moved):
                aside.replace(live)
            if isinstance(ex, PermissionError):
                raise RestoreBusy("the database is in use; close the app and try again") from None
            raise

    def _keep_passphrase(self, passphrase: str) -> None:
        """On a new PC the passphrase isn't stored yet; store it so scheduled backups
        run unattended. An existing one is never overwritten. The minimum length is
        enforced by lane B's save_backup_passphrase."""
        try:
            if secret_keys.load_backup_passphrase(self.store, self.ident):
                return
        except SecretUnavailable:
            self.store.delete(self.ident.cred_backup_passphrase)
        try:
            secret_keys.save_backup_passphrase(self.store, passphrase, self.ident)
        except ValueError:
            log.warning("restore passphrase is shorter than the minimum; not stored")

    # --- Retention --------------------------------------------------------------------

    def prune(self, folder: Path, keep: int) -> list[Path]:
        """Delete all but the `keep` newest backups, never the newest one that
        verifies (structure and hashes, which needs no passphrase; every backup was
        fully verified with its keys when written). Files of other names are never
        touched; a damaged file never stops the pruning. keep below 1 counts as 1."""
        files = fmt.backup_files(self.ident, folder)
        protected = set(files[: max(1, keep)])
        for path in files:
            try:
                fmt.check_structure(path, BACKUP_FORMAT_VERSION)
            except Exception:  # check_structure only raises BackupError; belt and braces
                log.warning("backup failed its check: %s", path.name)
                continue
            protected.add(path)
            break
        deleted: list[Path] = []
        for path in files:
            if path not in protected:
                path.unlink(missing_ok=True)
                deleted.append(path)
        if deleted:
            log.info("pruned %d old backup(s)", len(deleted))
        return deleted


def _open_member(path: Path, key: bytes, *, writable: bool = False) -> Any:
    try:
        return cipher.open_encrypted(path, key, read_only=not writable)
    except cipher.WrongKeyError:
        raise WrongPassphrase("the passphrase does not open this backup") from None


_OPTIONAL_META: Final = frozenset({CLIENT_ID_META})


def _open_tokens(
    path: Path, key: bytes, manifest: Manifest
) -> tuple[dict[str, str], dict[str, str]]:
    """Tokens and meta from tokens.db; meta must repeat the manifest exactly (plus
    known optional fields)."""
    conn = _open_member(path, key)
    try:
        meta = {str(k): str(v) for k, v in conn.execute("SELECT name, value FROM meta")}
        expected = manifest.authenticated_fields()
        if {k: v for k, v in meta.items() if k not in _OPTIONAL_META} != expected:
            raise BackupCorrupt("the backup manifest does not match its encrypted copy")
        tokens = {
            str(k): str(v) for k, v in conn.execute("SELECT item_id, access_token FROM tokens")
        }
    except cipher.DatabaseError:
        raise BackupCorrupt("the backup's token store is unreadable") from None
    finally:
        conn.close()
    for token in tokens.values():
        secret_keys.note_typed_secret(token)
    if len(tokens) != manifest.item_count:
        raise BackupCorrupt("the backup's connection count does not match")
    return tokens, meta
