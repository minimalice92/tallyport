# SPDX-License-Identifier: Apache-2.0
"""Rule 16: a backup written by any earlier release restores in this one.

Each tests/backup/data/format-<n>.zip was written once by the release that
introduced format n (python -m tests.backup.make_format_fixture) from the fixture
database, fake tokens and a synthetic passphrase, and is never regenerated."""

from __future__ import annotations

from pathlib import Path

import pytest

from tallyport.backup import format as fmt
from tallyport.branding import identity
from tallyport.contracts.services import BACKUP_FORMAT_VERSION
from tallyport.secrets.dbkey import read_key
from tallyport.storage import cipher, migrations
from tallyport.testing.fakes import MemorySecretStore
from tests.backup.helpers import FIXTURE_PASSPHRASE, ITEMS_WITH_TOKENS, fake_token, make_service
from tests.backup.make_format_fixture import fixture_path

IDENT = identity()
VERSIONS = range(1, BACKUP_FORMAT_VERSION + 1)


def test_every_format_has_a_fixture() -> None:
    for version in VERSIONS:
        assert fixture_path(version).is_file(), f"missing synthetic backup for format {version}"


@pytest.mark.parametrize("version", VERSIONS)
def test_old_format_restores_and_migrates(version: int, tmp_path: Path) -> None:
    store = MemorySecretStore()
    db = tmp_path / "data" / "live.db"
    service = make_service(store, db)

    info = service.restore(fixture_path(version), FIXTURE_PASSPHRASE)
    assert info.format_version == version
    assert info.item_count == len(ITEMS_WITH_TOKENS)
    for item_id in ITEMS_WITH_TOKENS:
        assert store.get(IDENT.cred_item(item_id)) == fake_token(item_id)

    stored = read_key(store, IDENT)
    assert stored is not None
    key = stored.current
    conn = cipher.open_encrypted(db, key)
    try:
        assert migrations.current_version(conn) == info.schema_version
        migrations.apply_pending(conn, "test")  # what start-up does next (rule 9)
        assert migrations.current_version(conn) == int(migrations.LATEST)
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 4
        assert conn.execute("SELECT COUNT(*) FROM v_transactions").fetchone()[0] > 0
    finally:
        conn.close()


@pytest.mark.parametrize("version", VERSIONS)
def test_old_format_passes_structure_check(version: int) -> None:
    manifest = fmt.check_structure(fixture_path(version), BACKUP_FORMAT_VERSION)
    assert manifest.format_version == version
