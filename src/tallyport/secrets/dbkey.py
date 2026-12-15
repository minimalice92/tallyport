# SPDX-License-Identifier: Apache-2.0
"""The database key: generation, loading, opening and rotation (plan: Key handling).

The key is 32 random bytes, kept only in the secret store at Identity.cred_db_key
(D7: no passphrase mode). The credential holds it as 64 lowercase hex digits.

Rotation (Options -> Advanced -> Rotate database key) re-encrypts the file with a
new key through SQLCipher's `PRAGMA rekey`, in an order that loses nothing if the
process dies at any point:

1. The store gets `rotating:<new hex>:<old hex>`: both keys, before the file changes.
2. The file is re-encrypted with the new key.
3. A fresh connection proves the new key opens it.
4. The store gets `<new hex>` alone.

While a rotation is unfinished, `open_database` tries the new key and then the old
one, so every reader keeps working; `finish_interrupted_rotation` (or the next
rotation) settles the stored value on whichever key opens the file. A failed rekey
is settled the same way, by trying the keys, because SQLCipher may have rewritten
pages before it failed.

Rotation needs the database to itself: the caller holds the sync mutex and has closed
its own connections. Switching out of WAL fails while any other connection is open,
which is the check (`DatabaseInUse`).
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from tallyport import branding
from tallyport.contracts.platform import SecretStore, SecretUnavailable
from tallyport.storage.cipher import (
    KEY_BYTES,
    Connection,
    DatabaseError,
    WrongKeyError,
    open_encrypted,
    rekey,
)

ROTATING_PREFIX: Final = "rotating:"
_HEX64: Final = re.compile(r"[0-9a-f]{64}")

log = logging.getLogger(__name__)


class DatabaseKeyMissing(SecretUnavailable):
    """The database exists but the store holds no key for it: recovery screen (F31)."""


class DatabaseKeyExists(Exception):
    """create_key would overwrite a stored key, which would lose the database."""


class DatabaseInUse(Exception):
    """Another connection has the database open; rotation needs it to itself."""


class RotationFailed(Exception):
    """The rotation did not complete. The store holds the key that opens the file
    (old or new, whichever does), or both keys if neither does (recovery screen)."""


@dataclass(frozen=True)
class StoredKey:
    """What the store holds. `previous` is set only while a rotation is unfinished."""

    current: bytes = field(repr=False)
    previous: bytes | None = field(default=None, repr=False)

    @property
    def rotating(self) -> bool:
        return self.previous is not None

    def candidates(self) -> list[bytes]:
        return [self.current] if self.previous is None else [self.current, self.previous]


def generate_key() -> bytes:
    return os.urandom(KEY_BYTES)


def encode_key(key: bytes) -> str:
    if len(key) != KEY_BYTES:
        raise ValueError("database key must be 32 bytes")
    return key.hex()


def encode_rotating(new: bytes, old: bytes) -> str:
    return f"{ROTATING_PREFIX}{encode_key(new)}:{encode_key(old)}"


def decode_stored(value: str) -> StoredKey:
    """Parse the stored value. SecretUnavailable (never showing the value) if it isn't
    one of the two formats above."""
    text = value.strip().lower()
    if text.startswith(ROTATING_PREFIX):
        parts = text[len(ROTATING_PREFIX) :].split(":")
        if len(parts) == 2 and all(_HEX64.fullmatch(p) for p in parts):
            return StoredKey(bytes.fromhex(parts[0]), bytes.fromhex(parts[1]))
    elif _HEX64.fullmatch(text):
        return StoredKey(bytes.fromhex(text))
    raise SecretUnavailable("the stored database key is not in a known format")


def _ident(identity: branding.Identity | None) -> branding.Identity:
    return identity or branding.identity()


def read_key(store: SecretStore, identity: branding.Identity | None = None) -> StoredKey | None:
    """The stored key, or None if there is none. SecretUnavailable if unreadable."""
    value = store.get(_ident(identity).cred_db_key)
    return None if value is None else decode_stored(value)


def create_key(store: SecretStore, identity: branding.Identity | None = None) -> bytes:
    """Generate and store a new key for a new database. Never replaces a stored key."""
    ident = _ident(identity)
    if store.get(ident.cred_db_key) is not None:
        raise DatabaseKeyExists("a database key is already stored")
    key = generate_key()
    store.set(ident.cred_db_key, encode_key(key))
    log.info("created a new database key")
    return key


def _open_with(path: Path, stored: StoredKey, *, read_only: bool) -> tuple[Connection, bytes]:
    for key in stored.candidates():
        try:
            return open_encrypted(path, key, read_only=read_only), key
        except WrongKeyError:
            continue
    raise WrongKeyError("the stored database key does not open the database")


def open_database(
    path: Path | str,
    store: SecretStore,
    identity: branding.Identity | None = None,
    *,
    read_only: bool = False,
    create: bool = False,
) -> Connection:
    """Open the database with the stored key.

    - No database file and `create=True`: a key is created if none is stored, and a
      new database is opened with it.
    - Database present but no key stored: DatabaseKeyMissing (recovery screen).
    - Key stored but it doesn't open the file: WrongKeyError (recovery screen).
    - Store unreadable: SecretUnavailable (recovery screen).
    """
    db = Path(path)
    stored = read_key(store, identity)
    if stored is None:
        if create and not db.exists():
            return open_encrypted(db, create_key(store, identity))
        raise DatabaseKeyMissing("no database key is stored for this database")
    if not db.exists() and not create:
        raise FileNotFoundError(f"no database at {db}")
    conn, _ = _open_with(db, stored, read_only=read_only)
    return conn


def finish_interrupted_rotation(
    path: Path | str, store: SecretStore, identity: branding.Identity | None = None
) -> bool:
    """If a rotation was interrupted, store only the key that opens the file. Call it
    with the sync mutex held (the worker does, at start). Returns True if it changed
    the stored value."""
    ident = _ident(identity)
    stored = read_key(store, ident)
    if stored is None or not stored.rotating:
        return False
    conn, key = _open_with(Path(path), stored, read_only=True)
    conn.close()
    store.set(ident.cred_db_key, encode_key(key))
    log.warning("finished an interrupted database key rotation")
    return True


def _leave_wal(conn: Connection) -> None:
    conn.execute("PRAGMA busy_timeout = 0")
    try:
        mode = conn.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
    except DatabaseError:
        mode = "wal"
    if str(mode).lower() != "delete":
        raise DatabaseInUse("another program has the database open")


def rotate_database_key(
    path: Path | str, store: SecretStore, identity: branding.Identity | None = None
) -> None:
    """Re-encrypt the database with a new random key (see the module docstring for
    the order of steps). Hold the sync mutex and close every other connection first."""
    ident = _ident(identity)
    db = Path(path)
    stored = read_key(store, ident)
    if stored is None:
        raise DatabaseKeyMissing("no database key is stored for this database")
    conn, old = _open_with(db, stored, read_only=False)
    new = generate_key()
    rekey_failed = False
    try:
        _leave_wal(conn)
        store.set(ident.cred_db_key, encode_rotating(new, old))  # 1. both keys stored
        try:
            rekey(conn, new)  # 2. the file changes
        except DatabaseError:
            # SQLCipher may already have rewritten pages: keep both keys stored and
            # let the file decide below, never assume the old key still opens it.
            rekey_failed = True
        else:
            conn.execute("PRAGMA journal_mode = WAL")
    finally:
        conn.close()
    if not rekey_failed:
        try:  # 3. prove the new key opens it
            open_encrypted(db, new).close()
        except WrongKeyError:
            rekey_failed = True
    if rekey_failed:
        # Store only the key that opens the file (old or new); if neither does, the
        # store keeps both and the recovery screen takes over.
        try:
            finish_interrupted_rotation(db, store, ident)
        except WrongKeyError:
            raise RotationFailed("neither database key opens the file") from None
        raise RotationFailed("the database key could not be rotated")
    store.set(ident.cred_db_key, encode_key(new))  # 4. only the new key
    log.info("rotated the database key")
