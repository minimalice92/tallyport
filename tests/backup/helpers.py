# SPDX-License-Identifier: Apache-2.0
"""Shared set-up for backup tests: the fixture database in a temp folder, a fake
secret store and fast KDF parameters. Only synthetic data; no real secret anywhere."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from pathlib import Path
from typing import Final

from tallyport.backup import KdfParams, SqlBackupService
from tallyport.branding import Identity, identity
from tallyport.testing import fixture_db
from tallyport.testing.fakes import MemorySecretStore

# Synthetic values for tests and the checked-in format fixtures; they protect nothing.
FIXTURE_PASSPHRASE: Final = "fixture passphrase, synthetic data only"
FAST_KDF: Final = KdfParams(log2_n=10, r=8, p=1)
ITEMS_WITH_TOKENS: Final = ("item_platypus", "item_tartan", "item_houndstooth")
FIXTURE_TIME: Final = dt.datetime(2026, 12, 1, 6, 0, 0, tzinfo=dt.UTC)


def fake_token(item_id: str) -> str:
    return f"fake-token-for-{item_id}-synthetic"


def make_store(
    ident: Identity | None = None, *, passphrase: str | None = FIXTURE_PASSPHRASE
) -> MemorySecretStore:
    ident = ident or identity()
    store = MemorySecretStore({ident.cred_db_key: fixture_db.FIXTURE_KEY.hex()})
    for item_id in ITEMS_WITH_TOKENS:
        store.values[ident.cred_item(item_id)] = fake_token(item_id)
    if passphrase is not None:
        store.values[ident.cred_backup_passphrase] = passphrase
    return store


def make_db(path: Path, *, transactions: int = 40) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fixture_db.build(path, transactions=transactions).close()
    return path


class Clock:
    """A clock that advances one hour per call, so backups get distinct names."""

    def __init__(self, start: dt.datetime = FIXTURE_TIME) -> None:
        self.now = start

    def __call__(self) -> dt.datetime:
        current = self.now
        self.now += dt.timedelta(hours=1)
        return current


def make_service(
    store: MemorySecretStore,
    db_path: Path,
    *,
    app_version: str = "1.0.0-test",
    clock: Callable[[], dt.datetime] | None = None,
) -> SqlBackupService:
    return SqlBackupService(
        store,
        db_path=db_path,
        app_version=app_version,
        kdf=FAST_KDF,
        clock=clock or Clock(),
    )
