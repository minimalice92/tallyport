# SPDX-License-Identifier: Apache-2.0
"""The only module that imports the SQLCipher library (rule 14). CONTRACT: frozen.

Opens the database with a raw 256-bit key as the first statement (no passphrase
derivation), silences SQLCipher's own stderr log, and sets WAL, a 5 s busy
timeout and foreign keys (plan: Storage and secrets). Lane A builds the
connection layer, key loading, rotation and backups on top of this.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Final

import sqlcipher3

KEY_BYTES: Final = 32
BUSY_TIMEOUT_MS: Final = 5000
_HEX = re.compile(r"[0-9a-f]{64}")

DatabaseError = sqlcipher3.DatabaseError
Connection = sqlcipher3.Connection


class WrongKeyError(Exception):
    """The key does not open this database (or the file is not a database)."""


class DatabaseBusy(Exception):
    """Another connection held a lock past the busy timeout: retry later. Never a
    reason to open the recovery screen (R2)."""


_BUSY = re.compile(r"\b(locked|busy)\b", re.I)


def _key_sql(key: bytes) -> str:
    if len(key) != KEY_BYTES:
        raise ValueError("database key must be 32 bytes")
    hexkey = key.hex()
    assert _HEX.fullmatch(hexkey)
    return f"PRAGMA key = \"x'{hexkey}'\""  # hex only, so no quoting issue


def open_encrypted(path: Path | str, key: bytes, *, read_only: bool = False) -> Connection:
    """Open (or create) an encrypted database. read_only opens with mode=ro."""
    target = f"file:{Path(path).as_posix()}?mode=ro" if read_only else str(path)
    conn = sqlcipher3.connect(
        target,
        uri=read_only,
        timeout=BUSY_TIMEOUT_MS / 1000,
        isolation_level=None,
        check_same_thread=False,
    )
    try:
        conn.execute("PRAGMA cipher_log_level = NONE")
        conn.execute(_key_sql(key))
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()  # verifies the key
        if not read_only:
            conn.execute("PRAGMA journal_mode = WAL")
    except sqlcipher3.DatabaseError as ex:
        conn.close()
        text = str(ex)
        if _BUSY.search(text):
            raise DatabaseBusy(text) from None
        raise WrongKeyError(text) from None
    return conn


def rekey(conn: Connection, new_key: bytes) -> None:
    conn.execute(_key_sql(new_key).replace("PRAGMA key", "PRAGMA rekey", 1))


def cipher_version(conn: Connection) -> str:
    return str(conn.execute("PRAGMA cipher_version").fetchone()[0])


def open_plain_for_tests(path: Path | str = ":memory:") -> sqlite3.Connection:
    """Unencrypted SQLite with the same settings, for schema tests only."""
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn
