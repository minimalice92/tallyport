# SPDX-License-Identifier: Apache-2.0
"""The single writer: one transaction per bank update, change tracking, tombstones,
windows, accounts and keys, exclusion, recurring history, failures (rule 21, F21)."""

from __future__ import annotations

import datetime as dt
import itertools
from decimal import Decimal
from typing import Any

import pytest

from tallyport.contracts.products import NormalizedBatch, WindowReplace
from tallyport.contracts.provider import RawResponse
from tallyport.contracts.storage import ItemUpdate, SyncWriter
from tallyport.storage import migrations
from tallyport.storage.cipher import open_plain_for_tests
from tallyport.storage.writer import DbSyncWriter, ThreadedSyncWriter, WriterError

ITEM = {
    "provider": "fake",
    "plaid_env": "sandbox",
    "institution_name": "First Platypus Bank",
    "status": "active",
    "plaid_json": "{}",
}


def make_db() -> Any:
    conn = open_plain_for_tests()
    migrations.apply_pending(conn, "test")
    return conn


def clock() -> Any:
    times = (f"2026-12-0{i}T06:00:00Z" for i in itertools.count(1))
    return lambda: next(times)


@pytest.fixture
def w() -> DbSyncWriter:
    keys = (f"acct_test{i:04d}" for i in itertools.count())
    return DbSyncWriter(make_db(), clock=clock(), key_factory=lambda: next(keys))


def raw(endpoint: str = "/transactions/sync", data: dict[str, Any] | None = None) -> RawResponse:
    return RawResponse(endpoint, "{}", data or {}, "req-1", 200, 12)


def acct(account_id: str = "a1", name: str = "Checking", **kw: Any) -> dict[str, Any]:
    return {
        "account_id": account_id,
        "name": name,
        "type": "depository",
        "subtype": "checking",
        "mask": "0000",
        "plaid_json": "{}",
        **kw,
    }


def txn(tid: str, amount: int, date: str = "2026-11-30", account_id: str = "a1", **kw: Any) -> Any:
    return {
        "transaction_id": tid,
        "account_id": account_id,
        "date": date,
        "name": kw.pop("name", "Coffee"),
        "merchant_name": kw.pop("merchant_name", "Bean"),
        "amount_minor": amount,
        "currency": "USD",
        "currency_exponent": 2,
        "pending": 0,
        "plaid_json": f'{{"id":"{tid}","a":{amount}}}',
        **kw,
    }


def update(run: int, *batches: NormalizedBatch, item: str = "item1", **kw: Any) -> ItemUpdate:
    return ItemUpdate(run, item, "fresh", batches=list(batches), **kw)


def batch(rows: dict[str, list[Any]], **kw: Any) -> NormalizedBatch:
    return NormalizedBatch("transactions", [raw()], rows=rows, **kw)


def first_commit(w: DbSyncWriter, run: int, *extra: Any) -> None:
    w.commit_item(
        update(
            run,
            batch({"accounts": [acct()], "transactions": list(extra)}, cursor="c1"),
            item_fields=ITEM,
            calls=[raw("/item/get"), raw()],
            product_states={"transactions": "active"},
        )
    )


def one(w: DbSyncWriter, sql: str, *args: Any) -> Any:
    return w.conn.execute(sql, args).fetchone()


def test_protocol_and_runs(w: DbSyncWriter) -> None:
    assert isinstance(w, SyncWriter)
    run = w.begin_run("manual", "1.0", refresh=True)
    assert one(w, "SELECT result, refresh FROM sync_runs WHERE run_id = ?", run) == ("running", 1)
    w.finish_run(run, "ok", None)
    assert one(w, "SELECT result, finished_at FROM sync_runs")[0] == "ok"


def test_first_commit_creates_item_account_key_and_rows(w: DbSyncWriter) -> None:
    run = w.begin_run("link", "1.0")
    first_commit(w, run, txn("t1", 450), txn("t2", -1000))
    assert one(w, "SELECT cursor, last_synced_at, added_run_id FROM items")[0] == "c1"
    key, closed = one(w, "SELECT account_key, closed_at FROM accounts")
    assert key == "acct_test0000" and closed is None
    assert one(w, "SELECT nickname, account_group, included FROM account_keys") == (
        "Checking",
        "Personal",
        1,
    )
    assert one(w, "SELECT added, modified, removed, result, phase FROM sync_run_items") == (
        2,
        0,
        0,
        "ok",
        "fresh",
    )
    assert one(w, "SELECT COUNT(*), MIN(request_id) FROM plaid_calls") == (2, "req-1")
    assert one(w, "SELECT status, last_success_at FROM item_products")[0] == "active"
    assert one(w, "SELECT plaid_api_version FROM transactions")[0] == "2020-09-14"
    assert one(w, "SELECT amount_minor FROM v_transactions WHERE transaction_id='t1'") == (-450,)


def test_change_tracking_only_stamps_real_changes(w: DbSyncWriter) -> None:
    r1 = w.begin_run("schedule", "1.0")
    first_commit(w, r1, txn("t1", 450), txn("t2", 100))
    r2 = w.begin_run("schedule", "1.0")
    w.commit_item(
        update(r2, batch({"accounts": [acct()], "transactions": [txn("t1", 450), txn("t2", 125)]}))
    )
    rows = dict(w.conn.execute("SELECT transaction_id, changed_run_id FROM transactions"))
    assert rows == {"t1": r1, "t2": r2}
    assert one(w, "SELECT added, modified FROM sync_run_items WHERE run_id = ?", r2) == (0, 1)
    assert one(w, "SELECT account_key, changed_run_id FROM accounts") == ("acct_test0000", r1)
    # the cursor is kept when a batch brings none (data not ready)
    assert one(w, "SELECT cursor FROM items")[0] == "c1"


def test_tombstones_and_revival(w: DbSyncWriter) -> None:
    r1 = w.begin_run("schedule", "1.0")
    first_commit(w, r1, txn("p1", 4000, pending=1), txn("t9", 100))
    r2 = w.begin_run("schedule", "1.0")
    w.commit_item(
        update(
            r2,
            batch(
                {"transactions": [txn("x1", 4317, pending_transaction_id="p1")]},
                tombstones={"transactions": ["p1", "nope"]},
            ),
        )
    )
    assert one(w, "SELECT removed_run_id FROM transactions WHERE transaction_id='p1'") == (r2,)
    assert one(w, "SELECT added, removed FROM sync_run_items WHERE run_id = ?", r2) == (1, 1)
    changes = w.conn.execute(
        "SELECT change, run_id FROM v_transaction_changes WHERE transaction_id='p1'"
    ).fetchall()
    assert sorted(changes) == [("added", r1), ("removed", r2)]
    r3 = w.begin_run("schedule", "1.0")
    w.commit_item(update(r3, batch({"transactions": [txn("p1", 4000, pending=1)]})))
    assert one(
        w, "SELECT removed_at, changed_run_id FROM transactions WHERE transaction_id='p1'"
    ) == (
        None,
        r3,
    )
    with pytest.raises(WriterError):
        w.commit_item(update(r3, batch({}, tombstones={"accounts": ["a1"]})))


def test_whole_update_rolls_back_cursor_included(w: DbSyncWriter) -> None:
    r1 = w.begin_run("schedule", "1.0")
    first_commit(w, r1, txn("t1", 1))
    r2 = w.begin_run("schedule", "1.0")
    bad = txn("t3", 5, account_id="a-unknown")
    with pytest.raises(WriterError):
        w.commit_item(update(r2, batch({"transactions": [txn("t2", 2), bad]}, cursor="c2")))
    assert one(w, "SELECT cursor FROM items")[0] == "c1"
    assert one(w, "SELECT COUNT(*) FROM transactions")[0] == 1
    assert one(w, "SELECT COUNT(*) FROM sync_run_items WHERE run_id = ?", r2)[0] == 0


@pytest.mark.parametrize(
    "rows",
    [
        {"settings": [{"key": "x"}]},
        {"transactions": [{**txn("t1", 1), "bogus": 1}]},
        {"transactions": [{**txn("t1", 1), "amount_minor": 1.5}]},
        {"transactions": [{**txn("t1", 1), "amount_minor": Decimal(1)}]},
        {"transactions": [{k: v for k, v in txn("t1", 1).items() if k != "plaid_json"}]},
        {"transactions": [{k: v for k, v in txn("t1", 1).items() if k != "transaction_id"}]},
        {"accounts": [acct(item_id="other-item")]},
    ],
)
def test_rule_violations_are_refused(w: DbSyncWriter, rows: dict[str, Any]) -> None:
    r1 = w.begin_run("schedule", "1.0")
    first_commit(w, r1)
    with pytest.raises(WriterError):
        w.commit_item(update(r1, batch(rows)))


def test_item_fields_rules(w: DbSyncWriter) -> None:
    run = w.begin_run("schedule", "1.0")
    with pytest.raises(WriterError, match="item_fields"):
        w.commit_item(update(run, batch({})))
    with pytest.raises(WriterError):
        w.commit_item(update(run, batch({}), item_fields={**ITEM, "added_run_id": 1}))
    first_commit(w, run)
    r2 = w.begin_run("schedule", "1.0")
    w.commit_item(update(r2, item_fields={"status": "active"}))
    assert one(w, "SELECT changed_run_id FROM items")[0] == run
    w.commit_item(update(r2, item_fields={"transactions_update_status": "INITIAL_UPDATE_COMPLETE"}))
    assert one(w, "SELECT changed_run_id FROM items")[0] == r2


def test_excluded_accounts_are_never_written(w: DbSyncWriter) -> None:
    run = w.begin_run("schedule", "1.0")
    first_commit(w, run)
    w.conn.execute("UPDATE account_keys SET included = 0")
    w.commit_item(update(run, batch({"accounts": [acct()], "transactions": [txn("t1", 1)]})))
    assert one(w, "SELECT COUNT(*) FROM transactions")[0] == 0


def test_closed_accounts_and_reopening(w: DbSyncWriter) -> None:
    run = w.begin_run("schedule", "1.0")
    first_commit(w, run)
    w.commit_item(update(run, closed_account_ids=["a1", "a-other"]))
    assert one(w, "SELECT closed_at FROM accounts")[0] is not None
    assert one(w, "SELECT kind, args_json FROM notices") == (
        "account_closed",
        '{"account": "Checking"}',
    )
    w.commit_item(update(run, batch({"accounts": [acct()]})))
    assert one(w, "SELECT closed_at FROM accounts")[0] is None
    assert one(w, "SELECT COUNT(*) FROM accounts")[0] == 1


def test_window_replace_tombstones_vanished_rows(w: DbSyncWriter) -> None:
    run = w.begin_run("schedule", "1.0")
    first_commit(w, run)
    sec = {"security_id": "s1", "name": "Index", "plaid_json": "{}"}

    def inv(i: str, date: str) -> dict[str, Any]:
        return {
            "investment_transaction_id": i,
            "account_id": "a1",
            "security_id": "s1",
            "date": date,
            "name": "Buy",
            "type": "buy",
            "amount_minor": 100,
            "currency": "USD",
            "currency_exponent": 2,
            "plaid_json": "{}",
        }

    rows = {
        "securities": [sec],
        "investment_transactions": [
            inv("i1", "2026-11-01"),
            inv("i2", "2026-11-20"),
            inv("i0", "2026-09-01"),
        ],
    }
    w.commit_item(update(run, NormalizedBatch("investments", [], rows=rows)))
    window = WindowReplace(
        "investment_transactions", frozenset({"a1"}), dt.date(2026, 10, 15), dt.date(2026, 11, 30)
    )
    w.commit_item(
        update(
            run,
            NormalizedBatch(
                "investments",
                [],
                rows={"investment_transactions": [inv("i2", "2026-11-20")]},
                windows=[window],
            ),
        )
    )
    removed = dict(
        w.conn.execute(
            "SELECT investment_transaction_id, removed_at IS NOT NULL FROM investment_transactions"
        )
    )
    assert removed == {"i0": 0, "i1": 1, "i2": 0}
    with pytest.raises(WriterError):
        w.commit_item(
            update(
                run,
                NormalizedBatch(
                    "investments",
                    [],
                    windows=[
                        WindowReplace(
                            "investment_transactions", frozenset({"zz"}), window.start, window.end
                        )
                    ],
                ),
            )
        )
    with pytest.raises(WriterError):
        w.commit_item(
            update(
                run,
                NormalizedBatch(
                    "investments",
                    [],
                    windows=[
                        WindowReplace("balances", frozenset({"a1"}), window.start, window.end)
                    ],
                ),
            )
        )


def stream(amount: int, freq: str = "MONTHLY", sid: str = "s1", **kw: Any) -> dict[str, Any]:
    return {
        "stream_id": sid,
        "account_id": "a1",
        "direction": "outflow",
        "merchant_name": "StreamFlix",
        "description": "STREAMFLIX",
        "frequency": freq,
        "average_amount_minor": amount,
        "last_amount_minor": amount,
        "currency": "USD",
        "currency_exponent": 2,
        "status": "MATURE",
        "is_active": 1,
        "predicted_next_date": kw.pop("next_date", "2026-12-20"),
        "plaid_json": "{}",
        **kw,
    }


def test_recurring_history_and_notices(w: DbSyncWriter) -> None:
    run = w.begin_run("schedule", "1.0")
    first_commit(w, run)

    def commit(*rows: Any) -> None:
        w.commit_item(
            update(run, NormalizedBatch("recurring", [], rows={"recurring_streams": list(rows)}))
        )

    commit(stream(1599))  # the Item's first streams: history, no notice
    first_seen = one(w, "SELECT first_seen_at, last_changed_at FROM recurring_streams")
    assert one(w, "SELECT COUNT(*) FROM notices")[0] == 0
    commit(stream(1599, next_date="2027-01-20"))  # only the prediction moved
    assert one(w, "SELECT COUNT(*) FROM recurring_stream_history")[0] == 1
    commit(stream(1799), stream(500, sid="s2"))
    assert one(w, "SELECT COUNT(*) FROM recurring_stream_history")[0] == 3
    kinds = [r[0] for r in w.conn.execute("SELECT kind FROM notices ORDER BY notice_id")]
    assert kinds == ["recurring_changed", "recurring_new"]
    now = one(
        w, "SELECT first_seen_at, last_changed_at FROM recurring_streams WHERE stream_id='s1'"
    )
    assert now[0] == first_seen[0] and now[1] > first_seen[1]
    args = one(w, "SELECT args_json FROM notices")[0]
    assert "1799" not in args and "StreamFlix" in args


def test_drift_is_recorded_once_with_type(w: DbSyncWriter) -> None:
    run = w.begin_run("schedule", "1.0")
    first_commit(w, run)
    data = {"added": [{"new_field": {"x": 1}}]}
    b = NormalizedBatch(
        "transactions",
        [raw("/item/get"), raw(data=data)],
        unknown_fields=[("/transactions/sync", "$.added[].new_field"), ("/x", "$.y")],
    )
    w.commit_item(update(run, b))
    w.commit_item(update(run, b))
    rows = w.conn.execute(
        "SELECT endpoint, field_path, example_type FROM schema_drift ORDER BY 1"
    ).fetchall()
    assert rows == [("/transactions/sync", "$.added[].new_field", "object"), ("/x", "$.y", "null")]


def test_resync_markers(w: DbSyncWriter) -> None:
    run = w.begin_run("schedule", "1.0")
    first_commit(w, run)
    w.commit_item(update(run, resync=[("acct_test0000", "exclude"), ("acct_test0000", "exclude")]))
    assert one(w, "SELECT COUNT(*), MIN(reason), MIN(run_id) FROM resync_markers") == (
        1,
        "exclude",
        run,
    )
    with pytest.raises(WriterError):
        w.commit_item(update(run, resync=[("acct_test0000", "whim")]))


@pytest.mark.parametrize(
    ("code", "result", "status", "item_error"),
    [
        ("ITEM_LOGIN_REQUIRED", "needs_user", "login_required", "ITEM_LOGIN_REQUIRED"),
        ("ITEM_NOT_FOUND", "needs_user", "disconnected", "ITEM_NOT_FOUND"),
        ("INTERNAL_SERVER_ERROR", "failed", "active", None),
        ("SOMETHING_NEW", "failed", "active", "SOMETHING_NEW"),
        ("CANCELLED", "cancelled", "active", None),
    ],
)
def test_record_failure(
    w: DbSyncWriter, code: str, result: str, status: str, item_error: Any
) -> None:
    r1 = w.begin_run("schedule", "1.0")
    first_commit(w, r1)
    r2 = w.begin_run("schedule", "1.0")
    w.record_failure(r2, "item1", code, "req-9")
    assert one(w, "SELECT result, request_id FROM sync_run_items WHERE run_id = ?", r2) == (
        result,
        "req-9",
    )
    assert one(w, "SELECT status, error_code FROM items") == (status, item_error)
    calls = one(w, "SELECT COUNT(*) FROM plaid_calls WHERE request_id = 'req-9'")[0]
    assert calls == (0 if code == "CANCELLED" else 1)
    # a later success clears the run row's error
    w.commit_item(update(r2, batch({})))
    assert one(w, "SELECT result, error_code FROM sync_run_items WHERE run_id = ?", r2) == (
        "ok",
        None,
    )


def test_threaded_writer_serialises_on_one_thread() -> None:
    tw = ThreadedSyncWriter(lambda: DbSyncWriter(make_db()))  # made on the writer thread
    assert isinstance(tw, SyncWriter)
    run = tw.begin_run("manual", "1.0")
    futs = [
        tw.submit_item(update(run, batch({"accounts": [acct()]}), item_fields=ITEM)),
        tw.submit_item(update(run, batch({"transactions": [txn("t1", 1)]}))),
    ]
    for f in futs:
        f.result()
    with pytest.raises(WriterError):
        tw.commit_item(update(run, batch({"settings": []})))
    tw.record_failure(run, "item1", "ITEM_LOCKED", None)
    tw.finish_run(run, "needs_user", "ITEM_LOCKED")
    tw.close()
    tw.close()
    with pytest.raises(RuntimeError):
        tw.begin_run("manual", "1.0")


def test_threaded_writer_reports_a_failed_start() -> None:
    def boom() -> DbSyncWriter:
        raise OSError("no database")

    with pytest.raises(OSError):
        ThreadedSyncWriter(boom)


def test_record_failure_stores_the_failing_call(w: DbSyncWriter) -> None:
    r1 = w.begin_run("schedule", "1.0")
    first_commit(w, r1)
    w.record_failure(
        r1,
        "item1",
        "ITEM_LOGIN_REQUIRED",
        "req-7",
        endpoint="/transactions/sync",
        http_status=400,
        duration_ms=321,
    )
    assert one(
        w, "SELECT endpoint, http_status, duration_ms FROM plaid_calls WHERE request_id = 'req-7'"
    ) == ("/transactions/sync", 400, 321)
    w.record_failure(r1, "item1", "TIMEOUT", None, endpoint="/item/get")
    assert one(
        w,
        "SELECT request_id, error_code FROM plaid_calls WHERE endpoint = '/item/get'"
        " AND error_code IS NOT NULL",
    ) == (None, "TIMEOUT")


def test_threaded_record_failure_passes_call_details() -> None:
    seen: list[Any] = []

    class Spy(DbSyncWriter):
        def record_failure(self, *a: Any, **kw: Any) -> None:
            seen.append((a, kw))

    tw = ThreadedSyncWriter(lambda: Spy(make_db()))
    tw.record_failure(1, "i", "X", "r", endpoint="/e", http_status=500, duration_ms=9)
    tw.close()
    assert seen == [((1, "i", "X", "r"), {"endpoint": "/e", "http_status": 500, "duration_ms": 9})]


def test_closed_account_notice_never_says_none(w: DbSyncWriter) -> None:
    run = w.begin_run("schedule", "1.0")
    first_commit(w, run)
    w.conn.execute("UPDATE account_keys SET nickname = ''")
    w.commit_item(update(run, closed_account_ids=["a1"]))
    assert one(w, "SELECT args_json FROM notices")[0] == '{"account": "Checking"}'


def test_only_a_transactions_sync_stamps_data_as_of(w: DbSyncWriter) -> None:
    run = w.begin_run("link", "1.0")
    w.commit_item(update(run, item_fields=ITEM))  # link recording: item fields only
    w.commit_item(
        update(
            run, NormalizedBatch("accounts", [raw("/accounts/get")], rows={"accounts": [acct()]})
        )
    )
    assert one(w, "SELECT last_synced_at FROM items") == (None,)
    assert one(w, "SELECT data_as_of FROM v_status WHERE connection_id = 'item1'") == (None,)
    w.commit_item(update(run, batch({}, cursor="c1")))  # a sync, even one with no news
    stamped = one(w, "SELECT last_synced_at FROM items")[0]
    assert stamped is not None
    assert one(w, "SELECT data_as_of FROM v_status WHERE connection_id = 'item1'") == (stamped,)
    w.commit_item(update(run, item_fields={"status": "login_required"}))
    assert one(w, "SELECT last_synced_at FROM items") == (stamped,)


def test_minimal_item_row_then_details(w: DbSyncWriter) -> None:
    run = w.begin_run("link", "1.0")
    minimal = {"provider": "fake", "plaid_env": "sandbox", "linked_at": "2026-11-30T10:00:00Z"}
    w.commit_item(update(run, item_fields=minimal))
    assert one(w, "SELECT provider, plaid_env, linked_at, status, last_synced_at FROM items") == (
        "fake",
        "sandbox",
        "2026-11-30T10:00:00Z",
        "active",
        None,
    )
    w.commit_item(update(run, item_fields={**ITEM, "institution_id": "ins_1"}))
    assert one(w, "SELECT institution_name, institution_id, linked_at FROM items") == (
        "First Platypus Bank",
        "ins_1",
        "2026-11-30T10:00:00Z",
    )
    assert one(w, "SELECT COUNT(*) FROM items") == (1,)


ACCOUNT_TABLES = (
    "balances",
    "investment_holdings",
    "investment_transactions",
    "liabilities_credit",
    "liabilities_loans",
    "recurring_streams",
    "transactions",
)


def fixture_writer() -> DbSyncWriter:
    from tallyport.testing import fixture_db

    return DbSyncWriter(fixture_db.build(None), clock=clock())


def held(conn: Any, key: str) -> dict[str, int]:
    ids = "SELECT account_id FROM accounts WHERE account_key = ?"
    counts = {
        t: conn.execute(
            f"SELECT COUNT(*) FROM {t} WHERE account_id IN ({ids})",
            (key,),
        ).fetchone()[0]
        for t in ACCOUNT_TABLES
    }
    counts["recurring_stream_history"] = conn.execute(
        "SELECT COUNT(*) FROM recurring_stream_history WHERE stream_id IN"
        f" (SELECT stream_id FROM recurring_streams WHERE account_id IN ({ids}))",
        (key,),
    ).fetchone()[0]
    return counts


def test_purge_account_deletes_only_that_accounts_plaid_rows() -> None:
    w = fixture_writer()
    keys = [r[0] for r in w.conn.execute("SELECT account_key FROM account_keys")]
    kept = {t: one(w, f"SELECT COUNT(*) FROM {t}")[0] for t in ("accounts", "account_keys")}
    seen: set[str] = set()
    for key in keys:
        expected = held(w.conn, key)
        others = {t: one(w, f"SELECT COUNT(*) FROM {t}")[0] - n for t, n in expected.items()}
        w.conn.execute("UPDATE account_keys SET included = 0 WHERE account_key = ?", (key,))
        counts = w.purge_account(key)
        assert set(counts) == set(expected)  # the table list comes from the schema
        assert counts == expected
        assert held(w.conn, key) == dict.fromkeys(expected, 0)
        assert {t: one(w, f"SELECT COUNT(*) FROM {t}")[0] for t in others} == others
        assert one(
            w, "SELECT reason FROM resync_markers WHERE account_key = ? ORDER BY rowid DESC", key
        ) == ("exclude",)
        seen |= {t for t, n in counts.items() if n}
    assert seen == set(ACCOUNT_TABLES) | {"recurring_stream_history"}
    assert {t: one(w, f"SELECT COUNT(*) FROM {t}")[0] for t in kept} == kept
    assert one(w, "PRAGMA foreign_key_check") is None


def test_purge_account_refuses_an_included_or_unknown_account() -> None:
    w = fixture_writer()
    key = one(w, "SELECT account_key FROM account_keys WHERE included = 1")[0]
    before = held(w.conn, key)
    markers = one(w, "SELECT COUNT(*) FROM resync_markers")
    with pytest.raises(WriterError, match="excluded"):
        w.purge_account(key)
    with pytest.raises(WriterError, match="no such account"):
        w.purge_account("acct_nobody0000")
    assert held(w.conn, key) == before
    assert one(w, "SELECT COUNT(*) FROM resync_markers") == markers


def test_threaded_purge_account() -> None:
    tw = ThreadedSyncWriter(fixture_writer)
    try:
        key = "acct_card00001"
        with pytest.raises(WriterError):
            tw.purge_account(key)
        tw._submit(
            lambda w: w.conn.execute(
                "UPDATE account_keys SET included = 0 WHERE account_key = ?", (key,)
            )
        ).result()
        assert tw.purge_account(key)["transactions"] > 0
    finally:
        tw.close()


def test_close_interrupted_runs(w: DbSyncWriter) -> None:
    left = w.begin_run("manual", "1.0")
    done = w.begin_run("manual", "1.0")
    w.finish_run(done, "ok", None)
    assert w.close_interrupted_runs() == 1
    assert one(w, "SELECT result, error_summary FROM sync_runs WHERE run_id = ?", left) == (
        "failed",
        "interrupted",
    )
    assert one(w, "SELECT finished_at FROM sync_runs WHERE run_id = ?", left)[0]
    assert one(w, "SELECT result FROM sync_runs WHERE run_id = ?", done) == ("ok",)
    assert w.close_interrupted_runs() == 0
