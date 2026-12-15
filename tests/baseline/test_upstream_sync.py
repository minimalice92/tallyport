# SPDX-License-Identifier: Apache-2.0
"""Baseline: upstream plaid-sync's sync behaviour as it is today, before any change.

Each test pins what the unchanged upstream code does with recorded Sandbox data,
quirks included, so the lane C refactor changes behaviour only on purpose. Tests
named `test_quirk_*` capture behaviour the plan replaces; the comment says which
requirement replaces it, and that lane updates the test in the same change.
"""

from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from tests.baseline.conftest import FakeLegacyClient, LegacyApiException, recorded

USER = "user_transactions_dynamic"


def txns(n: int, user: str = USER) -> list[dict[str, Any]]:
    added: list[dict[str, Any]] = []
    for page in ("05", "06", "07"):
        for p in sorted(
            (Path(__file__).parents[1] / "fixtures" / "recorded" / user).glob(
                f"{page}_transactions_sync.json"
            )
        ):
            added += json.loads(p.read_text(encoding="utf-8"))["added"]
    assert len(added) >= n
    return copy.deepcopy(added[:n])


def page(
    added: list[dict[str, Any]] | None = None,
    modified: list[dict[str, Any]] | None = None,
    removed: list[str] | None = None,
    has_more: bool = False,
    cursor: str = "cur-1",
) -> dict[str, Any]:
    return {
        "added": added or [],
        "modified": modified or [],
        "removed": [{"transaction_id": t, "account_id": "acc"} for t in removed or []],
        "has_more": has_more,
        "next_cursor": cursor,
        "request_id": "req",
        "transactions_update_status": "HISTORICAL_UPDATE_COMPLETE",
        "accounts": [],
    }


def item_get(consented: list[str] | None = None) -> dict[str, Any]:
    data = recorded(USER, "item_get")
    if consented is not None:
        data["item"]["consented_products"] = consented
    return data


def balances() -> dict[str, Any]:
    return recorded(USER, "accounts_get")  # stands in for /accounts/balance/get


@pytest.fixture
def db(upstream: Any, tmp_path: Path) -> Any:
    return upstream.transactionsdb.TransactionsDB(str(tmp_path / "upstream.db"))


def synchronizer(upstream: Any, db: Any, api: Any, included: list[str] | None = None) -> Any:
    return upstream.plaid_sync.PlaidSynchronizer(
        db, api, "Sandbox Bank", "access-sandbox-REDACTED", included_accounts=included
    )


def rows(db: Any, sql: str) -> list[tuple[Any, ...]]:
    return list(db.conn.execute(sql).fetchall())


# --- /transactions/sync paging (plaidapi.PlaidAPI.sync_transactions) -----------------


def test_initial_sync_sends_no_cursor_and_follows_pages(
    api: Any, fake_client: FakeLegacyClient
) -> None:
    t = txns(5)
    fake_client.queue(
        "transactions_sync",
        page(t[:2], has_more=True, cursor="c1"),
        page(t[2:4], has_more=True, cursor="c2"),
        page(t[4:], removed=["gone"], cursor="c3"),
    )
    result = api.sync_transactions("tok", cursor=None)
    assert fake_client.cursors() == [None, "c1", "c2"]
    assert [x.transaction_id for x in result["added"]] == [x["transaction_id"] for x in t]
    assert result["removed"] == ["gone"]
    assert result["cursor"] == "c3" and result["has_next"] is False


def test_sync_resumes_from_given_cursor(api: Any, fake_client: FakeLegacyClient) -> None:
    fake_client.queue("transactions_sync", page(cursor="c9"))
    api.sync_transactions("tok", cursor="c8")
    assert fake_client.cursors() == ["c8"]


def test_quirk_sync_requests_use_sdk_defaults(api: Any, fake_client: FakeLegacyClient) -> None:
    # Replaced by the plan's Implementation notes: count 500, original description, PFC v2.
    fake_client.queue("transactions_sync", page())
    api.sync_transactions("tok")
    _, kwargs = fake_client.calls[0]
    assert set(kwargs) == {"access_token"}


def test_quirk_mutation_during_pagination_is_an_unknown_error(
    upstream: Any, api: Any, fake_client: FakeLegacyClient
) -> None:
    # Replaced (Implementation notes): restart from the loop's first cursor.
    fake_client.queue(
        "transactions_sync",
        page(txns(1), has_more=True, cursor="c1"),
        LegacyApiException(400, "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"),
    )
    with pytest.raises(upstream.plaidapi.PlaidUnknownError):
        api.sync_transactions("tok", cursor="c0")


def test_quirk_error_classification_reads_http_reason_not_error_code(
    upstream: Any, api: Any, fake_client: FakeLegacyClient
) -> None:
    # The legacy SDK put the HTTP reason phrase ("Bad Request") in `reason`, so
    # ITEM_LOGIN_REQUIRED never maps to PlaidAccountUpdateNeeded. Replaced by rule 18.
    fake_client.queue("item_get", LegacyApiException(400, "ITEM_LOGIN_REQUIRED"))
    with pytest.raises(upstream.plaidapi.PlaidUnknownError) as ex:
        api.get_item_info("tok")
    assert not isinstance(ex.value, upstream.plaidapi.PlaidAccountUpdateNeeded)


# --- PlaidSynchronizer.sync_with_cursor --------------------------------------------


def test_full_sync_stores_item_balances_transactions_and_cursor(
    upstream: Any, db: Any, api: Any, fake_client: FakeLegacyClient
) -> None:
    t = txns(12)
    t[0]["pending"] = True
    fake_client.queue("item_get", item_get())
    fake_client.queue("accounts_balance_get", balances())
    fake_client.queue(
        "transactions_sync", page(t[:7], has_more=True, cursor="c1"), page(t[7:], cursor="c2")
    )
    s = synchronizer(upstream, db, api)
    s.sync(None, None, days_requested=730, fetch_balances=True)

    assert s.plaid_error is None
    item_id = item_get()["item"]["item_id"]
    assert rows(db, "select item_id, cursor from items") == [(item_id, "c2")]
    assert rows(db, "select count(*) from transactions") == [(12,)]
    assert rows(db, "select count(*) from balances") == [(len(balances()["accounts"]),)]
    assert s.counts.new == 12 and s.counts.new_pending == 1 and s.counts.archived == 0
    assert s.counts.accounts == len({x["account_id"] for x in t})
    stored = json.loads(rows(db, "select plaid_json from transactions limit 1")[0][0])
    assert stored["transaction_id"] == t[0]["transaction_id"]


def test_balances_skipped_unless_requested(
    upstream: Any, db: Any, api: Any, fake_client: FakeLegacyClient
) -> None:
    fake_client.queue("item_get", item_get())
    fake_client.queue("transactions_sync", page(txns(2)))
    s = synchronizer(upstream, db, api)
    s.sync(None, None, days_requested=730, fetch_balances=False)
    assert rows(db, "select count(*) from balances") == [(0,)]
    assert "accounts_balance_get" not in [e for e, _ in fake_client.calls]


def test_second_sync_uses_stored_cursor_and_upserts_modified(
    upstream: Any, db: Any, api: Any, fake_client: FakeLegacyClient
) -> None:
    t = txns(3)
    fake_client.queue("item_get", item_get())
    fake_client.queue("transactions_sync", page(t, cursor="c1"))
    synchronizer(upstream, db, api).sync(None, None, days_requested=730, fetch_balances=False)

    changed = copy.deepcopy(t[0])
    changed["name"] = "Changed at posting"
    fake_client.queues["transactions_sync"] = [page(modified=[changed], cursor="c2")]
    s = synchronizer(upstream, db, api)
    s.sync(None, None, days_requested=730, fetch_balances=False)
    assert fake_client.cursors()[-1] == "c1"
    assert rows(db, "select count(*) from transactions") == [(3,)]
    names = [json.loads(r[0])["name"] for r in rows(db, "select plaid_json from transactions")]
    assert "Changed at posting" in names
    assert rows(db, "select cursor from items") == [("c2",)]


def test_quirk_removed_transactions_are_not_archived(
    upstream: Any, db: Any, api: Any, fake_client: FakeLegacyClient
) -> None:
    # Archiving is commented out upstream. Replaced by F21 tombstones (removed_at).
    t = txns(2)
    fake_client.queue("item_get", item_get())
    fake_client.queue("transactions_sync", page(t, cursor="c1"))
    synchronizer(upstream, db, api).sync(None, None, days_requested=730, fetch_balances=False)
    fake_client.queues["transactions_sync"] = [page(removed=[t[0]["transaction_id"]], cursor="c2")]
    s = synchronizer(upstream, db, api)
    s.sync(None, None, days_requested=730, fetch_balances=False)
    assert s.counts.archived == 1
    assert rows(db, "select count(*) from transactions where archived is null") == [(2,)]


def test_quirk_not_ready_saves_empty_cursor_and_next_run_starts_over(
    upstream: Any, db: Any, api: Any, fake_client: FakeLegacyClient
) -> None:
    # Replaced (Implementation notes): keep the stored cursor when next_cursor is empty.
    not_ready = recorded("user_good", "transactions_sync")  # first recorded page: NOT_READY
    assert not_ready["next_cursor"] == "" and not_ready["added"] == []
    fake_client.queue("item_get", item_get())
    fake_client.queue("transactions_sync", not_ready)
    synchronizer(upstream, db, api).sync(None, None, days_requested=730, fetch_balances=False)
    assert rows(db, "select cursor from items") == [("",)]
    fake_client.queues["transactions_sync"] = [page(txns(1), cursor="c1")]
    synchronizer(upstream, db, api).sync(None, None, days_requested=730, fetch_balances=False)
    assert fake_client.cursors()[-1] is None


def test_quirk_writes_commit_row_by_row(
    upstream: Any, db: Any, api: Any, fake_client: FakeLegacyClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A crash mid-save leaves some rows committed and the cursor not advanced.
    # Replaced by N5 / rule 21: one transaction per bank, cursor in the same commit.
    t = txns(5)
    fake_client.queue("item_get", item_get())
    fake_client.queue("transactions_sync", page(t, cursor="c1"))
    original = db.save_transaction
    calls = {"n": 0}

    def flaky(tx: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            raise sqlite3.OperationalError("disk I/O error")
        original(tx)

    monkeypatch.setattr(db, "save_transaction", flaky)
    with pytest.raises(sqlite3.OperationalError):
        synchronizer(upstream, db, api).sync(None, None, days_requested=730, fetch_balances=False)
    assert rows(db, "select count(*) from transactions") == [(2,)]
    assert rows(db, "select cursor from items") == [(None,)]


def test_item_login_required_is_recorded_not_raised(
    upstream: Any, db: Any, api: Any, fake_client: FakeLegacyClient
) -> None:
    fake_client.queue("item_get", LegacyApiException(400, "ITEM_LOGIN_REQUIRED"))
    s = synchronizer(upstream, db, api)
    s.sync(None, None, days_requested=730, fetch_balances=False)
    assert isinstance(s.plaid_error, upstream.plaidapi.PlaidError)
    assert rows(db, "select count(*) from items") == [(0,)]


# --- account filter (config `accounts =`) --------------------------------------------


def test_included_accounts_by_mask_filter_transactions_and_balances(
    upstream: Any,
    db: Any,
    api: Any,
    fake_client: FakeLegacyClient,
    capsys: pytest.CaptureFixture[str],
) -> None:
    accts = balances()["accounts"]
    keep = accts[0]
    t = [x for x in txns(80) if x["account_id"] == keep["account_id"]][:3]
    other = [x for x in txns(80) if x["account_id"] != keep["account_id"]][:3]
    assert t and other
    fake_client.queue("item_get", item_get())
    fake_client.queue("accounts_balance_get", balances())
    fake_client.queue("transactions_sync", page(t + other, cursor="c1"))
    s = synchronizer(upstream, db, api, included=[keep["mask"], "9999"])
    s.sync(None, None, days_requested=730, fetch_balances=True)
    stored = {r[0] for r in rows(db, "select account_id from transactions")}
    assert stored == {keep["account_id"]}
    assert rows(db, "select count(*) from balances") == [(1,)]
    assert "configured account [9999] matched nothing" in capsys.readouterr().err


def test_long_account_id_is_honoured_without_matching_balance(
    upstream: Any, db: Any, api: Any
) -> None:
    s = synchronizer(upstream, db, api, included=["x" * 20])
    s.resolve_included_accounts([])
    assert s.allowed_account_ids == {"x" * 20}


# --- investments -------------------------------------------------------------------


def test_investments_skipped_without_consent(
    upstream: Any, db: Any, api: Any, fake_client: FakeLegacyClient
) -> None:
    # Sandbox /item/get omits consented_products, so upstream never syncs investments there.
    assert "consented_products" not in recorded(USER, "item_get")["item"]
    fake_client.queue("item_get", item_get())
    fake_client.queue("transactions_sync", page(cursor="c1"))
    s = synchronizer(upstream, db, api)
    s.sync(None, None, days_requested=730, fetch_balances=False)
    assert s.investment_counts is None
    assert not [e for e, _ in fake_client.calls if e.startswith("investments")]


def test_investments_synced_when_consented(
    upstream: Any, db: Any, api: Any, fake_client: FakeLegacyClient
) -> None:
    inv = recorded("user_good", "investments_transactions_get")
    hold = recorded("user_good", "investments_holdings_get")
    inv["total_investment_transactions"] = len(inv["investment_transactions"])
    fake_client.queue("item_get", item_get(consented=["investments"]))
    fake_client.queue("transactions_sync", page(cursor="c1"))
    fake_client.queue("investments_transactions_get", inv)
    fake_client.queue("investments_holdings_get", hold)
    s = synchronizer(upstream, db, api)
    s.sync(None, None, days_requested=730, fetch_balances=False)
    assert s.investment_error is None
    assert s.investment_counts == (len(inv["investment_transactions"]), len(hold["holdings"]))
    assert rows(db, "select count(*) from holdings") == [(len(hold["holdings"]),)]


def test_investment_error_kept_separate_from_cash_sync(
    upstream: Any, db: Any, api: Any, fake_client: FakeLegacyClient
) -> None:
    fake_client.queue("item_get", item_get(consented=["investments"]))
    fake_client.queue("transactions_sync", page(txns(2), cursor="c1"))
    fake_client.queue("investments_transactions_get", LegacyApiException(400, "PRODUCT_NOT_READY"))
    s = synchronizer(upstream, db, api)
    s.sync(None, None, days_requested=730, fetch_balances=False)
    assert s.plaid_error is None and s.investment_error is not None
    assert rows(db, "select count(*) from transactions") == [(2,)]
    assert rows(db, "select cursor from items") == [("c1",)]


# --- Link token and config -----------------------------------------------------------


def test_link_token_for_new_item(api: Any, fake_client: FakeLegacyClient) -> None:
    fake_client.queue("link_token_create", {"link_token": "link-sandbox-REDACTED"})
    assert (
        api.get_link_token(days_requested=730, additional_consented_products=["investments"])
        == "link-sandbox-REDACTED"
    )
    _, kw = fake_client.calls[0]
    assert kw["client_name"] == "plaid-sync"
    assert [c.args for c in kw["country_codes"]] == [("US",)]
    assert [p.args for p in kw["products"]] == [("transactions",)]
    assert kw["transactions"].kwargs == {"days_requested": 730}
    assert [p.args for p in kw["additional_consented_products"]] == [("investments",)]
    assert "redirect_uri" not in kw and "access_token" not in kw


def test_link_token_update_mode_omits_products(api: Any, fake_client: FakeLegacyClient) -> None:
    fake_client.queue("link_token_create", {"link_token": "link-sandbox-REDACTED"})
    api.get_link_token(access_token="access-sandbox-REDACTED")
    _, kw = fake_client.calls[0]
    assert kw["access_token"] == "access-sandbox-REDACTED" and "products" not in kw


def test_config_defaults_and_per_account_settings(upstream: Any, tmp_path: Path) -> None:
    ini = tmp_path / "c.ini"
    ini.write_text(
        "[PLAID]\nclient_id = x\nsecret = y\nenvironment = sandbox\n"
        "[plaid-sync]\ndbfile = t.db\nadditional_consented_products = liabilities\n"
        "[Brokerage]\naccess_token = a\nadditional_consented_products = investments\n"
        "accounts = 8695, 6200\n"
        "[Off]\naccess_token = b\ndisabled = true\n",
        encoding="utf-8",
    )
    cfg = upstream.config.Config(str(ini))
    assert cfg.get_days_requested() == 730
    assert cfg.get_additional_consented_products("Brokerage") == ["investments"]
    assert cfg.get_additional_consented_products("Other") == ["liabilities"]
    assert cfg.get_included_accounts("Brokerage") == ["8695", "6200"]
    assert cfg.get_enabled_accounts() == ["Brokerage"]


def test_quirk_amounts_are_floats(upstream: Any) -> None:
    # Replaced by rule 11: integer minor units parsed from the exact decimal text.
    t = upstream.plaidapi.Transaction(txns(1)[0])
    assert isinstance(t.amount, float)
