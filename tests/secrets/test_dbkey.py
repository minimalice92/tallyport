# SPDX-License-Identifier: Apache-2.0
"""Database key creation, opening and rotation, on temporary encrypted databases and
an in-memory secret store (never the real Credential Manager)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import Identity
from tallyport.contracts.platform import SecretUnavailable
from tallyport.secrets import dbkey
from tallyport.secrets.dbkey import (
    DatabaseInUse,
    DatabaseKeyExists,
    DatabaseKeyMissing,
    RotationFailed,
    StoredKey,
)
from tallyport.storage.cipher import KEY_BYTES, WrongKeyError, open_encrypted, rekey
from tallyport.testing import fixture_db
from tallyport.testing.fakes import MemorySecretStore

IDENT = Identity(app_id="keytest", display_name="Key Test")
TARGET = IDENT.cred_db_key


@pytest.fixture
def store() -> MemorySecretStore:
    return MemorySecretStore()


@pytest.fixture
def db(tmp_path: Path, store: MemorySecretStore) -> Path:
    path = tmp_path / "data.sqlcipher"
    conn = dbkey.open_database(path, store, IDENT, create=True)
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(500)])
    conn.close()
    return path


def _rows(path: Path, store: MemorySecretStore) -> int:
    conn = dbkey.open_database(path, store, IDENT, read_only=True)
    try:
        return int(conn.execute("SELECT count(*) FROM t").fetchone()[0])
    finally:
        conn.close()


def _current(store: MemorySecretStore) -> StoredKey:
    stored = dbkey.read_key(store, IDENT)
    assert stored is not None
    return stored


# --- format ---------------------------------------------------------------------------


def test_generated_keys_are_32_random_bytes() -> None:
    keys = {dbkey.generate_key() for _ in range(50)}
    assert len(keys) == 50 and all(len(k) == KEY_BYTES for k in keys)


def test_formats_round_trip() -> None:
    a, b = b"\x01" * 32, b"\x02" * 32
    assert dbkey.decode_stored(dbkey.encode_key(a)) == StoredKey(a)
    rotating = dbkey.decode_stored(dbkey.encode_rotating(a, b))
    assert rotating.rotating and rotating.candidates() == [a, b]
    assert dbkey.decode_stored(dbkey.encode_key(a).upper() + "\n") == StoredKey(a)


@pytest.mark.parametrize(
    "value",
    ["", "zz" * 32, "ab" * 31, "rotating:" + "ab" * 32, "rotating:" + "ab" * 32 + ":xyz", "x"],
)
def test_malformed_values_are_unavailable_without_showing_them(value: str) -> None:
    with pytest.raises(SecretUnavailable) as info:
        dbkey.decode_stored(value)
    assert value not in str(info.value) or value == ""


def test_encode_rejects_wrong_length() -> None:
    with pytest.raises(ValueError):
        dbkey.encode_key(b"short")


def test_repr_hides_the_key() -> None:
    assert "01" not in repr(StoredKey(b"\x01" * 32, b"\x01" * 32))


# --- create and open --------------------------------------------------------------------


def test_create_stores_hex_and_refuses_to_overwrite(store: MemorySecretStore) -> None:
    key = dbkey.create_key(store, IDENT)
    assert store.values[TARGET] == key.hex()
    with pytest.raises(DatabaseKeyExists):
        dbkey.create_key(store, IDENT)
    assert store.values[TARGET] == key.hex()


def test_open_creates_a_new_database_and_reopens_it(db: Path, store: MemorySecretStore) -> None:
    assert _rows(db, store) == 500
    conn = dbkey.open_database(db, store, IDENT)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()


def test_new_database_reuses_a_stored_key(tmp_path: Path, store: MemorySecretStore) -> None:
    key = dbkey.create_key(store, IDENT)
    dbkey.open_database(tmp_path / "n.sqlcipher", store, IDENT, create=True).close()
    open_encrypted(tmp_path / "n.sqlcipher", key).close()


def test_missing_key_for_an_existing_database(db: Path) -> None:
    with pytest.raises(DatabaseKeyMissing):
        dbkey.open_database(db, MemorySecretStore(), IDENT)
    with pytest.raises(DatabaseKeyMissing):  # create never replaces a lost key
        dbkey.open_database(db, MemorySecretStore(), IDENT, create=True)
    assert issubclass(DatabaseKeyMissing, SecretUnavailable)


def test_missing_database_without_create(tmp_path: Path, store: MemorySecretStore) -> None:
    dbkey.create_key(store, IDENT)
    with pytest.raises(FileNotFoundError):
        dbkey.open_database(tmp_path / "absent.sqlcipher", store, IDENT)
    with pytest.raises(DatabaseKeyMissing):
        dbkey.open_database(tmp_path / "absent.sqlcipher", MemorySecretStore(), IDENT)


def test_wrong_stored_key(db: Path) -> None:
    other = MemorySecretStore({TARGET: "ab" * 32})
    with pytest.raises(WrongKeyError):
        dbkey.open_database(db, other, IDENT)


def test_unreadable_store(db: Path) -> None:
    with pytest.raises(SecretUnavailable):
        dbkey.open_database(db, MemorySecretStore(unavailable=True), IDENT)


def test_default_identity_uses_the_real_target(tmp_path: Path) -> None:
    from tallyport.branding import identity

    store = MemorySecretStore()
    dbkey.open_database(tmp_path / "d.sqlcipher", store, create=True).close()
    assert list(store.values) == [identity().cred_db_key]


# --- rotation ---------------------------------------------------------------------------


def test_rotation_reencrypts_and_keeps_the_data(db: Path, store: MemorySecretStore) -> None:
    old = _current(store).current
    dbkey.rotate_database_key(db, store, IDENT)
    stored = _current(store)
    assert not stored.rotating and stored.current != old
    assert _rows(db, store) == 500
    with pytest.raises(WrongKeyError):
        open_encrypted(db, old)
    conn = open_encrypted(db, stored.current)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()


def test_rotation_twice(db: Path, store: MemorySecretStore) -> None:
    dbkey.rotate_database_key(db, store, IDENT)
    dbkey.rotate_database_key(db, store, IDENT)
    assert _rows(db, store) == 500


def test_rotation_of_the_fixture_database(tmp_path: Path) -> None:
    path = tmp_path / "fixture.sqlcipher"
    fixture_db.build(path, transactions=200).close()
    store = MemorySecretStore({TARGET: fixture_db.FIXTURE_KEY.hex()})
    dbkey.rotate_database_key(path, store, IDENT)
    conn = dbkey.open_database(path, store, IDENT, read_only=True)
    assert conn.execute("SELECT count(*) FROM transactions").fetchone()[0] > 0
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()


def test_rotation_refuses_while_another_connection_is_open(
    db: Path, store: MemorySecretStore
) -> None:
    before = dict(store.values)
    other = dbkey.open_database(db, store, IDENT, read_only=True)
    other.execute("SELECT count(*) FROM t").fetchone()
    try:
        with pytest.raises(DatabaseInUse):
            dbkey.rotate_database_key(db, store, IDENT)
    finally:
        other.close()
    assert store.values == before
    assert _rows(db, store) == 500


def test_rotation_needs_a_stored_key(db: Path) -> None:
    with pytest.raises(DatabaseKeyMissing):
        dbkey.rotate_database_key(db, MemorySecretStore(), IDENT)


def test_crash_after_storing_both_keys(db: Path, store: MemorySecretStore) -> None:
    """Step 1 done, file unchanged: readers open with the old key; finish settles."""
    old = _current(store).current
    store.values[TARGET] = dbkey.encode_rotating(dbkey.generate_key(), old)
    assert _rows(db, store) == 500
    assert dbkey.finish_interrupted_rotation(db, store, IDENT) is True
    assert store.values[TARGET] == old.hex()
    assert dbkey.finish_interrupted_rotation(db, store, IDENT) is False


def test_crash_after_reencrypting(db: Path, store: MemorySecretStore) -> None:
    """Steps 1 and 2 done, step 4 not: readers open with the new key; finish settles."""
    old = _current(store).current
    new = dbkey.generate_key()
    store.values[TARGET] = dbkey.encode_rotating(new, old)
    conn = open_encrypted(db, old)
    conn.execute("PRAGMA journal_mode = DELETE")
    rekey(conn, new)
    conn.close()
    assert _rows(db, store) == 500
    assert dbkey.finish_interrupted_rotation(db, store, IDENT) is True
    assert store.values[TARGET] == new.hex()


def test_next_rotation_finishes_an_interrupted_one(db: Path, store: MemorySecretStore) -> None:
    old = _current(store).current
    store.values[TARGET] = dbkey.encode_rotating(dbkey.generate_key(), old)
    dbkey.rotate_database_key(db, store, IDENT)
    assert not _current(store).rotating
    assert _rows(db, store) == 500


def test_finish_without_a_key_does_nothing(db: Path) -> None:
    assert dbkey.finish_interrupted_rotation(db, MemorySecretStore(), IDENT) is False


def test_rekey_error_puts_the_store_back(
    db: Path, store: MemorySecretStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = dict(store.values)

    def failing(conn: Any, key: bytes) -> None:
        raise dbkey.DatabaseError("disk I/O error")

    monkeypatch.setattr(dbkey, "rekey", failing)
    with pytest.raises(RotationFailed):
        dbkey.rotate_database_key(db, store, IDENT)
    assert store.values == before
    assert _rows(db, store) == 500


def test_rekey_that_silently_does_nothing_is_caught(
    db: Path, store: MemorySecretStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = dict(store.values)
    monkeypatch.setattr(dbkey, "rekey", lambda conn, key: None)
    with pytest.raises(RotationFailed):
        dbkey.rotate_database_key(db, store, IDENT)
    assert store.values == before
    assert _rows(db, store) == 500


class FailingSecondWrite(MemorySecretStore):
    """Accepts the first write (both keys) and fails the final one."""

    def __init__(self, values: dict[str, str]) -> None:
        super().__init__(values)
        self.writes = 0

    def set(self, target: str, value: str) -> None:
        self.writes += 1
        if self.writes == 2:
            raise OSError("Credential Manager could not store the key")
        super().set(target, value)


def test_failed_final_write_leaves_both_keys_and_a_readable_database(
    db: Path, store: MemorySecretStore
) -> None:
    flaky = FailingSecondWrite(dict(store.values))
    with pytest.raises(OSError):
        dbkey.rotate_database_key(db, flaky, IDENT)
    assert _current(flaky).rotating
    conn = dbkey.open_database(db, flaky, IDENT, read_only=True)
    assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == 500
    conn.close()
    assert dbkey.finish_interrupted_rotation(db, flaky, IDENT) is True
    assert not _current(flaky).rotating


def test_no_key_material_in_logs(
    db: Path, store: MemorySecretStore, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("DEBUG"):
        dbkey.rotate_database_key(db, store, IDENT)
        dbkey.create_key(MemorySecretStore(), IDENT)
    text = caplog.text
    assert "rotated the database key" in text
    assert _current(store).current.hex() not in text


# --- R2: a failed or interrupted rekey ------------------------------------------------


def test_rekey_that_rewrites_pages_then_errors_keeps_the_new_key(
    db: Path, store: MemorySecretStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _current(store).current

    def rewrites_then_fails(conn: Any, key: bytes) -> None:
        rekey(conn, key)
        raise dbkey.DatabaseError("disk I/O error after the pages changed")

    monkeypatch.setattr(dbkey, "rekey", rewrites_then_fails)
    with pytest.raises(RotationFailed):
        dbkey.rotate_database_key(db, store, IDENT)
    stored = _current(store)
    assert not stored.rotating and stored.current != old  # the key that opens the file
    assert _rows(db, store) == 500


def test_rekey_failure_where_neither_key_opens_keeps_both(
    db: Path, store: MemorySecretStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def scrambles(conn: Any, key: bytes) -> None:
        rekey(conn, dbkey.generate_key())  # a third key nobody stored
        raise dbkey.DatabaseError("simulated corruption")

    monkeypatch.setattr(dbkey, "rekey", scrambles)
    with pytest.raises(RotationFailed, match="neither"):
        dbkey.rotate_database_key(db, store, IDENT)
    assert _current(store).rotating  # both keys kept for the recovery screen


_KILL_SCRIPT = """
import json, os, sys
from pathlib import Path
from tallyport.branding import Identity
from tallyport.secrets import dbkey
from tallyport.storage import cipher

class FileStore:
    def __init__(self, path): self.path = Path(path)
    def _load(self): return json.loads(self.path.read_text())
    def get(self, t): return self._load().get(t)
    def set(self, t, v):
        d = self._load(); d[t] = v; self.path.write_text(json.dumps(d))
    def delete(self, t): raise AssertionError

def killing_rekey(conn, key):
    def handler():
        os._exit(9)  # the process dies inside PRAGMA rekey
    conn.set_progress_handler(handler, 1)
    cipher.rekey(conn, key)
    os._exit(8)  # rekey ran no VM steps: die right after it instead

dbkey.rekey = killing_rekey
ident = Identity(app_id="keytest", display_name="Key Test")
dbkey.rotate_database_key(sys.argv[1], FileStore(sys.argv[2]), ident)
"""


def test_process_killed_during_rekey_recovers(tmp_path: Path) -> None:
    path = tmp_path / "fixture.sqlcipher"
    fixture_db.build(path, transactions=1500).close()
    store_file = tmp_path / "store.json"
    store_file.write_text(json.dumps({TARGET: fixture_db.FIXTURE_KEY.hex()}))
    src = Path(__file__).resolve().parents[2] / "src"
    r = subprocess.run(
        [sys.executable, "-c", _KILL_SCRIPT, str(path), str(store_file)],
        env={**os.environ, "PYTHONPATH": str(src)},
        capture_output=True,
        timeout=120,
    )
    assert r.returncode in (8, 9), r.stderr.decode(errors="replace")
    store = MemorySecretStore(json.loads(store_file.read_text()))
    assert _current(store).rotating  # died between steps 1 and 4
    conn = dbkey.open_database(path, store, IDENT, read_only=True)
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("SELECT count(*) FROM transactions").fetchone()[0] > 0
    conn.close()
    assert dbkey.finish_interrupted_rotation(path, store, IDENT) is True
    dbkey.open_database(path, store, IDENT).close()
    dbkey.rotate_database_key(path, store, IDENT)  # and the next rotation works
