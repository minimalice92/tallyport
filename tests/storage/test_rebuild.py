# SPDX-License-Identifier: Apache-2.0
"""rebuild re-derives normalized columns from plaid_json without calling Plaid (N9)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tallyport.contracts.products import FieldMap, TableMap
from tallyport.contracts.storage import Rebuilder
from tallyport.storage.rebuild import RebuildError, SqlRebuilder
from tallyport.testing import fixture_db

# The fixture's transaction plaid_json carries these fields.
TXN = TableMap(
    "transactions",
    "$.added[*]",
    ("transaction_id",),
    (
        FieldMap("transaction_id", "$.transaction_id", "TEXT", required=True),
        FieldMap("name", "$.name", "TEXT"),
        FieldMap("merchant_name", "$.merchant_name", "TEXT"),
        FieldMap("amount_minor", "$.amount", "INTEGER", "decimal_to_minor"),
        FieldMap("category_primary", "$.personal_finance_category.primary", "TEXT"),
        FieldMap("category_detailed", "$.personal_finance_category.detailed", "TEXT"),
        FieldMap("payment_channel", "$.payment_channel", "TEXT"),
    ),
)


@pytest.fixture
def conn() -> Any:
    return fixture_db.build(None)


def snapshot(conn: Any) -> list[Any]:
    return conn.execute(
        "SELECT transaction_id, name, amount_minor, category_detailed, changed_run_id"
        " FROM transactions ORDER BY transaction_id"
    ).fetchall()


def test_rebuild_repairs_damaged_columns_from_raw_json(conn: Any) -> None:
    r = SqlRebuilder(conn, [TXN, TXN])
    assert isinstance(r, Rebuilder) and r.tables() == ["transactions"]
    # The fixture recategorized one row after its raw JSON was stored: rebuild restores it.
    first = r.rebuild()
    assert first == {"transactions": 1}
    good = snapshot(conn)
    conn.execute("UPDATE transactions SET amount_minor = amount_minor + 1, name = 'broken'")
    markers = conn.execute("SELECT COUNT(*) FROM resync_markers").fetchone()[0]
    n = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert r.rebuild(["transactions"]) == {"transactions": n}
    assert snapshot(conn) == good  # values restored, changed_run_id untouched
    assert conn.execute(
        "SELECT reason, account_key, run_id FROM resync_markers ORDER BY seq DESC LIMIT 1"
    ).fetchone() == ("rebuild", None, None)
    assert r.rebuild() == {"transactions": 0}
    assert conn.execute("SELECT COUNT(*) FROM resync_markers").fetchone()[0] == markers + 1


def test_backup_runs_first(conn: Any, tmp_path: Path) -> None:
    calls: list[int] = []

    def backup() -> Path:
        calls.append(conn.execute("SELECT COUNT(*) FROM resync_markers").fetchone()[0])
        return tmp_path / "b"

    SqlRebuilder(conn, [TXN], backup=backup).rebuild()
    assert len(calls) == 1


def test_refuses_what_it_cannot_rebuild(conn: Any) -> None:
    r = SqlRebuilder(conn, [TXN])
    with pytest.raises(RebuildError, match="no field map"):
        r.rebuild(["balances"])
    other = TableMap("transactions", "$.x[*]", ("transaction_id",), TXN.fields[:1])
    with pytest.raises(RebuildError, match="disagree"):
        SqlRebuilder(conn, [TXN, other])
    no_raw = TableMap("sync_runs", "$.x[*]", ("run_id",), (FieldMap("run_id", "$.id", "INTEGER"),))
    with pytest.raises(RebuildError, match="plaid_json"):
        SqlRebuilder(conn, [no_raw]).rebuild()
    bad_col = TableMap(
        "transactions",
        "$.x[*]",
        ("transaction_id",),
        (FieldMap("transaction_id", "$.n", "TEXT"), FieldMap("nope", "$.n", "TEXT")),
    )
    with pytest.raises(RebuildError):
        SqlRebuilder(conn, [bad_col]).rebuild()
