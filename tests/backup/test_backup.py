# SPDX-License-Identifier: Apache-2.0
"""Backup, restore and retention against the fixture database and a fake store
(rules 10 and 16, F11, F31, review R4)."""

from __future__ import annotations

import datetime as dt
import json
import zipfile
from pathlib import Path

import pytest

from tallyport.backup import (
    GLOSSARY_CLIENT_ID_MISMATCH,
    BackupCorrupt,
    BackupTooNew,
    NewerConnections,
    PassphraseMissing,
    RestoreBusy,
    SqlBackupService,
    TokenMissing,
    WrongPassphrase,
    client_id_fingerprint,
)
from tallyport.backup import format as fmt
from tallyport.branding import identity
from tallyport.contracts.platform import SecretUnavailable
from tallyport.contracts.services import BACKUP_FORMAT_VERSION, BackupService
from tallyport.secrets.dbkey import encode_rotating, read_key
from tallyport.secrets.scrubber import default_scrubber
from tallyport.storage import cipher, migrations
from tallyport.testing.fakes import MemorySecretStore
from tests.backup.helpers import (
    FIXTURE_PASSPHRASE,
    ITEMS_WITH_TOKENS,
    fake_token,
    make_db,
    make_service,
    make_store,
)

IDENT = identity()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return make_db(tmp_path / "pc1" / "live.db")


@pytest.fixture
def store() -> MemorySecretStore:
    return make_store()


@pytest.fixture
def service(store: MemorySecretStore, db: Path) -> SqlBackupService:
    return make_service(store, db)


def counts(path: Path, key: bytes) -> dict[str, int]:
    conn = cipher.open_encrypted(path, key, read_only=True)
    try:
        return {
            t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("items", "accounts", "transactions", "catalog")
        }
    finally:
        conn.close()


def rewrite_member(path: Path, name: str, data: bytes) -> None:
    with zipfile.ZipFile(path) as z:
        members = {n: z.read(n) for n in z.namelist()}
    members[name] = data
    with zipfile.ZipFile(path, "w") as z:
        for n, d in members.items():
            z.writestr(n, d)


def test_implements_contract(service: SqlBackupService) -> None:
    assert isinstance(service, BackupService)


def test_back_up_records_versions_and_connections(
    service: SqlBackupService, tmp_path: Path
) -> None:
    info = service.back_up(tmp_path / "backups")
    assert info.path.is_file()
    assert fmt.name_pattern(IDENT).fullmatch(info.path.name)
    assert info.format_version == BACKUP_FORMAT_VERSION
    assert info.schema_version == int(migrations.LATEST)
    assert info.app_version == "1.0.0-test"
    assert info.item_count == len(ITEMS_WITH_TOKENS)  # the archived item has no token
    assert service.list_backups(tmp_path / "backups") == [info]
    assert not list((tmp_path / "backups").glob("bk-*"))  # staging removed


def test_backup_holds_no_plain_text(service: SqlBackupService, tmp_path: Path) -> None:
    info = service.back_up(tmp_path / "backups")
    raw = info.path.read_bytes()
    with zipfile.ZipFile(info.path) as z:
        raw += b"".join(z.read(n) for n in z.namelist())
    for needle in [fake_token(i) for i in ITEMS_WITH_TOKENS] + [
        FIXTURE_PASSPHRASE,
        "First Platypus Bank",
        "item_platypus",
        "SQLite format 3",
        cipher.KEY_BYTES * "7a",
    ]:
        assert needle.encode() not in raw, needle
        assert needle.encode("utf-16-le") not in raw, needle


def test_restore_on_second_pc_brings_back_every_connection(
    service: SqlBackupService, db: Path, tmp_path: Path
) -> None:
    info = service.back_up(tmp_path / "backups")
    before = counts(db, bytes.fromhex("7a" * 32))

    new_store = MemorySecretStore()  # a new PC: no key, no tokens, no passphrase
    new_db = tmp_path / "pc2" / "data" / "live.db"
    restored = make_service(new_store, new_db).restore(info.path, FIXTURE_PASSPHRASE)

    assert restored.item_count == len(ITEMS_WITH_TOKENS)
    for item_id in ITEMS_WITH_TOKENS:
        assert new_store.get(IDENT.cred_item(item_id)) == fake_token(item_id)
    assert new_store.get(IDENT.cred_backup_passphrase) == FIXTURE_PASSPHRASE
    stored = read_key(new_store, IDENT)
    assert stored is not None
    key = stored.current
    assert key != bytes.fromhex("7a" * 32)
    assert counts(new_db, key) == before
    # A single file: no WAL left behind to confuse the next open.
    assert not Path(f"{new_db}-wal").exists()


def test_restore_registers_passphrase_and_tokens_with_scrubber(
    service: SqlBackupService, tmp_path: Path
) -> None:
    info = service.back_up(tmp_path / "backups")
    make_service(MemorySecretStore(), tmp_path / "pc2" / "x.db").restore(
        info.path, FIXTURE_PASSPHRASE
    )
    scrubbed = default_scrubber().scrub(f"oops {FIXTURE_PASSPHRASE} {fake_token('item_tartan')}")
    assert FIXTURE_PASSPHRASE not in scrubbed
    assert fake_token("item_tartan") not in scrubbed


def test_wrong_passphrase_changes_nothing(service: SqlBackupService, tmp_path: Path) -> None:
    info = service.back_up(tmp_path / "backups")
    new_store = MemorySecretStore()
    new_db = tmp_path / "pc2" / "live.db"
    with pytest.raises(WrongPassphrase) as err:
        make_service(new_store, new_db).restore(info.path, "not the right passphrase")
    assert "not the right" not in str(err.value)
    assert new_store.values == {}
    assert not new_db.exists()


def test_restore_over_existing_database_keeps_it_aside(
    service: SqlBackupService, store: MemorySecretStore, db: Path, tmp_path: Path
) -> None:
    info = service.back_up(tmp_path / "backups")
    key = bytes.fromhex("7a" * 32)
    conn = cipher.open_encrypted(db, key)
    conn.execute("DELETE FROM category_overrides")
    conn.close()

    service.restore(info.path, FIXTURE_PASSPHRASE)

    stored = read_key(store, IDENT)
    assert stored is not None and stored.current == key  # the stored key is kept
    aside = [
        p for p in db.parent.glob(db.name + fmt_before()) if not p.name.endswith(("-wal", "-shm"))
    ]
    assert len(aside) == 1
    assert counts(aside[0], key)["transactions"] == counts(db, key)["transactions"]
    restored = cipher.open_encrypted(db, key, read_only=True)
    assert restored.execute("SELECT COUNT(*) FROM category_overrides").fetchone()[0] > 0
    restored.close()


def fmt_before() -> str:
    from tallyport.backup.service import BEFORE_RESTORE

    return BEFORE_RESTORE + "*"


class LockedKeyStore(MemorySecretStore):
    """The database key exists but can't be read (admin password reset, F31)."""

    def get(self, target: str) -> str | None:
        if target == IDENT.cred_db_key and target in self.values:
            raise SecretUnavailable("fake: unreadable")
        return super().get(target)


def test_recovery_restore_replaces_unreadable_key(
    service: SqlBackupService, db: Path, tmp_path: Path
) -> None:
    info = service.back_up(tmp_path / "backups")
    locked = LockedKeyStore({IDENT.cred_db_key: "00" * 32})
    make_service(locked, db).restore(info.path, FIXTURE_PASSPHRASE)
    new_key = bytes.fromhex(locked.values[IDENT.cred_db_key])
    assert new_key != bytes(32)
    assert counts(db, new_key)["items"] == 4
    assert locked.values[IDENT.cred_item("item_tartan")] == fake_token("item_tartan")


def test_restore_refuses_while_database_is_open(
    service: SqlBackupService, db: Path, tmp_path: Path
) -> None:
    info = service.back_up(tmp_path / "backups")
    holder = open(db, "rb")  # noqa: SIM115 (held open on purpose)
    try:
        with pytest.raises(RestoreBusy):
            service.restore(info.path, FIXTURE_PASSPHRASE)
    finally:
        holder.close()
    assert not list(db.parent.glob(db.name + fmt_before()))
    assert counts(db, bytes.fromhex("7a" * 32))["items"] == 4


def test_back_up_needs_a_passphrase(db: Path, tmp_path: Path) -> None:
    with pytest.raises(PassphraseMissing):
        make_service(make_store(passphrase=None), db).back_up(tmp_path / "b")
    assert not list((tmp_path / "b").glob("*"))


def test_unreadable_token_fails_the_backup(db: Path, tmp_path: Path) -> None:
    class BrokenTokens(MemorySecretStore):
        def get(self, target: str) -> str | None:
            if target == IDENT.cred_item("item_tartan"):
                raise SecretUnavailable("fake: unreadable")
            return super().get(target)

    store = BrokenTokens(make_store().values)
    with pytest.raises(SecretUnavailable):
        make_service(store, db).back_up(tmp_path / "b")
    assert list((tmp_path / "b").iterdir()) == []


def test_damaged_backups_are_refused(service: SqlBackupService, tmp_path: Path) -> None:
    info = service.back_up(tmp_path / "backups")
    target = make_service(MemorySecretStore(), tmp_path / "pc2" / "x.db")

    truncated = tmp_path / "truncated.zip"
    truncated.write_bytes(info.path.read_bytes()[:5000])
    with pytest.raises(BackupCorrupt):
        target.restore(truncated, FIXTURE_PASSPHRASE)

    flipped = tmp_path / "flipped.zip"
    flipped.write_bytes(info.path.read_bytes())
    with zipfile.ZipFile(info.path) as z:
        data = bytearray(z.read(fmt.DATABASE))
    data[9000] ^= 0xFF
    rewrite_member(flipped, fmt.DATABASE, bytes(data))
    with pytest.raises(BackupCorrupt):
        target.restore(flipped, FIXTURE_PASSPHRASE)


def test_tampered_manifest_is_refused(service: SqlBackupService, tmp_path: Path) -> None:
    info = service.back_up(tmp_path / "backups")
    with zipfile.ZipFile(info.path) as z:
        manifest = json.loads(z.read(fmt.MANIFEST))
    manifest["app_version"] = "9.9.9"
    rewrite_member(info.path, fmt.MANIFEST, json.dumps(manifest).encode())
    with pytest.raises(BackupCorrupt):
        make_service(MemorySecretStore(), tmp_path / "pc2" / "x.db").restore(
            info.path, FIXTURE_PASSPHRASE
        )


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("format_version", BACKUP_FORMAT_VERSION + 1, BackupTooNew),
        ("schema_version", int(migrations.LATEST) + 1, BackupTooNew),
        ("kdf", {"name": "scrypt", "log2_n": 30, "r": 8, "p": 1, "salt": "00" * 16}, BackupCorrupt),
        ("kdf", {"name": "argon9"}, BackupCorrupt),
        ("created_at", "yesterday", BackupCorrupt),
    ],
)
def test_manifest_limits(
    service: SqlBackupService, tmp_path: Path, field: str, value: object, error: type
) -> None:
    info = service.back_up(tmp_path / "backups")
    with zipfile.ZipFile(info.path) as z:
        manifest = json.loads(z.read(fmt.MANIFEST))
    manifest[field] = value
    rewrite_member(info.path, fmt.MANIFEST, json.dumps(manifest).encode())
    with pytest.raises(error):
        make_service(MemorySecretStore(), tmp_path / "pc2" / "x.db").restore(
            info.path, FIXTURE_PASSPHRASE
        )


def test_verify(service: SqlBackupService, tmp_path: Path) -> None:
    info = service.back_up(tmp_path / "backups")
    assert service.verify(info.path, FIXTURE_PASSPHRASE) == info
    with pytest.raises(WrongPassphrase):
        service.verify(info.path, "another passphrase entirely")


def test_list_skips_unreadable_and_foreign_files(service: SqlBackupService, tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    info = service.back_up(folder)
    (folder / fmt.backup_name(IDENT, dt.datetime(2020, 1, 1, tzinfo=dt.UTC))).write_bytes(b"junk")
    (folder / "holiday-photos.zip").write_bytes(b"not ours")
    assert service.list_backups(folder) == [info]
    assert service.list_backups(tmp_path / "missing") == []


def test_same_second_backups_get_distinct_names(
    db: Path, store: MemorySecretStore, tmp_path: Path
) -> None:
    fixed = dt.datetime(2026, 12, 2, 6, 0, tzinfo=dt.UTC)
    svc = make_service(store, db, clock=lambda: fixed)
    a = svc.back_up(tmp_path / "b")
    b = svc.back_up(tmp_path / "b")
    assert a.path != b.path
    assert [i.path for i in svc.list_backups(tmp_path / "b")] == [b.path, a.path]


# --- Retention ---------------------------------------------------------------------


def test_prune_keeps_newest(service: SqlBackupService, tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    made = [service.back_up(folder).path for _ in range(5)]
    other = folder / "notes.txt"
    other.write_text("keep me")
    deleted = service.prune(folder, 2)
    assert sorted(deleted) == sorted(made[:3])
    assert sorted(p for p in folder.iterdir()) == sorted([*made[3:], other])


def test_prune_never_deletes_newest_good_backup(service: SqlBackupService, tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    made = [service.back_up(folder).path for _ in range(4)]
    for path in made[2:]:  # the two newest are damaged
        path.write_bytes(path.read_bytes()[:-100])
    deleted = service.prune(folder, 2)
    assert deleted == [made[0]]
    assert made[1].exists()


def test_prune_keeps_at_least_one(service: SqlBackupService, tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    made = [service.back_up(folder).path for _ in range(2)]
    assert service.prune(folder, 0) == [made[0]]
    assert service.prune(tmp_path / "missing", 3) == []


@pytest.mark.parametrize("live_db", [True, False])
def test_restore_settles_an_interrupted_rotation(
    service: SqlBackupService, db: Path, tmp_path: Path, live_db: bool
) -> None:
    info = service.back_up(tmp_path / "backups")
    old = bytes.fromhex("7a" * 32)
    new = bytes.fromhex("5c" * 32)
    store = make_store()
    store.values[IDENT.cred_db_key] = encode_rotating(new, old)  # the file still opens with old
    target = db if live_db else tmp_path / "pc2" / "live.db"
    if live_db:  # a backup also works mid-rotation
        assert make_service(store, target).back_up(tmp_path / "b2").item_count == 3
    make_service(store, target).restore(info.path, FIXTURE_PASSPHRASE)
    settled = read_key(store, IDENT)
    assert settled is not None and not settled.rotating
    assert settled.current == (old if live_db else new)
    assert counts(target, settled.current)["items"] == 4
    if live_db:
        aside = [p for p in db.parent.glob(db.name + fmt_before()) if p.name.endswith("Z")]
        assert counts(aside[0], old)["items"] == 4


# --- Review R4 findings --------------------------------------------------------------


def test_missing_token_for_active_connection_writes_nothing(db: Path, tmp_path: Path) -> None:
    store = make_store()
    del store.values[IDENT.cred_item("item_tartan")]
    with pytest.raises(TokenMissing) as err:
        make_service(store, db).back_up(tmp_path / "b")
    assert err.value.connections == ["Family login"]  # nickname before bank name
    assert list((tmp_path / "b").iterdir()) == []


def add_newer_connection(db: Path) -> None:
    conn = cipher.open_encrypted(db, bytes.fromhex("7a" * 32))
    row = conn.execute("SELECT * FROM items WHERE item_id = 'item_tartan'").fetchone()
    cols = [d[0] for d in conn.execute("SELECT * FROM items LIMIT 0").description]
    data = dict(zip(cols, row, strict=True))
    data.update(item_id="item_newer", institution_name="Newer Bank")
    conn.execute(
        f"INSERT INTO items ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        [data[c] for c in cols],
    )
    conn.close()


def test_restore_refuses_to_drop_newer_connections(
    service: SqlBackupService, store: MemorySecretStore, db: Path, tmp_path: Path
) -> None:
    info = service.back_up(tmp_path / "backups")
    add_newer_connection(db)
    store.values[IDENT.cred_item("item_newer")] = fake_token("item_newer")
    before = dict(store.values)

    with pytest.raises(NewerConnections) as err:
        service.restore(info.path, FIXTURE_PASSPHRASE)
    assert err.value.connections == ["Newer Bank"]
    assert err.value.glossary_key == "backup.restore.newer_connections"
    assert fake_token("item_newer") not in str(err.value)
    assert store.values == before  # nothing changed
    assert counts(db, bytes.fromhex("7a" * 32))["items"] == 5

    service.restore(info.path, FIXTURE_PASSPHRASE, drop_newer_connections=True)
    assert counts(db, bytes.fromhex("7a" * 32))["items"] == 4
    assert store.values[IDENT.cred_item("item_newer")] == fake_token("item_newer")  # kept


def test_busy_database_changes_nothing(
    service: SqlBackupService, store: MemorySecretStore, db: Path, tmp_path: Path
) -> None:
    from tallyport.secrets import dbkey

    info = service.back_up(tmp_path / "backups")
    store.values[IDENT.cred_item("item_tartan")] = "live-token-changed-synthetic"
    before = dict(store.values)
    held = dbkey.open_database(db, store, IDENT)
    held.execute("SELECT 1").fetchall()
    try:
        with pytest.raises(RestoreBusy):
            service.restore(info.path, FIXTURE_PASSPHRASE)
    finally:
        held.close()
    assert store.values == before


def test_moved_aside_names_never_collide(
    service: SqlBackupService, db: Path, tmp_path: Path
) -> None:
    info = service.back_up(tmp_path / "backups")
    for _ in range(3):
        service.restore(info.path, FIXTURE_PASSPHRASE)
    mains = [
        p for p in db.parent.glob(db.name + fmt_before()) if not p.name.endswith(("-wal", "-shm"))
    ]
    assert len(mains) == 3


def test_client_id_mismatch_warns(db: Path, tmp_path: Path) -> None:
    store = make_store()
    store.values[IDENT.cred_client_id] = "client-one-synthetic"
    info = make_service(store, db).back_up(tmp_path / "b")

    same = MemorySecretStore({IDENT.cred_client_id: "client-one-synthetic"})
    svc = make_service(same, tmp_path / "pc2" / "a.db")
    svc.restore(info.path, FIXTURE_PASSPHRASE)
    assert svc.last_warnings == []

    other = MemorySecretStore({IDENT.cred_client_id: "client-two-synthetic"})
    svc = make_service(other, tmp_path / "pc3" / "a.db")
    svc.restore(info.path, FIXTURE_PASSPHRASE)
    assert svc.last_warnings == [GLOSSARY_CLIENT_ID_MISMATCH]
    assert client_id_fingerprint(" x ") == client_id_fingerprint("x")


def test_stale_staging_folders_are_removed(service: SqlBackupService, tmp_path: Path) -> None:
    import os
    import time

    folder = tmp_path / "backups"
    folder.mkdir()
    stale, fresh, mine = folder / "bk-abcd1234", folder / "vf-zz_y9876", folder / "bk-photos"
    for d in (stale, fresh, mine):
        d.mkdir()
    old = time.time() - 3 * 24 * 3600
    os.utime(stale, (old, old))
    os.utime(mine, (old, old))
    service.back_up(folder)
    assert not stale.exists()
    assert fresh.exists() and mine.exists()


def write_zip(path: Path, members: dict[str, bytes], method: int = zipfile.ZIP_STORED) -> None:
    with zipfile.ZipFile(path, "w", method) as z:
        for name, data in members.items():
            z.writestr(name, data)


def test_crafted_files_never_stop_listing_or_pruning(
    service: SqlBackupService, tmp_path: Path
) -> None:
    folder = tmp_path / "backups"
    good = service.back_up(folder)
    with zipfile.ZipFile(good.path) as z:
        manifest = json.loads(z.read(fmt.MANIFEST))
    bad_manifests = [
        json.dumps({**manifest, "format_version": 1})
        .replace('"format_version": 1', '"format_version": 1e999')
        .encode(),
        b"[" * 100_000 + b"]" * 100_000,
        json.dumps({**manifest, "format_version": 0}).encode(),
        json.dumps({**manifest, "item_count": True}).encode(),
        json.dumps({**manifest, "schema_version": "1"}).encode(),
        json.dumps([1, 2]).encode(),
        b"\xff\xfe",
    ]
    stamp = dt.datetime(2020, 1, 1, tzinfo=dt.UTC)
    for i, text in enumerate(bad_manifests):
        write_zip(folder / fmt.backup_name(IDENT, stamp, i + 1), {fmt.MANIFEST: text})
    write_zip(  # compressed bomb: tiny on disk, huge when read
        folder / fmt.backup_name(IDENT, stamp, 50),
        {fmt.MANIFEST: b" " * (8 << 20) + json.dumps(manifest).encode()},
        zipfile.ZIP_DEFLATED,
    )
    assert service.list_backups(folder) == [good]
    service.prune(folder, 1)
    assert good.path.exists()


def test_extra_or_compressed_members_are_refused(service: SqlBackupService, tmp_path: Path) -> None:
    info = service.back_up(tmp_path / "backups")
    with zipfile.ZipFile(info.path) as z:
        members = {n: z.read(n) for n in z.namelist()}

    extra = tmp_path / "extra.zip"
    write_zip(extra, {**members, "../evil.txt": b"x"})
    with pytest.raises(BackupCorrupt):
        fmt.check_structure(extra, BACKUP_FORMAT_VERSION)

    deflated = tmp_path / "deflated.zip"
    write_zip(deflated, members, zipfile.ZIP_DEFLATED)
    with pytest.raises(BackupCorrupt):
        fmt.check_structure(deflated, BACKUP_FORMAT_VERSION)

    missing = tmp_path / "missing.zip"
    write_zip(missing, {k: v for k, v in members.items() if k != fmt.TOKENS})
    with pytest.raises(BackupCorrupt):
        fmt.check_structure(missing, BACKUP_FORMAT_VERSION)


@pytest.mark.parametrize(
    ("log2_n", "r", "p"), [(20, 8, 1), (18, 32, 1), (17, 8, 16), (18, 16, 1), (9, 8, 1)]
)
def test_kdf_bounds(log2_n: int, r: int, p: int) -> None:
    with pytest.raises(BackupCorrupt):
        fmt.KdfParams(log2_n=log2_n, r=r, p=p, salt=b"s" * 16).check()


def test_kdf_bounds_accept_default_and_max() -> None:
    fmt.KdfParams(salt=b"s" * 16).check()
    fmt.KdfParams(log2_n=18, r=8, p=4, salt=b"s" * 16).check()  # exactly 256 MiB
