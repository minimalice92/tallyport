# SPDX-License-Identifier: Apache-2.0
"""The engine's state source on the fixture database, and Item health mapping."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tallyport.contracts.products import ProductState
from tallyport.contracts.provider import ProviderError
from tallyport.sync import health
from tallyport.sync.state import SqlStateSource, StateSource, parse_utc
from tallyport.testing import fixture_db
from tests.products.helpers import raw, recorded


@pytest.fixture(scope="module")
def conn() -> Any:
    c = fixture_db.build(None, transactions=300)
    yield c
    c.close()


def test_items_from_the_fixture(conn: Any) -> None:
    src = SqlStateSource(conn)
    assert isinstance(src, StateSource)
    items = {i.item_id: i for i in src.items()}
    assert set(items) == {"item_platypus_old", "item_platypus", "item_tartan", "item_houndstooth"}
    assert items["item_platypus_old"].archived and not items["item_platypus_old"].syncable
    assert not items["item_houndstooth"].syncable
    assert items["item_houndstooth"].error_code == "ITEM_LOGIN_REQUIRED"
    tartan = items["item_tartan"]
    assert tartan.syncable and tartan.cursor == "cursor-item_tartan"
    assert tartan.product("investments").state is ProductState.ACTIVE
    assert items["item_platypus"].product("investments").state is ProductState.NOT_APPLICABLE
    assert items["item_platypus"].product("unknown").state is ProductState.ACTIVE
    assert tartan.open_account_ids
    assert all(i.excluded_account_ids == frozenset() for i in items.values())


def test_excluded_accounts_and_lookups(conn: Any) -> None:
    acct, key, item_id = conn.execute(
        "SELECT account_id, account_key, item_id FROM accounts WHERE item_id = 'item_tartan'"
        " LIMIT 1"
    ).fetchone()
    conn.execute("UPDATE account_keys SET included = 0 WHERE account_key = ?", (key,))
    try:
        items = {i.item_id: i for i in SqlStateSource(conn).items()}
        assert acct in items[item_id].excluded_account_ids
    finally:
        conn.execute("UPDATE account_keys SET included = 1 WHERE account_key = ?", (key,))
    src = SqlStateSource(conn)
    code, unofficial = src.account_currency(item_id, acct) or ("", True)
    assert len(code) == 3 and unofficial is False
    assert src.account_currency(item_id, "nope") is None
    (stream_item,) = conn.execute("SELECT item_id FROM recurring_streams LIMIT 1").fetchone()
    streams = src.previous_streams(stream_item)
    assert streams and all(s.first_seen_at for s in streams.values())


def test_parse_utc() -> None:
    assert parse_utc(None) is None
    assert parse_utc("garbage") is None
    assert parse_utc("2026-12-15T10:00:00Z").isoformat() == "2026-12-15T10:00:00+00:00"  # type: ignore[union-attr]
    assert parse_utc("2026-12-15T10:00:00").tzinfo is not None  # type: ignore[union-attr]


def test_item_fields_from_recorded_item_get() -> None:
    resp = recorded("user_good", "03")
    fields = health.item_fields(resp)
    assert fields["status"] == "active" and fields["error_code"] is None
    assert fields["institution_name"] == "First Platypus Bank"
    assert fields["institution_id"] == "ins_109508"
    assert fields["update_type"] == "background"
    assert fields["consent_expires_at"] is None
    assert json.loads(fields["plaid_json"])["item_id"] == resp.data["item"]["item_id"]
    assert health.item_error(resp) is None
    # /item/get omits consented_products for Sandbox Items: fall back to products
    assert health.consented_products(resp) == {"investments", "liabilities", "transactions"}


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("ITEM_LOGIN_REQUIRED", "login_required"),
        ("PASSWORD_RESET_REQUIRED", "needs_action"),
        ("INVALID_UPDATED_USERNAME", "needs_action"),
        ("ITEM_NOT_FOUND", "disconnected"),
        ("SOMETHING_NEW", "error"),
    ],
)
def test_item_error_status(code: str, status: str) -> None:
    resp = raw("/item/get", {"item": {"error": {"error_code": code}}, "request_id": "r1"})
    fields = health.item_fields(resp)
    assert (fields["status"], fields["error_code"], fields["error_request_id"]) == (
        status,
        code,
        "r1",
    )
    assert health.item_error(resp) == code


def test_error_response_carries_codes_only() -> None:
    err = ProviderError(
        "/accounts/get",
        "ITEM_LOGIN_REQUIRED",
        error_type="ITEM_ERROR",
        request_id="r2",
        http_status=400,
        display_message="log in",
        duration_ms=12,
    )
    resp = health.error_response(err)
    assert resp.data == {
        "error_code": "ITEM_LOGIN_REQUIRED",
        "error_type": "ITEM_ERROR",
        "request_id": "r2",
    }
    assert json.loads(resp.text) == resp.data
    assert (resp.http_status, resp.duration_ms, resp.request_id) == (400, 12, "r2")
    assert health.synced_at(recorded_now())["last_synced_at"].endswith("Z")


def recorded_now() -> Any:
    from tests.products.helpers import NOW

    return NOW
