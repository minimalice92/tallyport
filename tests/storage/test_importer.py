# SPDX-License-Identifier: Apache-2.0
"""One-time import from upstream plaid-sync's INI and plain database (F18), built
from recorded Sandbox responses stored the way upstream stored them."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import identity
from tallyport.contracts.products import FieldMap, TableMap
from tallyport.contracts.provider import RawResponse
from tallyport.storage import migrations
from tallyport.storage.cipher import open_plain_for_tests
from tallyport.storage.importer import (
    UpstreamImportError,
    import_upstream,
    leftovers,
    read_config,
    secure_delete,
)
from tallyport.storage.writer import DbSyncWriter
from tallyport.testing.fakes import MemorySecretStore

REC = Path(__file__).resolve().parents[1] / "fixtures" / "recorded" / "user_good"
TOKEN = "access-sandbox-00000000-0000-0000-0000-000000000001"  # synthetic
IDENT = identity()


def rec(name: str) -> Any:
    return json.loads(next(REC.glob(f"*_{name}.json")).read_text(encoding="utf-8"))


def F(col: str, path: str, typ: str = "TEXT", conv: str = "identity", **kw: Any) -> FieldMap:
    return FieldMap(col, path, typ, conv, **kw)


CUR = (
    F("currency", "$", conv="currency"),
    F("currency_exponent", "$", "INTEGER", "currency_exponent"),
)
BCUR = (
    F("currency", "$.balances", conv="currency"),
    F("currency_exponent", "$.balances", "INTEGER", "currency_exponent"),
)
MAPS = {
    "accounts": TableMap(
        "accounts",
        "$.accounts[*]",
        ("account_id",),
        (
            F("account_id", "$.account_id", required=True),
            F("name", "$.name"),
            F("official_name", "$.official_name"),
            F("mask", "$.mask"),
            F("type", "$.type"),
            F("subtype", "$.subtype"),
        ),
    ),
    "balances": TableMap(
        "balances",
        "$.accounts[*]",
        ("account_id",),
        (
            F("account_id", "$.account_id"),
            *BCUR,
            F("current_minor", "$.balances.current", "INTEGER", "decimal_to_minor"),
            F("available_minor", "$.balances.available", "INTEGER", "decimal_to_minor"),
            F("limit_minor", "$.balances.limit", "INTEGER", "decimal_to_minor"),
        ),
    ),
    "transactions": TableMap(
        "transactions",
        "$.added[*]",
        ("transaction_id",),
        (
            F("transaction_id", "$.transaction_id"),
            F("account_id", "$.account_id"),
            F("date", "$.date"),
            F("name", "$.name"),
            F("merchant_name", "$.merchant_name"),
            *CUR,
            F("amount_minor", "$.amount", "INTEGER", "decimal_to_minor"),
            F("pending", "$.pending", "INTEGER", "bool_to_int"),
        ),
    ),
    "securities": TableMap(
        "securities",
        "$.securities[*]",
        ("security_id",),
        (F("security_id", "$.security_id"), F("name", "$.name"), F("type", "$.type")),
    ),
    "investment_holdings": TableMap(
        "investment_holdings",
        "$.holdings[*]",
        ("account_id", "security_id"),
        (
            F("account_id", "$.account_id"),
            F("security_id", "$.security_id"),
            F("quantity", "$.quantity", conv="decimal_text"),
            *CUR,
            F("institution_value_minor", "$.institution_value", "INTEGER", "decimal_to_minor"),
        ),
    ),
    "investment_transactions": TableMap(
        "investment_transactions",
        "$.investment_transactions[*]",
        ("investment_transaction_id",),
        (
            F("investment_transaction_id", "$.investment_transaction_id"),
            F("account_id", "$.account_id"),
            F("security_id", "$.security_id"),
            F("date", "$.date"),
            F("name", "$.name"),
            F("type", "$.type"),
            *CUR,
            F("amount_minor", "$.amount", "INTEGER", "decimal_to_minor"),
        ),
    ),
}
ITEM_GET = rec("item_get")
ITEM_ID = ITEM_GET["item"]["item_id"]


def upstream(tmp: Path, *, environment: str = "sandbox", accounts: str = "") -> Path:
    db = tmp / "transactions.db"
    c = sqlite3.connect(db)
    c.executescript(
        """
        create table transactions (account_id, transaction_id, created, updated, archived,
          plaid_json);
        create table balances (date, item_id, account_id, account_type, balance_current,
          balance_available, balance_limit, currency_code, updated, plaid_json);
        create table items (item_id, institution_id, consent_expiration, last_failed_update,
          last_successful_update, updated, plaid_json, cursor);
        create table investment_transactions (account_id, investment_transaction_id, security_id,
          created, updated, archived, plaid_json);
        create table securities (security_id, ticker_symbol, name, security_type, currency_code,
          updated, plaid_json);
        create table holdings (date, account_id, security_id, quantity, cost_basis,
          institution_price, institution_value, currency_code, updated, plaid_json);
        """
    )
    for a in rec("accounts_get")["accounts"]:
        for day in ("2026-12-01", "2026-12-02"):
            c.execute(
                "insert into balances (date, item_id, account_id, updated, plaid_json)"
                " values (?,?,?,?,?)",
                (day, ITEM_ID, a["account_id"], day + "T06:00:00Z", json.dumps(a)),
            )
    added = json.loads(sorted(REC.glob("*_transactions_sync.json"))[1].read_text())["added"]
    for i, t in enumerate(added):
        c.execute(
            "insert into transactions values (?,?,?,?,?,?)",
            (
                t["account_id"],
                t["transaction_id"],
                "x",
                "x",
                "2026-12-03T00:00:00Z" if i == 0 else None,
                json.dumps(t),
            ),
        )
    c.execute("insert into transactions values ('acc-never-fetched','orphan','x','x',null,'{}')")
    h = rec("investments_holdings_get")
    for x in h["holdings"]:
        c.execute(
            "insert into holdings (date, account_id, security_id, plaid_json) values (?,?,?,?)",
            ("2026-12-02", x["account_id"], x["security_id"], json.dumps(x)),
        )
    inv = rec("investments_transactions_get")
    for x in inv["investment_transactions"][:20]:
        c.execute(
            "insert into investment_transactions (account_id, investment_transaction_id,"
            " security_id, archived, plaid_json) values (?,?,?,?,?)",
            (
                x["account_id"],
                x["investment_transaction_id"],
                x["security_id"],
                None,
                json.dumps(x),
            ),
        )
    for x in {s["security_id"]: s for s in h["securities"] + inv["securities"]}.values():
        c.execute(
            "insert into securities (security_id, plaid_json) values (?,?)",
            (x["security_id"], json.dumps(x)),
        )
    c.commit()
    c.close()
    ini = tmp / "plaid-sync.ini"
    ini.write_text(
        "[PLAID]\nclient_id = cid-synthetic\nsecret = sec-synthetic\n"
        f"environment = {environment}\n\n"
        f"[plaid-sync]\ndbfile = transactions.db\n\n"
        f"[My Bank]\naccess_token = {TOKEN}\n" + (f"accounts = {accounts}\n" if accounts else ""),
        encoding="utf-8",
    )
    (tmp / "plaid-sync.ini.1700000000.bkp").write_text("[PLAID]\n", encoding="utf-8")
    return ini


def resolver(token: str) -> RawResponse:
    assert token == TOKEN
    text = json.dumps(ITEM_GET)
    return RawResponse("/item/get", text, json.loads(text), "req", 200, 5)


def new_writer() -> DbSyncWriter:
    conn = open_plain_for_tests()
    migrations.apply_pending(conn, "test")
    return DbSyncWriter(conn)


def test_import_moves_secrets_and_data(tmp_path: Path) -> None:
    ini = upstream(tmp_path, accounts="0000, 1111")
    store = MemorySecretStore()
    w = new_writer()
    res = import_upstream(ini, w, store, resolver, MAPS, app_version="1.0")
    assert store.values[IDENT.cred_client_id] == "cid-synthetic"
    assert store.values[IDENT.cred_secret("sandbox")] == "sec-synthetic"
    assert store.values[IDENT.cred_item(ITEM_ID)] == TOKEN
    assert res.item_ids == [ITEM_ID]
    assert "unattributed_transactions:1" in res.warnings
    assert [p.name for p in res.leftovers] == [
        "plaid-sync.ini",
        "plaid-sync.ini.1700000000.bkp",
        "transactions.db",
    ]
    assert "sec-synthetic" not in repr(read_config(ini))
    c = w.conn
    run = c.execute("SELECT run_id, trigger, result FROM sync_runs").fetchone()
    assert run[1:] == ("migration", "ok") and res.run_id == run[0]
    assert c.execute("SELECT institution_name, plaid_env, cursor FROM items").fetchone() == (
        "First Platypus Bank",
        "sandbox",
        None,  # the first sync re-reads history with Tallyport's request settings
    )
    n_acc = len(rec("accounts_get")["accounts"])
    assert c.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == n_acc
    assert c.execute("SELECT COUNT(*) FROM balances").fetchone()[0] == 2 * 2  # included only
    included = dict(
        c.execute(
            "SELECT a.mask, k.included FROM accounts a JOIN account_keys k USING (account_key)"
        )
    )
    assert included["0000"] == 1 and included["1111"] == 1 and included["2222"] == 0
    assert (
        c.execute("SELECT COUNT(*) FROM transactions WHERE removed_at IS NOT NULL").fetchone()[0]
        == 1
    )
    # Rows of accounts outside upstream's filter are never written (F12).
    assert c.execute("SELECT COUNT(*) FROM investment_holdings").fetchone()[0] == 0
    kept = c.execute(
        "SELECT COUNT(*) FROM transactions t JOIN accounts a USING (account_id)"
        " WHERE a.mask NOT IN ('0000', '1111')"
    ).fetchone()[0]
    assert kept == 0
    assert TOKEN not in " ".join(r[0] for r in c.execute("SELECT plaid_json FROM items"))
    # Exact money from the stored text, never via float.
    t = c.execute("SELECT amount_minor, plaid_json FROM transactions LIMIT 1").fetchone()
    assert isinstance(t[0], int)
    # Running it again changes nothing and keeps stored credentials.
    import_upstream(ini, w, store, resolver, MAPS, app_version="1.0")
    assert c.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == n_acc


def test_existing_credentials_are_kept_and_reported(tmp_path: Path) -> None:
    ini = upstream(tmp_path, environment="development")
    store = MemorySecretStore({IDENT.cred_client_id: "other"})
    res = import_upstream(ini, new_writer(), store, resolver, {}, app_version="1.0")
    assert store.values[IDENT.cred_client_id] == "other"
    assert f"credential_kept:{IDENT.cred_client_id}" in res.warnings
    assert "environment_not_imported:development" in res.warnings
    assert not any(k.startswith(IDENT.app_id + "/secret/") for k in store.values)
    assert "no_field_map:transactions" in res.warnings
    assert all("other" not in w and "sec-synthetic" not in w for w in res.warnings)


def test_import_without_filter_keeps_investments(tmp_path: Path) -> None:
    ini = upstream(tmp_path)
    w = new_writer()
    import_upstream(ini, w, MemorySecretStore(), resolver, MAPS, app_version="1.0")
    c = w.conn
    assert c.execute("SELECT COUNT(*) FROM investment_transactions").fetchone()[0] == 20
    assert c.execute("SELECT COUNT(*) FROM v_holdings_latest").fetchone()[0] > 0
    assert c.execute("SELECT COUNT(*) FROM account_keys WHERE included = 0").fetchone()[0] == 0
    n_acc = len(rec("accounts_get")["accounts"])
    assert c.execute("SELECT COUNT(*) FROM balances").fetchone()[0] == 2 * n_acc


def test_bad_inputs(tmp_path: Path) -> None:
    with pytest.raises(UpstreamImportError):
        read_config(tmp_path / "missing.ini")
    ini = tmp_path / "a.ini"
    ini.write_text("[PLAID]\nclient_id = x\n", encoding="utf-8")
    with pytest.raises(UpstreamImportError, match="no database"):
        import_upstream(ini, new_writer(), MemorySecretStore(), resolver, MAPS, app_version="1")
    ini.write_text("[plaid-sync]\ndbfile = nope.db\n[B]\naccess_token = t\n", encoding="utf-8")
    with pytest.raises(UpstreamImportError, match="doesn't exist"):
        import_upstream(ini, new_writer(), MemorySecretStore(), resolver, MAPS, app_version="1")
    sub = tmp_path / "x"
    sub.mkdir()
    ini = upstream(sub)

    def no_item(token: str) -> RawResponse:
        return RawResponse("/item/get", "{}", {}, None, 200, 1)

    store = MemorySecretStore()
    with pytest.raises(UpstreamImportError, match="no item_id"):
        import_upstream(ini, new_writer(), store, no_item, MAPS, app_version="1")
    assert store.values == {}  # nothing stored before every login resolved


def test_leftovers_and_secure_delete(tmp_path: Path) -> None:
    ini = tmp_path / "c.ini"
    assert leftovers(ini) == []
    f = tmp_path / "secret.bkp"
    f.write_bytes(b"access-sandbox-abc" * 100000)
    secure_delete(f)
    assert not f.exists()


def test_worker_entry_point_with_secure_delete(tmp_path: Path) -> None:
    from tallyport.storage.importer import run_import_command

    ini = upstream(tmp_path)
    moved = tmp_path / "elsewhere.db"
    (tmp_path / "transactions.db").rename(moved)
    conn = open_plain_for_tests()
    migrations.apply_pending(conn, "test")
    res = run_import_command(
        ini,
        conn,
        MemorySecretStore(),
        resolver,
        MAPS,
        app_version="1.0",
        upstream_db=moved,
        delete_leftovers=True,
    )
    assert res.item_ids == [ITEM_ID] and res.leftovers == []
    assert not ini.exists() and not (tmp_path / "plaid-sync.ini.1700000000.bkp").exists()
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] > 0


def test_secure_delete_failure_is_reported(tmp_path: Path, monkeypatch: Any) -> None:
    from tallyport.storage import importer

    def fail(path: Path) -> None:
        raise PermissionError("locked")

    monkeypatch.setattr(importer, "secure_delete", fail)
    ini = upstream(tmp_path)
    conn = open_plain_for_tests()
    migrations.apply_pending(conn, "test")
    res = importer.run_import_command(
        ini, conn, MemorySecretStore(), resolver, MAPS, app_version="1.0", delete_leftovers=True
    )
    assert "not_deleted:plaid-sync.ini" in res.warnings and len(res.leftovers) == 3
