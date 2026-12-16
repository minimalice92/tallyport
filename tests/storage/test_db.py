# SPDX-License-Identifier: Apache-2.0
"""Connection layer, key loading and the migration runner with its backup."""

from __future__ import annotations

import types
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import Identity, identity
from tallyport.contracts.platform import SecretUnavailable
from tallyport.contracts.storage import Migrator
from tallyport.secrets.dbkey import DatabaseKeyMissing
from tallyport.storage import migrations
from tallyport.storage.cipher import WrongKeyError, open_encrypted, open_plain_for_tests
from tallyport.storage.db import open_database, snapshot, transaction
from tallyport.storage.keys import (
    KeyInvalid,
    KeyMissing,
    create_key,
    decode_key,
    encode_key,
    load_key,
    new_key,
)
from tallyport.storage.migrator import (
    BackupFailed,
    SchemaTooNew,
    SqlMigrator,
    pre_migration_backup,
)
from tallyport.testing.fakes import MemorySecretStore

IDENT = identity()


def test_key_round_trip_and_format() -> None:
    key = new_key()
    assert len(key) == 32
    text = encode_key(key)
    assert len(text) == 64 and text == text.lower()
    assert decode_key(text.upper()) == key
    with pytest.raises(KeyInvalid) as ex:
        decode_key("not-a-key-" + "0" * 54)
    assert "0000" not in str(ex.value)
    with pytest.raises(ValueError):
        encode_key(b"short")


def test_create_key_refuses_to_replace_a_stored_key() -> None:
    store = MemorySecretStore()
    assert load_key(store) is None
    key = create_key(store)
    assert load_key(store) == key
    assert store.values[IDENT.cred_db_key] == key.hex()
    with pytest.raises(FileExistsError):
        create_key(store)


def test_first_open_creates_key_and_database(tmp_path: Path) -> None:
    store = MemorySecretStore()
    path = tmp_path / "sub" / "db.sqlcipher"
    conn = open_database(store, path=path, create=True)
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.close()
    assert path.exists()
    again = open_database(store, path=path)
    assert again.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0
    again.close()
    ro = open_database(store, path=path, read_only=True)
    with pytest.raises(Exception, match="readonly"):
        ro.execute("CREATE TABLE u (x INTEGER)")
    ro.close()


def test_missing_key_with_existing_database_never_makes_a_new_key(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlcipher"
    open_encrypted(path, new_key()).close()
    store = MemorySecretStore()
    with pytest.raises(DatabaseKeyMissing):
        open_database(store, path=path, create=True)
    assert store.values == {}


def test_missing_database_without_create(tmp_path: Path) -> None:
    store = MemorySecretStore()
    with pytest.raises(DatabaseKeyMissing):
        open_database(store, path=tmp_path / "x.db")
    with pytest.raises(DatabaseKeyMissing):  # read-only never creates
        open_database(store, path=tmp_path / "x.db", read_only=True, create=True)
    assert store.values == {}
    create_key(store)
    with pytest.raises(FileNotFoundError):
        open_database(store, path=tmp_path / "x.db")
    with pytest.raises(FileNotFoundError):
        open_database(store, path=tmp_path / "x.db", read_only=True)


def test_wrong_key_and_unavailable_vault(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlcipher"
    open_encrypted(path, new_key()).close()
    store = MemorySecretStore({IDENT.cred_db_key: new_key().hex()})
    with pytest.raises(WrongKeyError):
        open_database(store, path=path)
    with pytest.raises(SecretUnavailable):
        open_database(MemorySecretStore(unavailable=True), path=path)


def test_default_path_comes_from_identity(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    store = MemorySecretStore()
    open_database(store, create=True).close()
    assert IDENT.database_path().exists()
    other = Identity(app_id="other-app", display_name="Other")
    with pytest.raises(DatabaseKeyMissing):
        open_database(store, ident=other)


def test_transaction_commits_and_rolls_back() -> None:
    conn = open_plain_for_tests()
    conn.execute("CREATE TABLE t (x INTEGER)")
    with transaction(conn):
        conn.execute("INSERT INTO t VALUES (1)")
    with pytest.raises(RuntimeError), transaction(conn, immediate=False):
        conn.execute("INSERT INTO t VALUES (2)")
        raise RuntimeError("boom")
    assert conn.execute("SELECT x FROM t").fetchall() == [(1,)]


def test_encrypted_snapshot_opens_with_the_same_key(tmp_path: Path) -> None:
    key = new_key()
    conn = open_encrypted(tmp_path / "a.db", key)
    migrations.apply_pending(conn, "test")
    dest = snapshot(conn, tmp_path / "snaps" / "s.sqlcipher", key)
    copy = open_encrypted(dest, key)
    assert migrations.current_version(copy) == migrations.LATEST
    copy.close()
    with pytest.raises(WrongKeyError):
        open_encrypted(dest, new_key())
    with pytest.raises(ValueError):
        snapshot(conn, tmp_path / "x.db", None)
    assert not list((tmp_path / "snaps").glob("*.part"))


def test_plain_snapshot(tmp_path: Path) -> None:
    conn = open_plain_for_tests()
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.execute("INSERT INTO t VALUES (5)")
    dest = snapshot(conn, tmp_path / "s.db", None)
    copy = open_plain_for_tests(dest)
    assert copy.execute("SELECT x FROM t").fetchall() == [(5,)]


# --- migrator ------------------------------------------------------------------------


def _fake_m2() -> types.ModuleType:
    m = types.ModuleType("m0002_test")
    m.VERSION = migrations.LATEST + 1  # type: ignore[attr-defined]
    m.DESCRIPTION = "test migration"  # type: ignore[attr-defined]
    m.statements = lambda: ["ALTER TABLE settings ADD COLUMN note TEXT"]  # type: ignore[attr-defined]
    m.CATALOG = []  # type: ignore[attr-defined]
    return m


def test_new_database_migrates_without_backup() -> None:
    conn = open_plain_for_tests()
    mig = SqlMigrator(conn, "1.0")
    assert isinstance(mig, Migrator)
    calls: list[int] = []

    def backup() -> Path:
        calls.append(1)
        raise AssertionError("nothing to back up")

    assert mig.migrate(backup) == [m.VERSION for m in migrations.MIGRATIONS]
    assert calls == []
    assert mig.current_version() == mig.latest_version()
    assert not mig.pending()
    assert mig.migrate(backup) == []


def test_pending_migration_backs_up_first(tmp_path: Path, monkeypatch: Any) -> None:
    key = new_key()
    conn = open_encrypted(tmp_path / "db.sqlcipher", key)
    mig = SqlMigrator(conn, "1.0")
    mig.migrate(lambda: Path("unused"))
    conn.execute("INSERT INTO settings (key, value_json, updated_at) VALUES ('a', '1', 'now')")
    m2 = _fake_m2()
    monkeypatch.setattr(migrations, "MIGRATIONS", (*migrations.MIGRATIONS, m2))
    monkeypatch.setattr(migrations, "LATEST", m2.VERSION)
    folder = tmp_path / "backups"
    for _ in range(4):  # older snapshots are pruned to the newest three
        pre_migration_backup(conn, key, folder)()
    backup = pre_migration_backup(conn, key, folder)
    assert mig.pending()
    assert mig.migrate(backup) == [m2.VERSION]
    snaps = sorted(folder.glob(f"pre-migration-v{m2.VERSION - 1}-*.sqlcipher"))
    assert len(snaps) == 3
    newest = max(snaps, key=lambda p: p.stat().st_mtime_ns)
    old = open_encrypted(newest, key)
    assert migrations.current_version(old) == m2.VERSION - 1  # the pre-migration state
    assert old.execute("SELECT value_json FROM settings").fetchone()[0] == "1"
    old.close()
    assert "note" in [r[1] for r in conn.execute("PRAGMA table_info(settings)")]


def test_failed_backup_stops_the_migration(tmp_path: Path, monkeypatch: Any) -> None:
    conn = open_plain_for_tests()
    mig = SqlMigrator(conn, "1.0")
    mig.migrate(lambda: Path("unused"))
    m2 = _fake_m2()
    monkeypatch.setattr(migrations, "MIGRATIONS", (*migrations.MIGRATIONS, m2))
    monkeypatch.setattr(migrations, "LATEST", m2.VERSION)
    empty = tmp_path / "empty.db"
    empty.write_bytes(b"")
    with pytest.raises(BackupFailed):
        mig.migrate(lambda: empty)
    with pytest.raises(BackupFailed):
        mig.migrate(lambda: tmp_path / "missing.db")
    assert mig.current_version() == m2.VERSION - 1


def test_schema_from_a_newer_app_is_refused() -> None:
    conn = open_plain_for_tests()
    mig = SqlMigrator(conn, "1.0")
    mig.migrate(lambda: Path("unused"))
    conn.execute(
        "INSERT INTO schema_version VALUES (?, 'future', 'now', '9.0')", (migrations.LATEST + 5,)
    )
    with pytest.raises(SchemaTooNew):
        mig.migrate(lambda: Path("unused"))


def test_rotation_in_progress_is_not_a_wrong_key(tmp_path: Path) -> None:
    from tallyport.storage.keys import KeyRotationInProgress

    new, old = new_key().hex(), new_key().hex()
    store = MemorySecretStore({IDENT.cred_db_key: f"rotating:{new}:{old}"})
    with pytest.raises(KeyRotationInProgress) as ex:
        load_key(store)
    assert isinstance(ex.value, KeyMissing)
    assert new not in str(ex.value) and old not in str(ex.value)
    # open_database delegates to secrets.dbkey, which opens with either key.
    for key in (old, new):
        path = tmp_path / f"db-{key[:4]}"
        open_encrypted(path, bytes.fromhex(key)).close()
        conn = open_database(store, path=path, read_only=True)
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone() == (0,)
        conn.close()
