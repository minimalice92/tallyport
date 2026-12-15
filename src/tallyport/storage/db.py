# SPDX-License-Identifier: Apache-2.0
"""Connection layer: open the encrypted database with the key from the secret store.

Built on `storage.cipher` (the only module that imports SQLCipher, rule 14). The
first open on a new PC creates the key and the database; an existing database
whose key is gone raises KeyMissing so the app opens the recovery screen (F31)
instead of making a new key that could never read the old data.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

from tallyport.branding import Identity, identity
from tallyport.contracts.platform import SecretStore
from tallyport.storage import cipher
from tallyport.storage.keys import KeyMissing, create_key, load_key

# Plain sqlite3 connections are accepted wherever a SQLCipher one is, for tests.
Conn = Any

SNAPSHOT_SUFFIX: Final = ".sqlcipher"


def open_database(
    store: SecretStore,
    *,
    path: Path | None = None,
    ident: Identity | None = None,
    read_only: bool = False,
    create: bool = False,
) -> cipher.Connection:
    """Open the app's database.

    create=True (worker and tray start-up) makes the key and the file when neither
    exists. It never makes a key while a database file exists: that raises KeyMissing.
    Raises SecretUnavailable (vault unreadable), KeyMissing, KeyInvalid or
    cipher.WrongKeyError; none of them carries the key.
    """
    ident = ident or identity()
    db_path = path or ident.database_path()
    key = load_key(store, ident)
    if key is None:
        if db_path.exists() or not create or read_only:
            raise KeyMissing("no database key is stored")
        db_path.parent.mkdir(parents=True, exist_ok=True)
        key = create_key(store, ident)
    elif not db_path.exists() and (read_only or not create):
        raise FileNotFoundError(f"no database at {db_path}")
    return cipher.open_encrypted(db_path, key, read_only=read_only)


@contextmanager
def transaction(conn: Conn, *, immediate: bool = True) -> Iterator[Conn]:
    """One write transaction: COMMIT on success, ROLLBACK on any exception.

    The connection must be in autocommit mode (isolation_level=None), as
    cipher.open_encrypted and the fixture make it."""
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def utc_now() -> str:
    """UTC time in the format every table uses: 2026-12-01T06:00:00Z."""
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def is_plain(conn: Conn) -> bool:
    return isinstance(conn, sqlite3.Connection)


def snapshot(conn: Conn, dest: Path, key: bytes | None) -> Path:
    """Copy the whole database to `dest`, encrypted with the same key.

    SQLCipher: ATTACH ... KEY plus sqlcipher_export (plan: Storage and secrets).
    Plain SQLite (tests): the online backup API. The copy is written to a temp
    name and renamed, so a half-written file never looks like a snapshot."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    tmp.unlink(missing_ok=True)
    if is_plain(conn):
        target = sqlite3.connect(str(tmp))
        try:
            conn.backup(target)
        finally:
            target.close()
    else:
        if key is None:
            raise ValueError("an encrypted snapshot needs the database key")
        conn.execute("ATTACH DATABASE ? AS snapshot KEY ?", (str(tmp), f"x'{cipher_key_hex(key)}'"))
        try:
            conn.execute("SELECT sqlcipher_export('snapshot')")
        finally:
            conn.execute("DETACH DATABASE snapshot")
    tmp.replace(dest)
    return dest


def cipher_key_hex(key: bytes) -> str:
    if len(key) != cipher.KEY_BYTES:
        raise ValueError("database key must be 32 bytes")
    return key.hex()
