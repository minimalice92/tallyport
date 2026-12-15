# SPDX-License-Identifier: Apache-2.0
"""Encrypted backups that carry the bank connections (rules 10 and 16, F11, F31).

`SqlBackupService` implements contracts.services.BackupService. The file format is
in `backup.format`. Plain text of the database or a token never touches the disk:
the database is exported straight into an encrypted copy, and the tokens are written
into a second encrypted database.

Restore must run while no other process holds the database open (the tray asks the
worker to stop and closes its own connections first). It keeps the database it
replaces next to it as ``<name>.before-restore-<time>``, encrypted with the key it
already had.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import secrets
import shutil
import tempfile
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
_SIDE_FILES: Final = ("", "-wal", "-shm")


class RestoreBusy(BackupError):
    """The live database is open in another process; close it and try again."""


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

    def back_up(self, folder: Path) -> BackupInfo:
        """Write, then verify, a new backup in `folder`. A backup that fails to verify
        is deleted and BackupError raised, so a backup file on disk always verified
        when it was written."""
        passphrase = self._passphrase()
        params = KdfParams(
            log2_n=self.kdf.log2_n, r=self.kdf.r, p=self.kdf.p, salt=secrets.token_bytes(16)
        )
        derived = fmt.derive_keys(passphrase, params)
        created = self.clock()
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="bk-", dir=folder) as tmp:
            stage = Path(tmp)
            schema_version, item_ids = self._export_database(stage / fmt.DATABASE, derived)
            tokens = self._read_tokens(item_ids)
            manifest = Manifest(
                format_version=BACKUP_FORMAT_VERSION,
                schema_version=schema_version,
                app_version=self.app_version,
                created_at=created,
                item_count=len(tokens),
                kdf=params,
                sha256={fmt.DATABASE: fmt.sha256_file(stage / fmt.DATABASE), fmt.TOKENS: ""},
            )
            self._write_tokens(stage / fmt.TOKENS, derived.tokens, tokens, manifest)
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

    def _export_database(self, dest: Path, derived: DerivedKeys) -> tuple[int, list[str]]:
        conn = dbkey.open_database(self.db_path, self.store, self.ident)
        seen: dict[str, Any] = {}

        def read_ids() -> None:
            seen["schema"] = migrations.current_version(conn)
            seen["items"] = [r[0] for r in conn.execute("SELECT item_id FROM items ORDER BY 1")]

        try:
            _export(conn, dest, derived.database, read_ids)
        finally:
            conn.close()
        return int(seen["schema"]), list(seen["items"])

    def _read_tokens(self, item_ids: list[str]) -> dict[str, str]:
        """Every stored token for an item in the database. A removed or archived
        connection has none, which is expected. SecretUnavailable propagates: a
        backup without the connections would break rule 10."""
        tokens: dict[str, str] = {}
        for item_id in item_ids:
            token = secret_keys.load_access_token(self.store, item_id, self.ident)
            if token:
                tokens[item_id] = token
        return tokens

    @staticmethod
    def _write_tokens(path: Path, key: bytes, tokens: dict[str, str], manifest: Manifest) -> None:
        conn = cipher.open_encrypted(path, key)
        try:
            conn.execute("PRAGMA journal_mode = DELETE")  # one self-contained file
            conn.execute("BEGIN")
            for statement in fmt.TOKEN_STORE_SCHEMA:
                conn.execute(statement)
            conn.executemany("INSERT INTO tokens VALUES (?, ?)", sorted(tokens.items()))
            conn.executemany(
                "INSERT INTO meta VALUES (?, ?)", sorted(manifest.authenticated_fields().items())
            )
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
            with zipfile.ZipFile(path) as z:
                z.extractall(stage, members=list(fmt.MEMBERS))
            tokens = _open_tokens(stage / fmt.TOKENS, derived.tokens, manifest)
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
        """Readable backups in `folder`, newest first. Unreadable files are skipped
        (and logged by name only)."""
        found: list[BackupInfo] = []
        for path in fmt.backup_files(self.ident, folder):
            try:
                found.append(self._info(path, fmt.read_manifest(path)))
            except BackupError:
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

    def restore(self, path: Path, passphrase: str) -> BackupInfo:
        """Put the backup's database in place and every token back in the store.

        Works on a new PC and from the recovery screen (F31): a missing or
        unreadable database key is replaced by a new one, and the restored database
        is encrypted with it. The current database, if any, is kept beside it. A
        backup from an older schema is restored as is; the normal start-up migration
        then brings it forward (with its own backup first, rule 9)."""
        secret_keys.note_typed_secret(passphrase)
        manifest = fmt.check_structure(path, BACKUP_FORMAT_VERSION)
        if manifest.schema_version > int(migrations.LATEST):
            raise BackupTooNew("this backup comes from a newer version of the app")
        derived = fmt.derive_keys(passphrase, manifest.kdf)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="rs-", dir=self.db_path.parent) as tmp:
            stage = Path(tmp)
            with zipfile.ZipFile(path) as z:
                z.extractall(stage, members=list(fmt.MEMBERS))
            tokens = _open_tokens(stage / fmt.TOKENS, derived.tokens, manifest)
            live_key = self._live_key()
            fresh = stage / "restored.db"
            src = _open_member(stage / fmt.DATABASE, derived.database, writable=True)
            try:
                _quick_check(src)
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
        log.info(
            "backup restored: format %d, schema %d, %d connection(s)",
            manifest.format_version,
            manifest.schema_version,
            len(tokens),
        )
        return self._info(path, manifest)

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

    def _swap_in(self, fresh: Path) -> None:
        """Move the current database (with its WAL files) aside, then the new one in."""
        stamp = self.clock().strftime("%Y%m%dT%H%M%SZ")
        moved: list[tuple[Path, Path]] = []
        try:
            for side in _SIDE_FILES:
                live = Path(str(self.db_path) + side)
                if live.exists():
                    aside = Path(f"{self.db_path}{BEFORE_RESTORE}{stamp}{side}")
                    live.replace(aside)
                    moved.append((aside, live))
        except PermissionError:
            for aside, live in reversed(moved):
                aside.replace(live)
            raise RestoreBusy("the database is in use; close the app and try again") from None
        shutil.move(str(fresh), str(self.db_path))

    def _keep_passphrase(self, passphrase: str) -> None:
        """On a new PC the passphrase isn't stored yet; store it so scheduled backups
        run unattended. An existing one is never overwritten."""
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
        touched. keep below 1 counts as 1."""
        files = fmt.backup_files(self.ident, folder)
        protected = set(files[: max(1, keep)])
        for path in files:
            try:
                fmt.check_structure(path, BACKUP_FORMAT_VERSION)
            except BackupError:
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


def _open_tokens(path: Path, key: bytes, manifest: Manifest) -> dict[str, str]:
    conn = _open_member(path, key)
    try:
        meta = dict(conn.execute("SELECT name, value FROM meta").fetchall())
        if meta != manifest.authenticated_fields():
            raise BackupCorrupt("the backup manifest does not match its encrypted copy")
        tokens = dict(conn.execute("SELECT item_id, access_token FROM tokens").fetchall())
    except cipher.DatabaseError:
        raise BackupCorrupt("the backup's token store is unreadable") from None
    finally:
        conn.close()
    for token in tokens.values():
        secret_keys.note_typed_secret(token)
    if len(tokens) != manifest.item_count:
        raise BackupCorrupt("the backup's connection count does not match")
    return tokens
