# SPDX-License-Identifier: Apache-2.0
"""Shared helpers: the encrypted fixture database and a Toolbox over it."""

from __future__ import annotations

import datetime as dt
import shutil
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import identity
from tallyport.config.settings_store import DbSettingsStore
from tallyport.mcp import data
from tallyport.mcp.tools import Toolbox
from tallyport.reader import open_reader
from tallyport.storage.cipher import open_encrypted
from tallyport.testing import fixture_db
from tallyport.testing.fakes import MemorySecretStore

NOW = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.UTC)


def fixture_store() -> MemorySecretStore:
    return MemorySecretStore({identity().cred_db_key: fixture_db.FIXTURE_KEY.hex()})


def set_settings(path: Path, values: Mapping[str, Any]) -> None:
    conn = open_encrypted(path, fixture_db.FIXTURE_KEY)
    try:
        store = DbSettingsStore(conn)
        for k, v in values.items():
            store.set(k, v)
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def http_allowed_here(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let HttpHost start in this test process without capping its heap: the cap is
    per process and can't be lifted, and sessions here must stay uncapped."""
    monkeypatch.setattr(data, "heap_cap_enabled", lambda: True)


@pytest.fixture(scope="session")
def master_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("mcp") / "fixture.sqlcipher"
    fixture_db.build(path).close()
    return path


MakeToolbox = Callable[..., tuple[Toolbox, Path, MemorySecretStore]]


@pytest.fixture
def make_toolbox(master_db: Path, tmp_path: Path) -> MakeToolbox:
    """A Toolbox over a private copy of the fixture, with the given AI settings."""

    def make(
        settings: Mapping[str, Any] | None = None, *, now: dt.datetime = NOW
    ) -> tuple[Toolbox, Path, MemorySecretStore]:
        path = tmp_path / "db.sqlcipher"
        shutil.copyfile(master_db, path)
        if settings:
            set_settings(path, settings)
        store = fixture_store()
        box = Toolbox(lambda: open_reader(store, path=path), clock=lambda: now)
        return box, path, store

    return make
