# SPDX-License-Identifier: Apache-2.0
"""The fixture database exercises every view the way the plan defines them."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tallyport.storage.cipher import WrongKeyError, cipher_version, open_encrypted
from tallyport.testing import fixture_db


@pytest.fixture(scope="module")
def db() -> Any:
    return fixture_db.build(None)


def one(db: Any, sql: str, *args: Any) -> Any:
    return db.execute(sql, args).fetchone()[0]


def test_every_view_returns_rows(db: Any) -> None:
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'view'").fetchall():
        assert one(db, f"SELECT COUNT(*) FROM {name}") > 0, name


def test_replace_connection_keeps_one_continuous_history(db: Any) -> None:
    assert one(db, "SELECT COUNT(*) FROM v_transactions WHERE name = 'Overlap duplicate'") == 0
    assert one(db, "SELECT COUNT(*) FROM v_accounts WHERE account_key = 'acct_checking01'") == 1
    dates = db.execute(
        "SELECT MIN(date), MAX(date) FROM v_transactions WHERE account_key = 'acct_checking01'"
    ).fetchone()
    assert dates[0] < "2025-01-01" < dates[1]
    days = one(db, "SELECT COUNT(*) FROM v_balances_history WHERE account_key = 'acct_checking01'")
    distinct = one(
        db,
        "SELECT COUNT(DISTINCT as_of_date) FROM v_balances_history "
        "WHERE account_key = 'acct_checking01'",
    )
    assert days == distinct


def test_removed_and_pending(db: Any) -> None:
    assert one(db, "SELECT COUNT(*) FROM v_transactions WHERE name = 'Hotel hold'") == 0
    assert one(db, "SELECT COUNT(*) FROM v_transaction_changes WHERE change = 'removed'") == 4
    assert one(db, "SELECT COUNT(*) FROM v_pending") == 1
    pending = one(db, "SELECT transaction_id FROM v_pending")
    assert one(db, "SELECT COUNT(*) FROM v_transactions WHERE transaction_id = ?", pending) == 0
    assert one(db, "SELECT COUNT(*) FROM v_spending WHERE transaction_id = ?", pending) == 0
    posted = "SELECT COUNT(*) FROM v_transactions WHERE pending_transaction_id IS NOT NULL"
    assert one(db, posted) == 3


def test_spending_excludes_same_group_card_payments_only(db: Any) -> None:
    assert (
        one(
            db,
            "SELECT COUNT(*) FROM v_spending "
            "WHERE category_detailed = 'LOAN_PAYMENTS_CREDIT_CARD_PAYMENT'",
        )
        == 0
    )
    cross = one(db, "SELECT COUNT(*) FROM v_spending WHERE category_primary = 'TRANSFER_OUT'")
    assert cross > 0  # Personal -> Family counts as Personal spending
    assert one(db, "SELECT MIN(amount_minor) FROM v_spending") > 0


def test_currencies_never_mix(db: Any) -> None:
    assert one(db, "SELECT COUNT(DISTINCT currency) FROM v_monthly_by_category") == 2
    rows = db.execute(
        "SELECT month, account_group, category_primary, COUNT(*) "
        "FROM v_monthly_by_category GROUP BY 1, 2, 3, currency HAVING COUNT(*) > 1"
    )
    assert rows.fetchall() == []


def test_overrides_recurring_status(db: Any) -> None:
    assert (
        one(
            db,
            "SELECT COUNT(*) FROM v_transactions WHERE merchant = 'Online Books' "
            "AND category_source = 'override' AND category_primary = 'ENTERTAINMENT'",
        )
        > 0
    )
    assert one(db, "SELECT COUNT(*) FROM v_recurring") == 5
    assert (
        one(db, "SELECT average_amount FROM v_recurring WHERE merchant = 'StreamFlix'") == "-15.99"
    )
    assert one(db, "SELECT health FROM v_status WHERE scope = 'overall'") == "needs_action"
    assert (
        one(db, "SELECT COUNT(*) FROM recurring_stream_history WHERE stream_id = 'stream_001'") == 2
    )


def test_deterministic(db: Any) -> None:
    again = fixture_db.build(None)
    q = "SELECT group_concat(transaction_id || amount_minor) FROM transactions"
    assert one(again, q) == one(db, q)


def test_encrypted_file_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "fixture.db"
    fixture_db.build(path, transactions=50).close()
    assert not path.read_bytes()[:16].startswith(b"SQLite format 3")
    conn = open_encrypted(path, fixture_db.FIXTURE_KEY, read_only=True)
    assert one(conn, "SELECT COUNT(*) FROM v_accounts") == 7
    assert cipher_version(conn).startswith("4.")
    conn.close()
    with pytest.raises(WrongKeyError):
        open_encrypted(path, b"\x01" * 32)


def test_relink_overlap_is_shown_once(db: Any) -> None:
    import datetime as dt

    cut = fixture_db.DEFAULT_TODAY - dt.timedelta(days=120)
    start = (cut - dt.timedelta(days=fixture_db.OVERLAP_DAYS)).isoformat()
    raw = one(
        db,
        "SELECT COUNT(*) FROM transactions WHERE account_id = 'acc_chk' AND date >= ? AND date < ?",
        start,
        cut.isoformat(),
    )
    shown = one(
        db,
        "SELECT COUNT(*) FROM v_transactions WHERE account_key = 'acct_checking01'"
        " AND date >= ? AND date < ?",
        start,
        cut.isoformat(),
    )
    assert raw > 0
    assert shown == raw


def test_recurring_ignores_replaced_connections_and_keeps_history(db: Any) -> None:
    assert one(db, "SELECT COUNT(*) FROM v_recurring WHERE merchant = 'StreamFlix'") == 1
    assert one(db, "SELECT COUNT(*) FROM v_recurring_history WHERE merchant = 'StreamFlix'") == 2


def test_status_markers_and_rates(db: Any) -> None:
    names = {r[0] for r in db.execute("SELECT connection_name FROM v_status WHERE scope = 'bank'")}
    assert "Family login" in names
    assert one(db, "SELECT reason FROM v_resync_markers") == "replace"
    assert one(db, "SELECT interest_rate_percent FROM v_loans") == "6.125"
    assert one(db, "SELECT purchase_apr_percent FROM v_card_due") == "24.99"


def test_lock_is_not_reported_as_wrong_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tallyport.storage import cipher

    path = tmp_path / "busy.db"
    open_encrypted(path, fixture_db.FIXTURE_KEY).close()
    real = cipher.sqlcipher3.connect

    class Locked:
        def __init__(self, conn: Any) -> None:
            self.conn = conn

        def execute(self, sql: str, *a: Any) -> Any:
            if sql.startswith("SELECT count(*) FROM sqlite_master"):
                raise cipher.sqlcipher3.OperationalError("database is locked")
            return self.conn.execute(sql, *a)

        def close(self) -> None:
            self.conn.close()

    monkeypatch.setattr(cipher.sqlcipher3, "connect", lambda *a, **k: Locked(real(*a, **k)))
    with pytest.raises(cipher.DatabaseBusy):
        open_encrypted(path, fixture_db.FIXTURE_KEY)
