# SPDX-License-Identifier: Apache-2.0
"""Review R5 (I1): two processes opening an old database at once (the tray and the
logon worker). Both see a pending migration; exactly one snapshots and migrates, the
other waits and finds nothing to do, and neither raises. Real SQLCipher in a temp
folder, MemorySecretStore, a test app ID; threads stand in for the two processes
(the migration lock is a byte-range lock per open handle, so it holds between
threads too)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import Identity
from tallyport.storage import db, migrations
from tallyport.storage.migrator import SqlMigrator
from tallyport.testing.fakes import MemorySecretStore
from tallyport.worker import wiring

IDENT = Identity(app_id="migracetest", display_name="Migration Race Test")


def _schema_1(store: MemorySecretStore, appdata: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as mp:
        mp.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:1])
        mp.setattr(migrations, "LATEST", migrations.MIGRATIONS[0].VERSION)
        wiring.open_app_database(store, IDENT, appdata).close()


def _version(store: MemorySecretStore, appdata: str) -> int:
    conn = db.open_database(store, path=IDENT.database_path(appdata), ident=IDENT)
    try:
        return int(conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0])
    finally:
        conn.close()


def _race(fn: Callable[[], Any]) -> tuple[list[Any], list[BaseException]]:
    results: list[Any] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            results.append(fn())
        except BaseException as ex:
            errors.append(ex)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return results, errors


def _first_call_waits(barrier: threading.Barrier, fn: Callable[..., Any]) -> Callable[..., Any]:
    """Each thread's first call meets the other's at the barrier, so both have read
    the old schema before either migrates."""
    seen: set[int] = set()

    def wrapped(*a: Any, **kw: Any) -> Any:
        out = fn(*a, **kw)
        me = threading.get_ident()
        if me not in seen:
            seen.add(me)
            barrier.wait(timeout=30)
        return out

    return wrapped


def test_two_openers_one_migrates_one_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, appdata = MemorySecretStore(), str(tmp_path / "appdata")
    _schema_1(store, appdata, monkeypatch)
    assert _version(store, appdata) == 1
    barrier = threading.Barrier(2)
    monkeypatch.setattr(
        wiring, "_needs_migrator", _first_call_waits(barrier, wiring._needs_migrator)
    )
    applied: list[list[int]] = []
    real_apply = migrations.apply_pending

    def recording_apply(conn: Any, app_version: str) -> list[int]:
        out = real_apply(conn, app_version)
        applied.append(out)
        return out

    monkeypatch.setattr(migrations, "apply_pending", recording_apply)

    def open_and_read() -> int:
        conn = wiring.open_app_database(store, IDENT, appdata)
        try:
            return migrations.current_version(conn)
        finally:
            conn.close()

    results, errors = _race(open_and_read)
    assert errors == []
    assert results == [migrations.LATEST, migrations.LATEST]
    assert applied == [[m.VERSION for m in migrations.MIGRATIONS[1:]]]  # exactly one migrated
    snaps = list(wiring.snapshot_folder(IDENT, appdata).glob("pre-migration-v1-*"))
    assert len(snaps) == 1
    assert _version(store, appdata) == migrations.LATEST


def test_apply_pending_rechecks_under_the_write_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner alone, with no migration lock around it: the loser used to insert a
    schema_version row that already existed (UNIQUE constraint failed)."""
    store, appdata = MemorySecretStore(), str(tmp_path / "appdata")
    _schema_1(store, appdata, monkeypatch)
    path = IDENT.database_path(appdata)
    conns = [db.open_database(store, path=path, ident=IDENT) for _ in range(2)]
    barrier = threading.Barrier(2)
    monkeypatch.setattr(
        migrations, "current_version", _first_call_waits(barrier, migrations.current_version)
    )
    it = iter(conns)
    lock = threading.Lock()

    def migrate() -> list[int]:
        with lock:
            conn = next(it)
        return migrations.apply_pending(conn, "test")

    try:
        results, errors = _race(migrate)
    finally:
        for c in conns:
            c.close()
    assert errors == []
    assert sorted(results, key=len) == [[], [m.VERSION for m in migrations.MIGRATIONS[1:]]]
    assert _version(store, appdata) == migrations.LATEST


def test_migration_lock_held_elsewhere_means_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tallyport.platform.windows import FileLock, migration_lock_path

    store, appdata = MemorySecretStore(), str(tmp_path / "appdata")
    _schema_1(store, appdata, monkeypatch)
    other = FileLock(migration_lock_path(IDENT, appdata))
    assert other.acquire()
    try:
        with pytest.raises(wiring.MigrationBusy):
            wiring.open_app_database(store, IDENT, appdata, lock_wait_s=0.0)
    finally:
        other.release()
    assert _version(store, appdata) == 1  # nothing changed, no snapshot
    assert not wiring.snapshot_folder(IDENT, appdata).exists()
    conn = wiring.open_app_database(store, IDENT, appdata)
    conn.close()
    assert _version(store, appdata) == migrations.LATEST


def test_up_to_date_database_takes_no_lock(tmp_path: Path) -> None:
    store, appdata = MemorySecretStore(), str(tmp_path / "appdata")
    wiring.open_app_database(store, IDENT, appdata).close()
    conn = wiring.open_app_database(store, IDENT, appdata, lock_wait_s=0.0)
    try:
        assert not SqlMigrator(conn, "x").pending()
    finally:
        conn.close()
