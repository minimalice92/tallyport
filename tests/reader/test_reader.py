# SPDX-License-Identifier: Apache-2.0
"""The read-only reader and the query/describe commands on the encrypted fixture (F19, F20)."""

from __future__ import annotations

import datetime as dt
import io
import json
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import identity
from tallyport.contracts.services import Reader
from tallyport.reader import NotAllowed, QueryTimeout, ReaderError, SqlReader, cli, open_reader
from tallyport.secrets.dbkey import DatabaseKeyMissing
from tallyport.testing import fixture_db
from tallyport.testing.fakes import MemorySecretStore


@pytest.fixture(scope="module")
def db_path(tmp_path_factory: Any) -> Path:
    path = tmp_path_factory.mktemp("reader") / "fixture.sqlcipher"
    fixture_db.build(path).close()
    return path


def store() -> MemorySecretStore:
    return MemorySecretStore({identity().cred_db_key: fixture_db.FIXTURE_KEY.hex()})


@pytest.fixture
def reader(db_path: Path) -> Any:
    r = open_reader(store(), path=db_path)
    yield r
    r.close()


def test_reads_views_without_handling_the_key(reader: SqlReader) -> None:
    assert isinstance(reader, Reader)
    rows = list(
        reader.query(
            "SELECT currency, SUM(amount_minor) AS total FROM v_spending GROUP BY currency"
            " ORDER BY currency"
        )
    )
    assert [r["currency"] for r in rows] == ["CAD", "USD"]
    assert all(isinstance(r["total"], int) and r["total"] > 0 for r in rows)
    one = list(reader.query("SELECT * FROM v_spending LIMIT 5", max_rows=2))
    assert len(one) == 2 and "account_key" in one[0]
    named = list(
        reader.query("SELECT COUNT(*) AS n FROM v_accounts WHERE type = :t", {"t": "loan"})
    )
    assert named == [{"n": 1}]
    cte = "WITH x AS (SELECT account_key FROM v_accounts) SELECT COUNT(*) AS n FROM x"
    assert next(iter(reader.query(cte)))["n"] > 0


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT plaid_json FROM transactions LIMIT 1",
        "SELECT name FROM sqlite_master",
        "SELECT v.amount, t.plaid_json FROM v_spending v"
        " JOIN transactions t USING (transaction_id)",
        "PRAGMA table_info(transactions)",
        "DELETE FROM settings",
        "INSERT INTO resync_markers (created_at, reason) VALUES ('x', 'y')",
        "ATTACH DATABASE 'x.db' AS x",
        "SELECT load_extension('x')",
    ],
)
def test_refuses_tables_pragmas_and_writes(reader: SqlReader, sql: str) -> None:
    with pytest.raises(ReaderError):
        list(reader.query(sql))


def test_table_access_when_not_views_only(db_path: Path) -> None:
    r = open_reader(store(), path=db_path, views_only=False)
    assert next(iter(r.query("SELECT COUNT(*) AS n FROM items")))["n"] == 4
    with pytest.raises(ReaderError):  # still read-only
        list(r.query("DELETE FROM settings"))
    r.close()


def test_timeout_interrupts(reader: SqlReader) -> None:
    slow = (
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n)"
        " SELECT COUNT(*) FROM n, v_accounts"
    )
    with pytest.raises(QueryTimeout):
        list(reader.query(slow, timeout_s=0.05))
    assert list(reader.query("SELECT 1 AS one")) == [{"one": 1}]  # handler removed


def test_not_allowed_is_distinguished(reader: SqlReader) -> None:
    with pytest.raises(NotAllowed):
        list(reader.query("SELECT plaid_json FROM transactions"))
    with pytest.raises(ReaderError, match="query failed"):
        list(reader.query("SELECT nope FROM v_accounts"))


def test_views_describe_and_data_age(reader: SqlReader) -> None:
    views = reader.views()
    assert "v_spending" in views and all(v.startswith("v_") for v in views)
    entries = reader.describe("v_spending")
    assert entries[0]["kind"] == "view" and entries[0]["column_name"] == ""
    assert {e["column_name"] for e in entries[1:]} >= {"amount_minor", "amount", "currency"}
    assert reader.describe("nope") == []
    as_of = reader.data_as_of()
    assert as_of is not None and as_of.tzinfo is not None
    assert as_of.date() <= fixture_db.DEFAULT_TODAY


def test_data_age_empty_and_missing_key(tmp_path: Path) -> None:
    from tallyport.storage import migrations
    from tallyport.storage.cipher import open_encrypted

    path = tmp_path / "empty.sqlcipher"
    conn = open_encrypted(path, fixture_db.FIXTURE_KEY)
    migrations.apply_pending(conn, "test")
    conn.close()
    r = open_reader(store(), path=path)
    assert r.data_as_of() is None
    r.close()
    with pytest.raises(DatabaseKeyMissing):
        open_reader(MemorySecretStore(), path=path)


def run_cli(db_path: Path, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), lambda: open_reader(store(), path=db_path), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_query_command_formats(db_path: Path) -> None:
    sql = "SELECT account_key, account_nickname, mask FROM v_accounts ORDER BY account_key"
    code, out, _ = run_cli(db_path, "query", sql)
    lines = out.splitlines()
    assert code == 0 and lines[0] == "account_key\taccount_nickname\tmask"
    assert "acct_family0001\tHousehold\t4444" in lines
    code, out, _ = run_cli(db_path, "query", sql, "--format", "csv", "--max-rows", "1")
    assert out.splitlines()[0] == "account_key,account_nickname,mask" and len(out.splitlines()) == 2
    code, out, _ = run_cli(db_path, "query", sql, "--format", "json")
    assert json.loads(out)[0].keys() == {"account_key", "account_nickname", "mask"}
    code, out, err = run_cli(db_path, "query", "SELECT plaid_json FROM transactions")
    assert code == cli.EXIT_QUERY and out == "" and "views" in err
    assert run_cli(db_path, "query", "SELECT 1", "--max-rows", "0")[0] == cli.EXIT_USAGE
    assert run_cli(db_path, "bogus")[0] == cli.EXIT_USAGE
    assert run_cli(db_path, "--help")[0] == cli.EXIT_OK


def test_describe_and_views_commands(db_path: Path) -> None:
    code, out, _ = run_cli(db_path, "views")
    assert code == 0 and "v_transactions" in out.splitlines()
    code, out, _ = run_cli(db_path, "describe")
    assert out.splitlines()[0] == "view\tdescription" and "v_spending\t" in out
    code, out, _ = run_cli(db_path, "describe", "v_spending")
    assert code == 0 and "amount_minor\tINTEGER" in out
    code, _, err = run_cli(db_path, "describe", "v_nope")
    assert code == cli.EXIT_QUERY and "v_nope" in err


def test_cli_without_key_says_open_the_app(db_path: Path) -> None:
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(
        ["views"], lambda: open_reader(MemorySecretStore(), path=db_path), out=out, err=err
    )
    assert code == cli.EXIT_NEEDS_APP and "open the app" in err.getvalue()
    assert fixture_db.FIXTURE_KEY.hex() not in err.getvalue()


def test_write_rows_cells() -> None:
    out = io.StringIO()
    cli.write_rows([{"a": None, "b": b"\x01", "c": "x\ty\nz"}], "tsv", out)
    assert out.getvalue() == "a\tb\tc\n\t01\tx y z\n"
    out = io.StringIO()
    from decimal import Decimal

    cli.write_rows([{"a": Decimal("1.10"), "b": b"\x02"}], "json", out)
    assert json.loads(out.getvalue()) == [{"a": "1.10", "b": "02"}]
    out = io.StringIO()
    cli.write_rows([], "tsv", out)
    assert out.getvalue() == ""
    with pytest.raises(TypeError):
        cli._json_default(dt.date(2026, 1, 1))


@pytest.mark.parametrize(
    "sql",
    [
        "WITH x AS (SELECT * FROM accounts) SELECT * FROM x",
        "WITH x AS (SELECT key, value FROM settings) SELECT * FROM x",
        "WITH x AS (SELECT * FROM accounts), y AS (SELECT * FROM x) SELECT * FROM y",
        "WITH y AS (WITH x AS (SELECT name FROM accounts) SELECT * FROM x) SELECT * FROM y",
        "WITH x AS (SELECT account_key FROM v_accounts UNION SELECT account_key FROM accounts)"
        " SELECT * FROM x",
        "SELECT * FROM (SELECT name FROM accounts)",
        "SELECT account_key FROM v_accounts UNION SELECT account_key FROM accounts",
        "SELECT * FROM v_accounts WHERE account_key IN (SELECT account_key FROM account_keys)",
        "WITH x AS (SELECT * FROM sqlite_master) SELECT * FROM x",
        "SELECT count(*) FROM sqlite_master",
        # a CTE named like a view's own CTE can't borrow the view's permission
        "WITH h AS (SELECT * FROM items) SELECT * FROM h",
        'WITH "acct" AS (SELECT * FROM accounts) SELECT * FROM "acct"',
    ],
)
def test_ctes_and_subqueries_cannot_reach_tables(reader: SqlReader, sql: str) -> None:
    with pytest.raises(NotAllowed):
        list(reader.query(sql))


@pytest.mark.parametrize(
    "sql",
    [
        "WITH x AS (SELECT * FROM v_accounts) SELECT COUNT(*) AS n FROM x",
        "WITH x AS (SELECT * FROM v_accounts), y AS (SELECT * FROM x) SELECT COUNT(*) AS n FROM y",
        "WITH y AS (WITH x AS (SELECT * FROM v_status) SELECT * FROM x)"
        " SELECT COUNT(*) AS n FROM y",
        "WITH x AS (SELECT s.scope FROM v_status s JOIN v_accounts a ON 1)"
        " SELECT COUNT(*) AS n FROM x",
        "WITH RECURSIVE r(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM r"
        " WHERE i < (SELECT COUNT(*) FROM v_accounts)) SELECT COUNT(*) AS n FROM r",
        "SELECT COUNT(*) AS n FROM (SELECT * FROM v_spending UNION ALL SELECT * FROM v_spending)",
        "SELECT 'h' AS n -- a comment naming h is fine",
    ],
)
def test_ctes_over_views_are_allowed(reader: SqlReader, sql: str) -> None:
    rows = list(reader.query(sql))
    assert len(rows) == 1 and rows[0]["n"] is not None
