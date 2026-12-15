# SPDX-License-Identifier: Apache-2.0
"""M0 spike: SQLCipher through sqlcipher3-wheels on Windows.

Proves the storage choices in the plan's Implementation notes: raw-key open as
the first statement, WAL, 5 s busy timeout, STRICT tables, wrong key rejected,
file unreadable as plain SQLite, PRAGMA rekey, and a passphrase-protected copy
through ATTACH ... KEY plus sqlcipher_export(). Uses a throwaway random key in a
temporary folder; nothing is kept. Prints the cipher version and provider.

Run directly, or packed by PyInstaller (see spikes/build_spikes.ps1); the packed
build prints its own start-up time when given --startup-probe.
"""

from __future__ import annotations

import os
import secrets
import sys
import tempfile
import time
from pathlib import Path

T0 = time.perf_counter()

import sqlcipher3  # noqa: E402


def open_db(path: Path, key_hex: str) -> sqlcipher3.Connection:
    conn = sqlcipher3.connect(str(path), timeout=5.0)
    conn.execute(f"PRAGMA key = \"x'{key_hex}'\"")  # must be the first statement
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def main() -> int:
    if "--startup-probe" in sys.argv:
        # Imports the worker will need, to measure a one-file start-up honestly.
        import httpx  # noqa: F401
        import plaid  # noqa: F401
        import win32cred  # noqa: F401

        print(f"startup_to_imports_ms={(time.perf_counter() - T0) * 1000:.0f}")

    results: dict[str, object] = {}
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "spike.sqlcipher"
        key = secrets.token_hex(32)

        conn = open_db(db, key)
        results["cipher_version"] = conn.execute("PRAGMA cipher_version").fetchone()[0]
        results["cipher_provider"] = conn.execute("PRAGMA cipher_provider").fetchone()[0]
        results["cipher_provider_version"] = conn.execute(
            "PRAGMA cipher_provider_version"
        ).fetchone()[0]
        results["sqlite_version"] = conn.execute("select sqlite_version()").fetchone()[0]
        results["journal_mode"] = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        conn.execute(
            "create table t (id integer primary key, amount_minor integer not null,"
            " body text not null) strict"
        )
        conn.execute("insert into t (amount_minor, body) values (?, ?)", (1234, '{"a":1}'))
        conn.commit()
        results["json_extract"] = conn.execute(
            "select json_extract(body, '$.a') from t"
        ).fetchone()[0]
        try:
            conn.execute("insert into t (amount_minor, body) values ('x', 'y')")
            results["strict_enforced"] = False
        except sqlcipher3.DatabaseError:
            results["strict_enforced"] = True
        conn.rollback()
        conn.close()

        header = db.read_bytes()[:16]
        results["plain_header_hidden"] = header != b"SQLite format 3\x00"

        bad = open_db(db, secrets.token_hex(32))
        try:
            bad.execute("select count(*) from t").fetchone()
            results["wrong_key_rejected"] = False
        except sqlcipher3.DatabaseError:
            results["wrong_key_rejected"] = True
        bad.close()

        conn = open_db(db, key)
        new_key = secrets.token_hex(32)
        conn.execute(f"PRAGMA rekey = \"x'{new_key}'\"")
        conn.close()
        conn = open_db(db, new_key)
        results["rekey_ok"] = conn.execute("select amount_minor from t").fetchone()[0] == 1234

        backup = Path(tmp) / "backup.sqlcipher"
        passphrase = secrets.token_urlsafe(16).replace("'", "")
        conn.execute(f"ATTACH DATABASE ? AS bk KEY '{passphrase}'", (str(backup),))
        conn.execute("SELECT sqlcipher_export('bk')")
        conn.execute("DETACH DATABASE bk")
        conn.close()
        b = sqlcipher3.connect(str(backup))
        b.execute(f"PRAGMA key = '{passphrase}'")
        results["backup_export_ok"] = b.execute("select count(*) from t").fetchone()[0] == 1
        b.close()

    for k, v in results.items():
        print(f"{k}={v}")
    ok = all(v for k, v in results.items() if isinstance(v, bool))
    print("RESULT=" + ("PASS" if ok else "FAIL"))
    if os.environ.get("SPIKE_TOTAL_TIME"):
        print(f"total_ms={(time.perf_counter() - T0) * 1000:.0f}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
