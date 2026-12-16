# SPDX-License-Identifier: Apache-2.0
"""Migration 1 and its catalog: every table, view and column described (rule 8),
money stored exactly (rule 11), views keyed by account_key (rule 25)."""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from tallyport.contracts.storage import PLAID_TABLES, USER_TABLES
from tallyport.storage import migrations
from tallyport.storage.cipher import open_plain_for_tests
from tallyport.storage.migrations import m0001_initial


@pytest.fixture
def db() -> Any:
    conn = open_plain_for_tests()
    assert migrations.apply_pending(conn, "0.0.0") == [m.VERSION for m in migrations.MIGRATIONS]
    return conn


def objects(conn: Any, kind: str) -> list[str]:
    return [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = ? AND name NOT LIKE 'sqlite_%'", (kind,)
        )
    ]


def test_every_object_and_column_is_in_the_catalog(db: Any) -> None:
    catalog = {(o, c) for o, c in db.execute("SELECT object, column_name FROM catalog")}
    for name in objects(db, "table") + objects(db, "view"):
        assert (name, "") in catalog, name
        for col in db.execute(f"PRAGMA table_info({name})"):
            assert (name, col[1]) in catalog, f"{name}.{col[1]}"
    live = set(objects(db, "table") + objects(db, "view"))
    described = {o for o, c in catalog if c == ""}
    reserved = {r[0] for r in db.execute("SELECT object FROM catalog WHERE kind = 'reserved'")}
    assert described - reserved == live


def test_catalog_descriptions_are_filled(db: Any) -> None:
    assert (
        db.execute("SELECT COUNT(*) FROM catalog WHERE trim(description) = ''").fetchone()[0] == 0
    )


def test_tables_are_strict_and_money_is_never_real(db: Any) -> None:
    for name in objects(db, "table"):
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name = ?", (name,)).fetchone()[0]
        assert sql.rstrip().endswith("STRICT"), name
        cols = {c[1]: c[2] for c in db.execute(f"PRAGMA table_info({name})")}
        assert "REAL" not in cols.values(), name
        if any(c.endswith("_minor") for c in cols):
            assert {"currency", "currency_exponent"} <= set(cols), name


def test_contract_table_sets_exist(db: Any) -> None:
    assert set(objects(db, "table")) >= (PLAID_TABLES | USER_TABLES)


def test_plaid_rows_keep_raw_json_and_api_version(db: Any) -> None:
    for name in PLAID_TABLES - {"item_products", "recurring_stream_history"}:
        cols = {c[1] for c in db.execute(f"PRAGMA table_info({name})")}
        assert {"plaid_json", "plaid_api_version"} <= cols, name


def test_views_have_source_and_no_plaid_account_id(db: Any) -> None:
    for name in objects(db, "view"):
        cols = [c[1] for c in db.execute(f"PRAGMA table_info({name})")]
        assert "source" in cols, name
        assert "account_id" not in cols, name
        for c in cols:
            if c.endswith("_minor"):
                assert c.removesuffix("_minor") in cols, f"{name}.{c} lacks exact text"


def test_view_columns_match_declared_catalog(db: Any) -> None:
    for view in m0001_initial.SCHEMA.views:
        actual = [c[1] for c in db.execute(f"PRAGMA table_info({view.name})")]
        assert actual == [c.name for c in view.cols], view.name


def test_money_text_sql_is_exact(db: Any) -> None:
    from tallyport.storage.migrations.schema_dsl import money_text

    cases = [
        (1234, 2, "12.34"),
        (-5, 2, "-0.05"),
        (0, 2, "0.00"),
        (700, 0, "700"),
        (-100000001, 8, "-1.00000001"),
        (99, 3, "0.099"),
    ]
    for minor, exp, text in cases:
        got = db.execute(f"SELECT {money_text(str(minor), str(exp))}").fetchone()[0]
        assert got == text, (minor, exp)
    assert db.execute(f"SELECT {money_text('NULL', '2')}").fetchone()[0] is None


def test_apply_is_idempotent_and_refuses_newer_schema(db: Any) -> None:
    assert migrations.apply_pending(db, "0.0.0") == []
    assert migrations.current_version(db) == migrations.LATEST
    db.execute("INSERT INTO schema_version VALUES (999, 'future', 'x', 'x')")
    with pytest.raises(RuntimeError):
        migrations.apply_pending(db, "0.0.0")


def test_failed_migration_rolls_back_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = open_plain_for_tests()
    good = m0001_initial.statements()
    monkeypatch.setattr(m0001_initial, "statements", lambda: [*good, "NOT SQL"])
    with pytest.raises(sqlite3.Error):
        migrations.apply_pending(conn, "0.0.0")
    assert migrations.current_version(conn) == 0
    assert objects(conn, "table") == []
