# SPDX-License-Identifier: Apache-2.0
"""N9: rebuild re-derives what a sync wrote. For each module, the rows normalize()
builds from recorded responses go into the fixture database; lane A's SqlRebuilder,
given the module's own TableMaps, changes nothing, and restores every mapped column
after damage."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import pytest

from tallyport.contracts.products import ProductModule, TableMap
from tallyport.products import ACCOUNTS, REGISTRY
from tallyport.products.base import context_columns
from tallyport.storage.rebuild import SqlRebuilder
from tallyport.testing import fixture_db
from tests.products.helpers import item, recorded

USER = "user_good"
CASES: dict[str, tuple[ProductModule, tuple[str, ...]]] = {
    "accounts": (ACCOUNTS, ("04",)),
    "transactions": (REGISTRY[0], ("06",)),
    "liabilities": (REGISTRY[1], ("09",)),
    "investments": (REGISTRY[2], ("10", "11")),
    "recurring": (REGISTRY[3], ("08",)),
}


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    c = fixture_db.build(None, transactions=10)
    c.execute("PRAGMA foreign_keys = OFF")
    yield c
    c.close()


def _columns(conn: sqlite3.Connection, table: str) -> list[tuple[str, str, bool, Any]]:
    return [(r[1], r[2], bool(r[3]), r[4]) for r in conn.execute(f"PRAGMA table_info({table})")]


def _insert(conn: sqlite3.Connection, table: str, rows: Sequence[Mapping[str, Any]]) -> None:
    """Rows as the writer would store them; columns the writer fills get stand-ins."""
    conn.execute(f"DELETE FROM {table}")
    cols = _columns(conn, table)
    for n, row in enumerate(rows):
        full = dict(row)
        for name, type_, notnull, default in cols:
            if notnull and default is None and name not in full:
                full[name] = 1 if type_.upper() == "INTEGER" else f"writer-filled-{n}"
        names = ", ".join(full)
        marks = ", ".join("?" for _ in full)
        conn.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", list(full.values()))


def _snapshot(conn: sqlite3.Connection, table: str) -> list[tuple[Any, ...]]:
    return sorted(conn.execute(f"SELECT * FROM {table}").fetchall(), key=repr)


def _maps_by_table(tables: Sequence[TableMap]) -> dict[str, TableMap]:
    return {t.table: t for t in tables}


@pytest.mark.parametrize("name", sorted(CASES))
def test_rebuild_rederives_every_mapped_column(conn: sqlite3.Connection, name: str) -> None:
    module, prefixes = CASES[name]
    batch = module.normalize(item(), [recorded(USER, p) for p in prefixes])
    rebuilder = SqlRebuilder(conn, module.tables)  # check_map passes for every map
    maps = _maps_by_table(module.tables)
    tables = [t for t, rows in batch.rows.items() if rows]
    assert tables, name
    for table in tables:
        assert table in maps
        _insert(conn, table, batch.rows[table])
    before = {t: _snapshot(conn, t) for t in tables}
    assert rebuilder.rebuild(tables) == dict.fromkeys(tables, 0)  # nothing to repair
    # Damage every mapped column that may be null; rebuild restores them exactly.
    for table in tables:
        nullable = {c for c, _, notnull, _ in _columns(conn, table) if not notnull}
        damaged = [f.column for f in maps[table].fields if f.column in nullable]
        assert damaged, table
        sets = ", ".join(f"{c} = NULL" for c in damaged)
        conn.execute(f"UPDATE {table} SET {sets}")
    counts = rebuilder.rebuild(tables)
    assert all(counts[t] > 0 for t in tables)
    assert {t: _snapshot(conn, t) for t in tables} == before


def test_context_columns_are_stored_columns_and_never_mapped(conn: sqlite3.Connection) -> None:
    for module, _ in CASES.values():
        for tmap in module.tables:
            stored = {c for c, *_ in _columns(conn, tmap.table)}
            ctx = set(context_columns(tmap.table))
            assert ctx <= stored, tmap.table
            assert not ctx & {f.column for f in tmap.fields}, tmap.table
            assert all(not f.path.startswith("@") for f in tmap.fields), tmap.table


def test_loan_kind_comes_from_keys_and_maps_must_agree() -> None:
    from tallyport.contracts.products import FieldMap
    from tallyport.products.base import table_map
    from tallyport.products.liabilities import loan_source
    from tallyport.storage.fieldmaps import FieldMapError, map_row

    assert loan_source({"interest_rate_percentage": None}) == "student"
    assert loan_source({"next_monthly_payment": None, "maturity_date": "x"}) == "mortgage"
    assert loan_source({"next_payment_amount": "1", "maturity_date": "x"}) == "loan"
    loan_fields = REGISTRY[1].tables[1].fields
    row = {"currency": "USD", "currency_exponent": 2}
    student = {
        "account_id": "a",
        "interest_rate_percentage": "5.25",
        "minimum_payment_amount": "25.5",
        "expected_payoff_date": "2032-01-01",
    }
    out = map_row(loan_fields, student, row)
    assert (out["interest_rate_percent"], out["next_payment_amount_minor"]) == ("5.25", 2550)
    assert out["payoff_date"] == "2032-01-01"
    mortgage = {
        "account_id": "a",
        "interest_rate": {"percentage": "3.99"},
        "next_monthly_payment": "1000",
        "maturity_date": "2045-07-01",
    }
    out = map_row(loan_fields, mortgage, row)
    assert (out["interest_rate_percent"], out["next_payment_amount_minor"]) == ("3.99", 100000)
    assert out["payoff_date"] == "2045-07-01"
    f = (FieldMap("k", "$.k", "TEXT", "text"),)
    with pytest.raises(FieldMapError):
        table_map("accounts", "$.x[*]", ("k",), f, ("other",))  # context disagrees
    with pytest.raises(FieldMapError):
        table_map("zz_test", "$.x[*]", ("k",), f, ("k",))  # mapped and context
