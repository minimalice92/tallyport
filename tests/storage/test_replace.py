# SPDX-License-Identifier: Apache-2.0
"""Replace a connection on the fixture database (F38): one continuous history per
account, keys, nicknames and overrides kept, the old connection archived."""

from __future__ import annotations

from typing import Any

import pytest

from tallyport.contracts.products import NormalizedBatch
from tallyport.contracts.storage import ItemUpdate
from tallyport.contracts.worker import AccountMatch
from tallyport.storage.replace import ReplaceError, apply_replace, cutover_date
from tallyport.storage.writer import DbSyncWriter
from tallyport.testing import fixture_db

NEW = "item_tartan_new"
ITEM = {
    "provider": "direct",
    "plaid_env": "sandbox",
    "institution_name": "Tartan Bank",
    "status": "active",
    "plaid_json": "{}",
}


def one(conn: Any, sql: str, *args: Any) -> Any:
    return conn.execute(sql, args).fetchone()


def new_txn(tid: str, date: str, amount: int, merchant: str | None, name: str) -> dict[str, Any]:
    return {
        "transaction_id": tid,
        "account_id": "fam_new",
        "date": date,
        "name": name,
        "merchant_name": merchant,
        "amount_minor": amount,
        "currency": "USD",
        "currency_exponent": 2,
        "pending": 0,
        "plaid_json": "{}",
    }


def relink(w: DbSyncWriter, run: int, since: str) -> list[dict[str, Any]]:
    """Copies of the old Family account's transactions from `since` on, under new IDs."""
    rows = w.conn.execute(
        "SELECT transaction_id, date, amount_minor, merchant_name, name FROM transactions"
        " WHERE account_id = 'acc_fam' AND removed_at IS NULL AND pending = 0 AND date >= ?"
        " ORDER BY transaction_id",
        (since,),
    ).fetchall()
    return [new_txn("n" + t, d, a, m, n) for t, d, a, m, n in rows]


@pytest.fixture
def w() -> DbSyncWriter:
    keys = iter(f"acct_fresh{i:04d}" for i in range(100))
    return DbSyncWriter(fixture_db.build(None), key_factory=lambda: next(keys))


def link_new(w: DbSyncWriter, since: str) -> int:
    run = w.begin_run("link", "1.0")
    accounts = [
        {
            "account_id": "fam_new",
            "name": "Plaid Checking",
            "type": "depository",
            "subtype": "checking",
            "mask": "4444",
            "plaid_json": "{}",
        },
        {
            "account_id": "brand_new",
            "name": "Plaid Saving",
            "type": "depository",
            "subtype": "savings",
            "mask": "6666",
            "plaid_json": "{}",
        },
    ]
    b = NormalizedBatch(
        "transactions", [], rows={"accounts": accounts, "transactions": relink(w, run, since)}
    )
    w.commit_item(ItemUpdate(run, NEW, "fresh", batches=[b], item_fields=ITEM))
    return run


def test_replace_keeps_one_history_key_nickname_and_overrides(w: DbSyncWriter) -> None:
    conn = w.conn
    before = one(
        conn,
        "SELECT COUNT(*), SUM(amount_minor) FROM v_transactions"
        " WHERE account_key = 'acct_family0001'",
    )
    last = one(conn, "SELECT MAX(date) FROM transactions WHERE account_id = 'acc_fam'")[0]
    since = one(conn, "SELECT date(?, '-20 days')", last)[0]
    # The user re-categorized an old transaction in the overlap.
    tid, date = one(
        conn,
        "SELECT transaction_id, date FROM transactions WHERE account_id = 'acc_fam'"
        " AND date >= ? AND removed_at IS NULL AND pending = 0 ORDER BY date LIMIT 1",
        since,
    )
    conn.execute(
        "INSERT INTO category_overrides (transaction_id, category_primary, created_at)"
        " VALUES (?, 'ENTERTAINMENT', 'now')",
        (tid,),
    )
    run = link_new(w, since)
    # Before Replace the new connection is a separate account with a fresh key.
    assert (
        one(conn, "SELECT account_key FROM accounts WHERE account_id = 'fam_new'")[0]
        == "acct_fresh0000"
    )

    res = w.apply_replace(
        run,
        "item_tartan",
        NEW,
        [
            AccountMatch("acct_family0001", "fam_new"),
            AccountMatch("acct_mortgage01", None),
        ],
    )
    assert res.replaced_keys == ["acct_family0001"] and res.unmatched_keys == ["acct_mortgage01"]
    assert res.overrides_moved >= 1 and res.overrides_unmatched == 0  # the fixture has its own
    assert (cutover_date(conn, "fam_new") or "") >= since

    after = one(
        conn,
        "SELECT COUNT(*), SUM(amount_minor) FROM v_transactions"
        " WHERE account_key = 'acct_family0001'",
    )
    assert after == before  # no duplicates in the overlap, nothing lost
    assert (
        one(conn, "SELECT COUNT(*) FROM v_accounts WHERE account_key = 'acct_family0001'")[0] == 1
    )
    assert one(
        conn,
        "SELECT account_nickname, connection_id FROM v_accounts"
        " WHERE account_key = 'acct_family0001'",
    ) == ("Household", NEW)
    assert (
        one(conn, "SELECT COUNT(*) FROM account_keys WHERE account_key = 'acct_fresh0000'")[0] == 0
    )
    assert (
        one(conn, "SELECT account_key FROM accounts WHERE account_id = 'brand_new'")[0]
        == "acct_fresh0001"
    )
    moved = one(
        conn,
        "SELECT category_primary, category_source FROM v_transactions WHERE transaction_id = ?",
        "n" + tid,
    )
    assert moved == ("ENTERTAINMENT", "override")
    assert one(
        conn, "SELECT status, replaced_by_item_id FROM items WHERE item_id = 'item_tartan'"
    ) == ("archived", NEW)
    assert (
        one(conn, "SELECT health FROM v_status WHERE connection_id = 'item_tartan'")[0]
        == "archived"
    )
    assert one(
        conn, "SELECT reason, run_id FROM resync_markers WHERE account_key = 'acct_family0001'"
    ) == ("replace", run)
    # The mortgage stays on the old connection under its own key.
    assert (
        one(conn, "SELECT connection_id FROM v_accounts WHERE account_key = 'acct_mortgage01'")[0]
        == "item_tartan"
    )
    assert date >= since


def test_moving_cutover_writes_markers_and_carries_overrides(w: DbSyncWriter) -> None:
    conn = w.conn
    last = one(conn, "SELECT MAX(date) FROM transactions WHERE account_id = 'acc_fam'")[0]
    recent = one(conn, "SELECT date(?, '-10 days')", last)[0]
    older = one(conn, "SELECT date(?, '-90 days')", last)[0]
    tid = one(
        conn,
        "SELECT transaction_id FROM transactions WHERE account_id = 'acc_fam' AND date >= ?"
        " AND date < ? AND removed_at IS NULL AND pending = 0 ORDER BY date LIMIT 1",
        older,
        recent,
    )[0]
    conn.execute(
        "INSERT INTO category_overrides (transaction_id, category_primary, created_at)"
        " VALUES (?, 'TRAVEL', 'now')",
        (tid,),
    )
    run = link_new(w, recent)
    w.apply_replace(run, "item_tartan", NEW, [AccountMatch("acct_family0001", "fam_new")])
    assert (
        one(
            conn, "SELECT transaction_id FROM category_overrides WHERE category_primary = 'TRAVEL'"
        )[0]
        == tid
    )
    markers = one(conn, "SELECT COUNT(*) FROM resync_markers")[0]
    before = one(conn, "SELECT COUNT(*) FROM v_transactions WHERE account_key = 'acct_family0001'")[
        0
    ]

    # Plaid's historical update brings older history to the new connection.
    run2 = w.begin_run("schedule", "1.0")
    older_rows = [r for r in relink(w, run2, older) if r["date"] < recent]
    w.commit_item(
        ItemUpdate(
            run2,
            NEW,
            "fresh",
            batches=[NormalizedBatch("transactions", [], rows={"transactions": older_rows})],
        )
    )
    assert one(conn, "SELECT COUNT(*) FROM resync_markers")[0] == markers + 1
    assert one(conn, "SELECT reason, run_id FROM resync_markers ORDER BY seq DESC LIMIT 1") == (
        "replace",
        run2,
    )
    assert (
        one(
            conn, "SELECT transaction_id FROM category_overrides WHERE category_primary = 'TRAVEL'"
        )[0]
        == "n" + tid
    )
    assert (
        one(conn, "SELECT COUNT(*) FROM v_transactions WHERE account_key = 'acct_family0001'")[0]
        == before
    )
    # A commit that doesn't move the cutover writes no marker.
    w.commit_item(ItemUpdate(run2, NEW, "fresh"))
    assert one(conn, "SELECT COUNT(*) FROM resync_markers")[0] == markers + 1


def test_unmatched_override_is_reported_once(w: DbSyncWriter) -> None:
    conn = w.conn
    last = one(conn, "SELECT MAX(date) FROM transactions WHERE account_id = 'acc_fam'")[0]
    since = one(conn, "SELECT date(?, '-20 days')", last)[0]
    run = link_new(w, since)
    # An old transaction in the overlap the new connection doesn't have.
    conn.execute(
        "INSERT INTO transactions (transaction_id, account_id, date, name, amount_minor, currency,"
        " currency_exponent, pending, plaid_json, plaid_api_version, added_run_id, changed_run_id)"
        " VALUES ('lonely', 'acc_fam', ?, 'Gone', 999, 'USD', 2, 0, '{}', 'v', 1, 1)",
        (last,),
    )
    conn.execute(
        "INSERT INTO category_overrides (transaction_id, category_primary, created_at)"
        " VALUES ('lonely', 'TRAVEL', 'now')"
    )
    res = w.apply_replace(run, "item_tartan", NEW, [AccountMatch("acct_family0001", "fam_new")])
    assert res.overrides_unmatched == 1
    assert one(
        conn, "SELECT kind, account_key, args_json FROM notices WHERE kind = 'replace_unmatched'"
    ) == (
        "replace_unmatched",
        "acct_family0001",
        '{"count": 1}',
    )


@pytest.mark.parametrize(
    ("old", "new", "matches", "msg"),
    [
        ("item_tartan", "item_tartan", [], "itself"),
        ("item_tartan", "nope", [], "exist"),
        ("item_platypus_old", NEW, [], "archived"),
        ("item_tartan", NEW, [AccountMatch("acct_family0001", "fam_new")] * 2, "once"),
        ("item_tartan", NEW, [AccountMatch("acct_checking01", "fam_new")], "old connection"),
        ("item_tartan", NEW, [AccountMatch("acct_family0001", "acc_chk")], "new connection"),
    ],
)
def test_bad_matches_change_nothing(
    w: DbSyncWriter, old: str, new: str, matches: Any, msg: str
) -> None:
    last = one(w.conn, "SELECT MAX(date) FROM transactions WHERE account_id = 'acc_fam'")[0]
    run = link_new(w, last)
    with pytest.raises(ReplaceError, match=msg):
        w.apply_replace(run, old, new, matches)
    assert one(w.conn, "SELECT archived_at FROM items WHERE item_id = 'item_tartan'")[0] is None
    assert (
        one(w.conn, "SELECT account_key FROM accounts WHERE account_id = 'fam_new'")[0]
        == "acct_fresh0000"
    )


def test_a_new_account_takes_over_only_once(w: DbSyncWriter) -> None:
    last = one(w.conn, "SELECT MAX(date) FROM transactions WHERE account_id = 'acc_fam'")[0]
    run = link_new(w, last)
    # acc_chk already took over the archived Platypus checking account.
    with pytest.raises(ReplaceError, match="already took over"):
        w.apply_replace(run, NEW, "item_platypus", [AccountMatch("acct_fresh0001", "acc_chk")])


def test_replace_without_a_run_needs_one() -> None:
    conn = fixture_db.build(None)
    res = apply_replace(
        conn,
        "item_tartan",
        "item_platypus",
        [AccountMatch("acct_family0001", None)],
        run_id=None,
        now="now",
    )
    assert res.unmatched_keys == ["acct_family0001"]
