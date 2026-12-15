# SPDX-License-Identifier: Apache-2.0
"""The settings store over the real schema (migration 1) and the fixture database."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tallyport.contracts.settings import BY_KEY, REGISTRY, SETTINGS_VERSION, Group, SettingsStore
from tallyport.secrets.settings_store import (
    EXPORT_VERSION_KEY,
    VALIDATORS,
    DbSettingsStore,
    InvalidSetting,
    is_valid,
)
from tallyport.storage import migrations
from tallyport.storage.cipher import open_plain_for_tests
from tallyport.testing import fixture_db

NOW = "2026-12-15T12:00:00Z"


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    c = open_plain_for_tests()
    migrations.apply_pending(c, "0.0.0-test")
    yield c
    c.close()


@pytest.fixture
def store(conn: sqlite3.Connection) -> DbSettingsStore:
    return DbSettingsStore(conn, now=lambda: NOW)


def _rows(conn: sqlite3.Connection) -> dict[str, Any]:
    return {k: json.loads(v) for k, v in conn.execute("SELECT key, value_json FROM settings")}


def test_implements_the_contract(store: DbSettingsStore) -> None:
    assert isinstance(store, SettingsStore)


@pytest.mark.parametrize("setting", REGISTRY, ids=lambda s: s.key)
def test_every_default_is_valid_and_returned_when_nothing_is_stored(
    store: DbSettingsStore, setting: Any
) -> None:
    assert is_valid(setting, setting.default)
    assert store.get(setting.key) == setting.default


def test_validators_only_name_registry_keys() -> None:
    assert set(VALIDATORS) <= set(BY_KEY)


def test_defaults_are_copies(store: DbSettingsStore) -> None:
    store.get("schedule.times").append("23:00")
    assert store.get("schedule.times") == ["00:00", "06:00", "12:00", "18:00"]


def test_set_and_get_round_trip(store: DbSettingsStore, conn: sqlite3.Connection) -> None:
    store.set("schedule.times", ["07:30", "19:30"])
    store.set("backup.keep", 3)
    store.set("ai.hidden_groups", ["Family"])
    store.set("advanced.preview_features", {"weekly_digest": True})
    store.set("schedule.paused_until", "2026-12-16T08:00:00+00:00")
    assert store.get("schedule.times") == ["07:30", "19:30"]
    assert store.get("backup.keep") == 3
    assert store.get("advanced.preview_features") == {"weekly_digest": True}
    row = conn.execute("SELECT updated_at FROM settings WHERE key = 'backup.keep'").fetchone()
    assert row[0] == NOW
    store.set("backup.keep", 4)  # upsert
    assert store.get("backup.keep") == 4


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("backup.keep", True),  # bool is not an int
        ("backup.keep", "14"),
        ("backup.keep", 0),
        ("startup.with_windows", 1),
        ("plaid.environment", "development"),
        ("schedule.times", []),
        ("schedule.times", ["25:00"]),
        ("schedule.times", ["06:00", "06:00"]),
        ("schedule.paused_until", "tomorrow"),
        ("backup.schedule", "hourly"),
        ("advanced.log_level", "trace"),
        ("advanced.preview_features", {"x": "on"}),
        ("ai.hidden_groups", [1]),
        ("ai.http_port", 80),
    ],
)
def test_invalid_values_are_refused(store: DbSettingsStore, key: str, value: Any) -> None:
    with pytest.raises(InvalidSetting):
        store.set(key, value)
    assert store.get(key) == BY_KEY[key].default


def test_unknown_keys_raise(store: DbSettingsStore) -> None:
    with pytest.raises(KeyError):
        store.get("no.such")
    with pytest.raises(KeyError):
        store.set("no.such", 1)


@pytest.mark.parametrize("raw", ["not json", '"14"', "null"])
def test_bad_stored_value_falls_back_to_default(
    store: DbSettingsStore, conn: sqlite3.Connection, raw: str, caplog: pytest.LogCaptureFixture
) -> None:
    conn.execute(
        "INSERT INTO settings (key, value_json, updated_at) VALUES ('backup.keep', ?, ?)",
        (raw, NOW),
    )
    assert store.get("backup.keep") == 14
    assert "backup.keep" in caplog.text


def test_restore_defaults_keeps_internal_and_unknown_rows(
    store: DbSettingsStore, conn: sqlite3.Connection
) -> None:
    store.set("backup.keep", 3)
    store.set("ai.allow_sql", True)
    store.set("internal.client_user_id", "00000000-0000-4000-8000-000000000001")
    conn.execute(
        "INSERT INTO settings (key, value_json, updated_at) VALUES ('future.x', '1', ?)", (NOW,)
    )
    store.restore_defaults(Group.BACKUP)
    assert store.get("backup.keep") == 14
    assert store.get("ai.allow_sql") is True
    store.restore_defaults()
    assert store.get("ai.allow_sql") is False
    assert _rows(conn) == {
        "internal.client_user_id": "00000000-0000-4000-8000-000000000001",
        "future.x": 1,
    }
    store.restore_defaults(Group.INTERNAL)  # nothing user-visible there: no-op
    assert "internal.client_user_id" in _rows(conn)


def test_export_holds_only_exported_settings(store: DbSettingsStore) -> None:
    store.set("internal.first_run_done", True)
    store.set("plaid.environment", "production")
    out = store.export()
    assert out[EXPORT_VERSION_KEY] == SETTINGS_VERSION
    assert set(out) - {EXPORT_VERSION_KEY} == {s.key for s in REGISTRY if s.exported}
    assert "plaid.environment" not in out
    assert not any(k.startswith("internal.") for k in out)
    json.dumps(out)


def test_import_round_trip_skips_and_keeps(
    store: DbSettingsStore, conn: sqlite3.Connection
) -> None:
    store.set("backup.keep", 5)
    exported = store.export()
    other = DbSettingsStore(open_plain_for_tests(), now=lambda: NOW)
    migrations.apply_pending(other._conn, "0.0.0-test")  # type: ignore[arg-type]
    exported.update(
        {
            "plaid.environment": "production",  # never imported
            "internal.first_run_done": True,  # never imported
            "ai.http_port": 5,  # invalid
            "future.setting": {"from": "a newer version"},  # kept as is
            "future.bad": {1, 2},  # not JSON: skipped
        }
    )
    skipped = other.import_(exported)
    assert sorted(skipped) == [
        "ai.http_port",
        "future.bad",
        "internal.first_run_done",
        "plaid.environment",
    ]
    assert other.get("backup.keep") == 5
    assert other.get("plaid.environment") == "sandbox"
    row = other._conn.execute(
        "SELECT value_json FROM settings WHERE key = 'future.setting'"
    ).fetchone()
    assert json.loads(row[0]) == {"from": "a newer version"}


def test_import_is_one_transaction(store: DbSettingsStore, conn: sqlite3.Connection) -> None:
    calls = {"n": 0}

    def failing_now() -> str:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("disk full")
        return NOW

    flaky = DbSettingsStore(conn, now=failing_now)
    with pytest.raises(RuntimeError):
        flaky.import_({"backup.keep": 2, "export.default_range_days": 30})
    assert _rows(conn) == {}
    assert not conn.in_transaction


def test_reads_the_encrypted_fixture_database(tmp_path: Path) -> None:
    conn = fixture_db.build(tmp_path / "f.sqlcipher", transactions=50)
    try:
        s = DbSettingsStore(conn)
        assert s.get("schedule.times") == ["00:00", "06:00", "12:00", "18:00"]
        assert s.get("internal.client_user_id") == "00000000-0000-4000-8000-000000000000"
        s.set("ai.http_port", 47900)
        assert s.get("ai.http_port") == 47900
    finally:
        conn.close()
