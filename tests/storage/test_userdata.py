# SPDX-License-Identifier: Apache-2.0
"""Tray-side user data writes and their resync markers (rule 5, F12, F21)."""

from __future__ import annotations

from typing import Any

import pytest

from tallyport.contracts.storage import UserDataStore as UserDataStoreProtocol
from tallyport.storage.userdata import UserDataStore
from tallyport.testing import fixture_db


@pytest.fixture
def store() -> UserDataStore:
    return UserDataStore(fixture_db.build(None))


def one(s: UserDataStore, sql: str, *args: Any) -> Any:
    return s.conn.execute(sql, args).fetchone()


def markers(s: UserDataStore) -> list[tuple[str, Any]]:
    return s.conn.execute(
        "SELECT reason, account_key FROM resync_markers WHERE run_id IS NULL ORDER BY seq"
    ).fetchall()


def test_protocol(store: UserDataStore) -> None:
    assert isinstance(store, UserDataStoreProtocol)


def test_connection_nickname(store: UserDataStore) -> None:
    store.set_connection_nickname("item_platypus", "  Joint login ")
    row = one(store, "SELECT connection_name FROM v_status WHERE connection_id = 'item_platypus'")
    assert row[0] == "Joint login"
    store.set_connection_nickname("item_platypus", None)
    row = one(store, "SELECT connection_name FROM v_status WHERE connection_id = 'item_platypus'")
    assert row[0] == "First Platypus Bank"
    with pytest.raises(KeyError):
        store.set_connection_nickname("nope", "x")
    assert markers(store) == []


def test_account_fields_write_one_marker_per_real_change(store: UserDataStore) -> None:
    key = "acct_savings001"
    store.set_account_fields(key, nickname="Rainy day", group="Kids", included=True)
    assert markers(store) == [("nickname", key), ("group", key)]
    assert one(
        store, "SELECT account_nickname, account_group FROM v_accounts WHERE account_key = ?", key
    ) == (
        "Rainy day",
        "Kids",
    )
    assert one(store, "SELECT sort_order FROM account_groups WHERE name = 'Kids'")[0] == 2
    store.set_account_fields(key, nickname="Rainy day")  # unchanged: no marker
    store.set_account_fields(key, included=False)
    assert markers(store)[-1] == ("exclude", key)
    assert one(store, "SELECT COUNT(*) FROM v_balances_latest WHERE account_key = ?", key)[0] == 0
    store.set_account_fields(key, included=True)
    assert markers(store)[-1] == ("include", key)
    with pytest.raises(KeyError):
        store.set_account_fields("nope", nickname="x")
    with pytest.raises(ValueError):
        store.set_account_fields(key, nickname="  ")


def test_groups(store: UserDataStore) -> None:
    store.add_group("Business")
    store.add_group("Business")
    assert one(store, "SELECT COUNT(*) FROM account_groups")[0] == 3
    store.rename_group("Family", "Household")
    assert one(store, "SELECT COUNT(*) FROM account_keys WHERE account_group = 'Household'")[0] == 2
    assert {r for r in markers(store)} == {
        ("group", "acct_family0001"),
        ("group", "acct_mortgage01"),
    }
    with pytest.raises(KeyError):
        store.rename_group("Nope", "X")
    with pytest.raises(ValueError):
        store.rename_group("Household", "Personal")


def test_category_overrides(store: UserDataStore) -> None:
    tid = one(
        store,
        "SELECT transaction_id FROM v_transactions WHERE account_key = 'acct_family0001'"
        " AND category_source = 'plaid' LIMIT 1",
    )[0]
    oid = store.add_category_override(
        transaction_id=tid, merchant=None, category_primary="TRAVEL", category_detailed=None
    )
    assert one(
        store,
        "SELECT category_primary, category_source FROM v_transactions WHERE transaction_id = ?",
        tid,
    ) == (
        "TRAVEL",
        "override",
    )
    again = store.add_category_override(
        transaction_id=tid, merchant=None, category_primary="MEDICAL", category_detailed=None
    )
    assert again != oid
    assert (
        one(store, "SELECT COUNT(*) FROM category_overrides WHERE transaction_id = ?", tid)[0] == 1
    )
    rule = store.add_category_override(
        transaction_id=None, merchant="Bean", category_primary="FOOD", category_detailed=None
    )
    store.remove_category_override(again)
    store.remove_category_override(rule)
    assert markers(store) == [
        ("category_override", "acct_family0001"),
        ("category_override", "acct_family0001"),
        ("category_override", None),
        ("category_override", "acct_family0001"),
        ("category_override", None),
    ]
    with pytest.raises(KeyError):
        store.remove_category_override(rule)
    with pytest.raises(KeyError):
        store.add_category_override(
            transaction_id="nope", merchant=None, category_primary="X", category_detailed=None
        )
    with pytest.raises(ValueError):
        store.add_category_override(
            transaction_id=tid, merchant="Bean", category_primary="X", category_detailed=None
        )
    with pytest.raises(ValueError):
        store.add_category_override(
            transaction_id=None, merchant=None, category_primary="X", category_detailed=None
        )
