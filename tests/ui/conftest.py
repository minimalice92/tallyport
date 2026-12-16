# SPDX-License-Identifier: Apache-2.0
"""Fixtures for the tray's presenters: the fixture database (plain, in memory), fake
settings and user data stores, and a fake worker process.

Tests that open real windows carry the `gui` marker and run only with GUI_TESTS=1
on a Windows desktop, never in CI (they are on the hands-on checklist).
"""

from __future__ import annotations

import datetime as dt
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import Identity
from tallyport.contracts.settings import BY_KEY, Group
from tallyport.testing import fixture_db
from tallyport.testing.fakes import FakeMutex
from tallyport.ui.data import TrayData
from tallyport.ui.services import Services
from tallyport.ui.workerclient import WorkerClient

GUI_ENV = "GUI_TESTS"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"gui: opens real wx windows; runs only with {GUI_ENV}=1 on a desktop, never in CI",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get(GUI_ENV) == "1":
        return
    skip = pytest.mark.skip(reason=f"opt-in: set {GUI_ENV}=1 on a Windows desktop")
    for item in items:
        if "gui" in item.keywords:
            item.add_marker(skip)


class MemorySettings:
    """contracts.settings.SettingsStore in memory, with registry defaults."""

    def __init__(self, values: Mapping[str, Any] | None = None) -> None:
        self.values: dict[str, Any] = dict(values or {})
        self.writes: list[tuple[str, Any]] = []

    def get(self, key: str) -> Any:
        if key not in BY_KEY:
            raise KeyError(key)
        return self.values.get(key, BY_KEY[key].default)

    def set(self, key: str, value: Any) -> None:
        if key not in BY_KEY:
            raise KeyError(key)
        self.values[key] = value
        self.writes.append((key, value))

    def restore_defaults(self, group: Group | None = None) -> None:
        for k in list(self.values):
            if group is None or BY_KEY[k].group == group:
                del self.values[k]

    def export(self) -> dict[str, Any]:
        return {k: self.get(k) for k, s in BY_KEY.items() if s.exported}

    def import_(self, values: Mapping[str, Any]) -> list[str]:
        skipped = []
        for k, v in values.items():
            if k in BY_KEY and BY_KEY[k].exported:
                self.values[k] = v
            else:
                skipped.append(k)
        return skipped


class MemoryUserData:
    """contracts.storage.UserDataStore that records calls (and edits the fixture)."""

    def __init__(self, conn: Any = None) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.conn = conn

    def set_connection_nickname(self, item_id: str, nickname: str | None) -> None:
        self.calls.append(("set_connection_nickname", (item_id, nickname), {}))

    def set_account_fields(self, account_key: str, **kw: Any) -> None:
        self.calls.append(("set_account_fields", (account_key,), kw))

    def add_category_override(self, **kw: Any) -> int:
        self.calls.append(("add_category_override", (), kw))
        return 1

    def remove_category_override(self, override_id: int) -> None:
        self.calls.append(("remove_category_override", (override_id,), {}))

    def add_group(self, name: str) -> None:
        self.calls.append(("add_group", (name,), {}))

    def rename_group(self, old: str, new: str) -> None:
        self.calls.append(("rename_group", (old, new), {}))


class FakeProcess:
    def __init__(self, args: Sequence[str]) -> None:
        self.args = list(args)
        self.code: int | None = None

    def poll(self) -> int | None:
        return self.code

    def finish(self, code: int, status: Mapping[str, Any] | None = None) -> None:
        if status is not None:
            path = Path(self.args[self.args.index("--status-file") + 1])
            path.write_text(json.dumps(status), encoding="utf-8")
        self.code = code


class FakeSpawner:
    def __init__(self) -> None:
        self.started: list[FakeProcess] = []
        self.fail = False

    def __call__(self, args: Sequence[str]) -> FakeProcess:
        if self.fail:
            raise OSError("cannot start")
        p = FakeProcess(args)
        self.started.append(p)
        return p

    @property
    def last(self) -> FakeProcess:
        return self.started[-1]


@pytest.fixture(scope="session")
def fixture_conn() -> Any:
    return fixture_db.build(None, transactions=300)


@pytest.fixture
def data(fixture_conn: Any) -> TrayData:
    return TrayData(fixture_conn)


@pytest.fixture
def identity() -> Identity:
    return Identity(app_id="uitest", display_name="Test App")


@pytest.fixture
def spawner() -> FakeSpawner:
    return FakeSpawner()


@pytest.fixture
def services(tmp_path: Path, data: TrayData, identity: Identity, spawner: FakeSpawner) -> Services:
    FakeMutex.held.clear()
    worker = WorkerClient(identity, spawner=spawner, command=["worker"], work_dir=tmp_path / "run")
    return Services(
        identity=identity,
        data=data,
        settings=MemorySettings(),
        user_data=MemoryUserData(),
        worker=worker,
        sync_mutex=FakeMutex("sync-test"),
        progress_path=tmp_path / "progress.json",
        cancel_path=tmp_path / "cancel.request",
        log_dir=tmp_path / "logs",
    )


# The fixture's "today" (fixture_db.DEFAULT_TODAY), at 08:00 UTC.
FIXTURE_NOW = dt.datetime.combine(fixture_db.DEFAULT_TODAY, dt.time(8), dt.UTC)
