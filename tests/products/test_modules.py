# SPDX-License-Identifier: Apache-2.0
"""Product modules on recorded Sandbox responses: fetch (paging, restarts, cancel),
normalize (rows that fit the schema, exact money, excluded accounts, tombstones,
windows, recurring flags) and the due-schedule."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import pytest

from tallyport.contracts.products import (
    ErrorAction,
    Phase,
    ProductModule,
    ProductState,
)
from tallyport.contracts.provider import ProviderError, RawResponse
from tallyport.products import ACCOUNTS, REGISTRY, build_registry, investments
from tallyport.products.accounts import AccountsModule, account_currencies, account_ids
from tallyport.products.base import (
    Cancelled,
    InvestmentHistory,
    NoLookups,
    action_for,
    resolve_currency,
    unknown_fields,
)
from tallyport.products.investments import InvestmentsModule, window_for
from tallyport.products.liabilities import LiabilitiesModule
from tallyport.products.recurring import RecurringModule
from tallyport.products.transactions import MAX_PAGINATION_RESTARTS, TransactionsModule
from tallyport.storage.migrations import m0001_initial
from tallyport.testing.fakes import FakeProvider
from tests.products.helpers import NOW, RECORDED, clock, due_ctx, item, never, noop, raw, recorded

SCHEMA = {t.name: t for t in m0001_initial.SCHEMA.tables}
# Columns the single writer fills (run stamps, keys it owns, tombstones, closures).
WRITER_FILLED = {
    "added_run_id",
    "changed_run_id",
    "account_key",
    "seen_run_id",
    "removed_at",
    "removed_run_id",
    "replaced_by_account_id",
    "closed_at",
    "first_seen_at",
    "last_changed_at",
    "history_id",
    "notice_id",
    "run_id",
    "read_at",
}


def check_rows(table: str, rows: list[Mapping[str, Any]]) -> None:
    """Every row fits the STRICT table: known columns, NOT NULL ones present, no floats."""
    cols = {c.name: c for c in SCHEMA[table].cols}
    for row in rows:
        assert set(row) <= set(cols), (table, set(row) - set(cols))
        for name, col in cols.items():
            if "NOT NULL" in col.constraint and "DEFAULT" not in col.constraint:
                if name in WRITER_FILLED:
                    continue
                assert row.get(name) is not None, (table, name)
        for name, value in row.items():
            assert not isinstance(value, float), (table, name)
            if cols[name].type == "INTEGER" and value is not None:
                assert isinstance(value, int), (table, name, value)
            if cols[name].type == "TEXT" and value is not None:
                assert isinstance(value, str), (table, name, value)


def check_plaid_json(rows: list[Mapping[str, Any]]) -> None:
    for row in rows:
        obj = json.loads(row["plaid_json"], parse_float=Decimal)
        assert isinstance(obj, dict)
        assert row["plaid_api_version"] == "2020-09-14"


# --- registry -----------------------------------------------------------------------------


def test_registry_modules_follow_the_contract() -> None:
    names = [m.name for m in REGISTRY]
    assert names == ["transactions", "liabilities", "investments", "recurring"]
    known_products = set(
        next(c for c in SCHEMA["item_products"].cols if c.name == "product").values.split(",")
    )
    for m in (*REGISTRY, ACCOUNTS):
        assert isinstance(m, ProductModule)
        assert m.status_label and m.default_weight_ms > 0
        for t in m.tables:
            assert t.table in SCHEMA, t.table
            cols = {c.name for c in SCHEMA[t.table].cols}
            assert {f.column for f in t.fields} <= cols, t.table
            assert set(t.key) <= {f.column for f in t.fields}
    assert set(names) == known_products
    assert REGISTRY[0].phase is Phase.FRESH
    assert all(m.phase is Phase.DETAIL for m in REGISTRY[1:])
    assert len(build_registry(clock)) == 4


# --- accounts ------------------------------------------------------------------------------


def test_accounts_and_balances() -> None:
    resp = recorded("user_good", "04")
    excluded = resp.data["accounts"][1]["account_id"]
    batch = AccountsModule(clock).normalize(
        item(excluded_account_ids=frozenset({excluded})), [resp]
    )
    accounts, balances = batch.rows["accounts"], batch.rows["balances"]
    assert len(accounts) == 14  # every account, so an excluded one can be included again
    assert len(balances) == 13 and excluded not in {b["account_id"] for b in balances}
    check_rows("accounts", accounts)
    check_rows("balances", balances)
    check_plaid_json(accounts)
    first = balances[0]
    assert first["current_minor"] == 11000 and first["available_minor"] == 10000
    assert first["as_of_date"] == "2026-12-15"
    assert first["fetched_at"] == "2026-12-15T14:30:00Z"
    assert first["currency"] == "USD" and first["currency_exponent"] == 2
    assert batch.unknown_fields == []
    assert account_ids(resp) == {a["account_id"] for a in accounts}
    assert set(account_currencies(resp).values()) == {("USD", False)}


def test_sub_cent_and_unofficial_balances() -> None:
    resp = raw(
        "/accounts/get",
        {
            "accounts": [
                {
                    "account_id": "a1",
                    "name": "x",
                    "type": "depository",
                    "balances": {"current": Decimal("23631.9805"), "iso_currency_code": "cad"},
                },
                {
                    "account_id": "a2",
                    "name": "btc",
                    "type": "investment",
                    "balances": {
                        "current": Decimal("0.12345678"),
                        "unofficial_currency_code": "BTC",
                    },
                },
            ],
            "item": {"new_field": 1},
        },
    )
    batch = AccountsModule(clock).normalize(item(), [resp])
    cad, btc = batch.rows["balances"]
    assert (cad["current_minor"], cad["currency"]) == (2363198, "CAD")
    assert (btc["current_minor"], btc["currency"], btc["currency_exponent"]) == (12345678, "BTC", 8)
    assert ("/accounts/get", "$.item.new_field") in batch.unknown_fields
    assert account_currencies(resp) == {"a1": ("CAD", False), "a2": ("BTC", True)}


def test_accounts_fetch() -> None:
    fake = FakeProvider.from_recorded(RECORDED / "user_good")
    pages: list[tuple[int, bool]] = []
    out = AccountsModule(clock).fetch(fake, item(), never, lambda n, m: pages.append((n, m)))
    assert [r.endpoint for r in out] == ["/accounts/get"] and pages == [(1, False)]
    assert AccountsModule().due(item(), due_ctx())


# --- transactions --------------------------------------------------------------------------


def test_transactions_on_recorded_sandbox() -> None:
    fake = FakeProvider.from_recorded(RECORDED / "user_good")
    module = TransactionsModule(clock)
    # First call: empty next_cursor, data not ready: keep the stored cursor.
    first = module.fetch(fake, item(), never, noop)
    assert len(first) == 1
    batch = module.normalize(item(), first)
    assert batch.cursor is None and batch.rows["transactions"] == []
    assert module.item_fields(item(), first) == {"transactions_update_status": "NOT_READY"}
    # Next run: the data.
    pages = module.fetch(fake, item(), never, noop)
    batch = module.normalize(item(), pages)
    rows = batch.rows["transactions"]
    assert len(rows) == 16
    assert batch.cursor and batch.cursor.startswith("CAES")
    check_rows("transactions", rows)
    check_plaid_json(rows)
    uber = next(r for r in rows if r["transaction_id"] == "8gkkpVKn65Clx15735WXC8dEeBNknAtWX3Moe")
    assert uber["amount_minor"] == 540 and uber["pending"] == 0
    assert uber["category_primary"] == "TRANSPORTATION"
    assert uber["counterparty_name"] == "Uber"
    assert json.loads(uber["plaid_json"])["amount"] == 5.4
    assert module.counts(pages) == (16, 0, 0)
    assert module.item_fields(item(), pages) == {
        "transactions_update_status": "INITIAL_UPDATE_COMPLETE"
    }
    assert batch.unknown_fields == []
    sent = fake.calls_to("/transactions/sync")
    assert [c.args["cursor"] for c in sent] == [None, None] and sent[0].args["count"] == 500


def test_transactions_dynamic_volume() -> None:
    resp = recorded("user_transactions_dynamic", "07")
    batch = TransactionsModule(clock).normalize(item(), [resp])
    assert len(batch.rows["transactions"]) == 392
    check_rows("transactions", batch.rows["transactions"])


def _page(
    added: list[Any], removed: list[Any], cursor: str, more: bool, **kw: Any
) -> dict[str, Any]:
    return {
        "added": added,
        "modified": kw.get("modified", []),
        "removed": removed,
        "next_cursor": cursor,
        "has_more": more,
        "transactions_update_status": "HISTORICAL_UPDATE_COMPLETE",
        "request_id": f"r-{cursor}",
    }


def _txn(
    tid: str, account: str = "acc1", amount: str = "10.00", pending: bool = False
) -> dict[str, Any]:
    return {
        "transaction_id": tid,
        "account_id": account,
        "date": "2026-12-01",
        "name": "Shop",
        "amount": Decimal(amount),
        "iso_currency_code": "USD",
        "pending": pending,
    }


def test_pages_are_collected_then_applied_as_one_unit() -> None:
    """Pending-to-posted across pages: the pending twin is removed on page 2, the posted
    one added on page 1; a transaction removed then re-added keeps its last word."""
    fake = FakeProvider(
        {
            "/transactions/sync": [
                _page([_txn("posted"), _txn("gone-later"), _txn("excl", "acc-x")], [], "c1", True),
                _page(
                    [],
                    [
                        {"transaction_id": "pending1", "account_id": "acc1"},
                        {"transaction_id": "gone-later", "account_id": "acc1"},
                    ],
                    "c2",
                    True,
                    modified=[_txn("posted", amount="12.50")],
                ),
                _page(
                    [_txn("back")], [{"transaction_id": "back", "account_id": "acc1"}], "c3", True
                ),
                _page([_txn("back")], [], "c4", False),
            ]
        },
        repeat_last=False,
    )
    module = TransactionsModule(clock)
    seen: list[tuple[int, bool]] = []
    ctx = item(cursor="c0", excluded_account_ids=frozenset({"acc-x"}))
    pages = module.fetch(fake, ctx, never, lambda n, m: seen.append((n, m)))
    assert [c.args["cursor"] for c in fake.calls] == ["c0", "c1", "c2", "c3"]
    assert seen == [(1, True), (2, True), (3, True), (4, False)]
    batch = module.normalize(ctx, pages)
    rows = {r["transaction_id"]: r for r in batch.rows["transactions"]}
    assert set(rows) == {"posted", "back"}
    assert rows["posted"]["amount_minor"] == 1250
    assert batch.tombstones == {"transactions": ["pending1", "gone-later"]}
    assert batch.cursor == "c4"
    assert module.counts(pages) == (5, 1, 3)


def test_mutation_during_pagination_restarts_from_the_loop_cursor() -> None:
    mutation = ProviderError("/transactions/sync", "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION")
    fake = FakeProvider(
        {
            "/transactions/sync": [
                _page([_txn("a")], [], "c1", True),
                mutation,
                _page([_txn("a2")], [], "c1b", True),
                _page([_txn("b")], [], "c2", False),
            ]
        },
        repeat_last=False,
    )
    module = TransactionsModule(clock)
    pages = module.fetch(fake, item(cursor="c0"), never, noop)
    assert [c.args["cursor"] for c in fake.calls] == ["c0", "c1", "c0", "c1b"]
    batch = module.normalize(item(cursor="c0"), pages)
    assert {r["transaction_id"] for r in batch.rows["transactions"]} == {"a2", "b"}


def test_restarts_are_bounded_and_other_errors_propagate() -> None:
    mutation = ProviderError("/transactions/sync", "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION")
    fake = FakeProvider({"/transactions/sync": [mutation]}, repeat_last=True)
    with pytest.raises(ProviderError):
        TransactionsModule(clock).fetch(fake, item(), never, noop)
    assert len(fake.calls) == MAX_PAGINATION_RESTARTS + 1
    login = ProviderError("/transactions/sync", "ITEM_LOGIN_REQUIRED")
    fake = FakeProvider({"/transactions/sync": [login]})
    with pytest.raises(ProviderError):
        TransactionsModule(clock).fetch(fake, item(), never, noop)
    assert len(fake.calls) == 1


def test_cancel_between_pages() -> None:
    fake = FakeProvider({"/transactions/sync": [_page([_txn("a")], [], "c1", True)]})
    flags = iter([False, True])
    with pytest.raises(Cancelled):
        TransactionsModule(clock).fetch(fake, item(), lambda: next(flags), noop)
    assert len(fake.calls) == 1


def test_transactions_unknown_fields_and_removed_paths() -> None:
    page = _page(
        [],
        [{"transaction_id": "t", "account_id": "a"}],
        "c",
        False,
        modified=[_txn("m") | {"brand_new": 1}],
    )
    batch = TransactionsModule(clock).normalize(item(), [raw("/transactions/sync", page)])
    assert batch.unknown_fields == [("/transactions/sync", "$.modified[].brand_new")]


# --- liabilities ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("subtype", "kind"),
    [("home equity", "home_equity"), ("line of credit", "other"), ("auto", "auto"), ("x", "other")],
)
def test_loan_type_from_the_account_subtype(subtype: str, kind: str) -> None:
    """R5 (M4b): a line of credit is not a home-equity loan."""
    from tallyport.products.liabilities import _ctx_for

    accounts = {"a1": {"subtype": subtype, "balances": {"iso_currency_code": "USD"}}}
    assert _ctx_for({}, accounts, None, {"account_id": "a1"})["loan_type"] == kind


def test_liabilities_on_recorded_sandbox() -> None:
    resp = recorded("user_good", "09")
    module = LiabilitiesModule(clock)
    fake = FakeProvider.from_recorded(RECORDED / "user_good")
    assert module.fetch(fake, item(), never, noop)[0].endpoint == "/liabilities/get"
    batch = module.normalize(item(), [resp])
    credit, loans = batch.rows["liabilities_credit"], batch.rows["liabilities_loans"]
    check_rows("liabilities_credit", credit)
    check_rows("liabilities_loans", loans)
    check_plaid_json(credit + loans)
    card = next(r for r in credit if r["account_id"].startswith("EJ559E"))
    assert card["statement_balance_minor"] == 170877
    assert card["minimum_payment_minor"] == 2000
    assert card["purchase_apr_percent"] == "12.5"
    assert card["is_overdue"] == 0
    assert len(json.loads(card["aprs_json"])) == 4
    kinds = sorted(r["loan_type"] for r in loans)
    assert kinds == ["auto", "home_equity", "mortgage", "student"]
    mortgage = next(r for r in loans if r["loan_type"] == "mortgage")
    assert mortgage["interest_rate_percent"] == "3.99"
    assert mortgage["next_payment_amount_minor"] == 314154
    assert mortgage["payoff_date"] == "2045-07-31"
    student = next(r for r in loans if r["loan_type"] == "student")
    assert student["interest_rate_percent"] == "5.25"
    assert student["payoff_date"] == "2032-07-28"
    assert batch.unknown_fields == []
    excl = frozenset({card["account_id"]})
    batch = module.normalize(item(excluded_account_ids=excl), [resp])
    assert card["account_id"] not in {r["account_id"] for r in batch.rows["liabilities_credit"]}


def test_liabilities_errors_and_due() -> None:
    module = LiabilitiesModule(clock)
    assert action_for(module.errors, "NO_LIABILITY_ACCOUNTS") is ErrorAction.NOT_APPLICABLE
    assert action_for(module.errors, "ADDITIONAL_CONSENT_REQUIRED") is ErrorAction.NOT_APPLICABLE
    today = NOW - dt.timedelta(hours=1)
    yesterday = NOW - dt.timedelta(days=1)
    assert module.due(item(), due_ctx())  # never succeeded
    assert module.due(item(last_success=yesterday), due_ctx())
    assert not module.due(item(last_success=today), due_ctx())
    assert module.due(item(last_success=today), due_ctx(sync_now=True))
    na = item(product_state=ProductState.NOT_APPLICABLE)
    assert not module.due(na, due_ctx(sync_now=True))
    off = item(product_state=ProductState.NOT_ENABLED)
    assert not module.due(off, due_ctx()) and module.due(off, due_ctx(sync_now=True))
    assert module.due(
        item(product_state=ProductState.NOT_READY, last_success=today), due_ctx(sync_now=True)
    )


# --- investments ---------------------------------------------------------------------------


def _inv_page(start: int, n: int, total: int) -> dict[str, Any]:
    return {
        "accounts": [
            {"account_id": "inv1", "type": "investment"},
            {"account_id": "inv2", "type": "investment"},
            {"account_id": "chk", "type": "depository"},
        ],
        "investment_transactions": [
            {
                "investment_transaction_id": f"it{i}",
                "account_id": "inv1" if i % 2 else "inv2",
                "date": "2026-12-01",
                "name": "BUY",
                "type": "buy",
                "amount": Decimal("100.005"),
                "quantity": Decimal("1.5"),
                "price": Decimal("66.67"),
                "fees": 0,
                "iso_currency_code": "USD",
                "security_id": "s1",
            }
            for i in range(start, start + n)
        ],
        "securities": [
            {
                "security_id": "s1",
                "name": "S",
                "close_price": Decimal("1.23"),
                "iso_currency_code": "USD",
            }
        ],
        "total_investment_transactions": total,
        "request_id": f"r{start}",
    }


def test_investments_on_recorded_sandbox() -> None:
    fake = FakeProvider.from_recorded(RECORDED / "user_good")
    fake.script(
        "/investments/transactions/get",
        _inv_page(0, 500, 1170) | {"accounts": []},
    )
    module = InvestmentsModule(clock)
    out = module.fetch(fake, item(), never, noop)
    batch = module.normalize(item(), out)
    holdings = batch.rows["investment_holdings"]
    assert len(holdings) == 13
    check_rows("investment_holdings", holdings)
    check_rows("securities", batch.rows["securities"])
    check_rows("investment_transactions", batch.rows["investment_transactions"])
    check_plaid_json(holdings + batch.rows["investment_transactions"])
    h = holdings[0]
    assert (
        h["quantity"] == "0.01" and h["institution_value_minor"] == 1 and h["cost_basis_minor"] == 1
    )
    assert len(batch.rows["securities"]) == 14  # 13 recorded + the scripted one
    assert batch.unknown_fields == [] or all(
        e.startswith("/investments") for e, _ in batch.unknown_fields
    )


def test_investment_transactions_page_by_offset_and_replace_the_window() -> None:
    fake = FakeProvider(
        {
            "/investments/holdings/get": [{"holdings": [], "securities": [], "accounts": []}],
            "/investments/transactions/get": [
                _inv_page(0, 500, 1170),
                _inv_page(500, 500, 1170),
                _inv_page(1000, 170, 1170),
            ],
        },
        repeat_last=False,
    )
    module = InvestmentsModule(clock)
    first = item(first_run=True, excluded_account_ids=frozenset({"inv2"}))
    seen: list[tuple[int, bool]] = []
    out = module.fetch(fake, first, never, lambda n, m: seen.append((n, m)))
    calls = fake.calls_to("/investments/transactions/get")
    assert [c.args["offset"] for c in calls] == [0, 500, 1000]
    assert calls[0].args["start_date"] == dt.date(2024, 12, 15)
    assert calls[0].args["end_date"] == dt.date(2026, 12, 15)
    assert seen[-1] == (4, False)
    batch = module.normalize(first, out)
    rows = batch.rows["investment_transactions"]
    assert len(rows) == 585 and all(r["account_id"] == "inv1" for r in rows)
    assert rows[0]["amount_minor"] == 10000  # 100.005 half-to-even
    assert rows[0]["quantity"] == "1.5" and rows[0]["price"] == "66.67"
    (win,) = batch.windows
    assert win.table == "investment_transactions"
    assert win.account_ids == frozenset({"inv1"})
    assert (win.start, win.end) == (dt.date(2024, 12, 15), dt.date(2026, 12, 15))


FULL = dt.date(2024, 12, 15)  # 730 days before NOW
ROLLING = dt.date(2026, 11, 15)  # 30 days before NOW


class History:
    def __init__(self, history: InvestmentHistory | None) -> None:
        self.history = history

    def account_currency(self, item_id: str, account_id: str) -> tuple[str, bool] | None:
        return None

    def investment_history(self, item_id: str) -> InvestmentHistory | None:
        return self.history


def test_investments_keep_the_full_window_until_history_stops_moving() -> None:
    day = dt.timedelta(days=1)
    today_run = NOW - dt.timedelta(hours=1)
    # First link: nothing stored, never succeeded.
    assert window_for(item(), NOW.date()).start_date == FULL
    # A success yesterday, but no investment transactions stored yet: keep asking.
    assert window_for(item(last_success=NOW - day), NOW.date()).start_date == FULL
    # The earliest row arrived in the last successful run (same day): still moving.
    moving = InvestmentHistory("2025-06-01", NOW - day)
    assert window_for(item(last_success=NOW - day), NOW.date(), moving).start_date == FULL
    # Earliest stored yesterday; today's full-window run found nothing older.
    stable = InvestmentHistory("2025-06-01", NOW - day)
    assert window_for(item(last_success=today_run), NOW.date(), stable).start_date == ROLLING
    # Earlier history appeared today (earliest moved, stored today): full again.
    moved = InvestmentHistory("2024-12-20", today_run)
    assert window_for(item(last_success=today_run), NOW.date(), moved).start_date == FULL
    # The module asks the lookups, in fetch and in normalize.
    fake = FakeProvider(
        {
            "/investments/holdings/get": [{"holdings": []}],
            "/investments/transactions/get": [_inv_page(0, 1, 1)],
        }
    )
    module = InvestmentsModule(clock, History(stable))
    module.fetch(fake, item(last_success=today_run), never, noop)
    assert fake.calls_to("/investments/transactions/get")[0].args["start_date"] == ROLLING
    module = InvestmentsModule(clock, History(None))
    batch = module.normalize(
        item(last_success=today_run), [raw("/investments/transactions/get", _inv_page(0, 1, 1))]
    )
    assert batch.windows[0].start == FULL


def test_investments_rolling_window_and_page_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    later = item(last_success=NOW - dt.timedelta(days=1))
    monkeypatch.setattr(investments, "MAX_PAGES", 1)
    fake = FakeProvider(
        {
            "/investments/holdings/get": [{"holdings": []}],
            "/investments/transactions/get": [_inv_page(0, 500, 1170)],
        }
    )
    module = InvestmentsModule(clock)
    out = module.fetch(fake, later, never, noop)
    batch = module.normalize(later, out)
    assert batch.windows == []  # a partly fetched window tombstones nothing
    flags = iter([True])
    with pytest.raises(Cancelled):
        module.fetch(fake, later, lambda: next(flags), noop)


def test_investments_due_and_errors() -> None:
    module = InvestmentsModule(clock)
    assert action_for(module.errors, "NO_INVESTMENT_ACCOUNTS") is ErrorAction.NOT_APPLICABLE
    assert action_for(module.errors, "PRODUCT_NOT_READY") is ErrorAction.RETRY_NEXT_RUN
    assert module.due(item(), due_ctx())
    # normalize without a fetch (rebuild path) recomputes the window
    batch = module.normalize(item(), [raw("/investments/transactions/get", _inv_page(0, 1, 1))])
    assert batch.windows and batch.windows[0].end == NOW.date()


# --- recurring -----------------------------------------------------------------------------


class Lookups:
    def account_currency(self, item_id: str, account_id: str) -> tuple[str, bool] | None:
        return ("CAD", False)


def test_recurring_streams_only_the_writer_keeps_history() -> None:
    resp = recorded("user_good", "08")
    module = RecurringModule(clock, Lookups())
    fake = FakeProvider.from_recorded(RECORDED / "user_good")
    assert module.fetch(fake, item(), never, noop)[0].endpoint == "/transactions/recurring/get"
    batch = module.normalize(item(), [resp])
    assert set(batch.rows) == {"recurring_streams"}  # history and notices: the writer's
    streams = batch.rows["recurring_streams"]
    assert len(streams) == 8
    check_rows("recurring_streams", streams)
    check_plaid_json(streams)
    assert not any("first_seen_at" in s or "last_changed_at" in s for s in streams)
    assert {s["direction"] for s in streams} == {"inflow", "outflow"}
    assert all(s["currency"] == "CAD" for s in streams)  # no code in Sandbox: the account's
    payment = next(s for s in streams if s["stream_id"] == "zvQQmxKjJgcX3e5Br5EZCKQbPQgExBCoWyVr6")
    assert payment["average_amount_minor"] == 207850
    assert len(json.loads(payment["transaction_ids_json"])) == 24


def test_recurring_due_errors_and_excluded() -> None:
    module = RecurringModule(clock)
    today = NOW - dt.timedelta(hours=1)
    assert not module.due(item(last_success=today), due_ctx())
    assert module.due(item(last_success=today), due_ctx(new_transactions_this_run=True))
    assert action_for(module.errors, "INVALID_PRODUCT") is ErrorAction.NOT_ENABLED
    assert action_for(module.errors, "PRODUCT_NOT_ENABLED") is ErrorAction.NOT_ENABLED
    resp = recorded("user_good", "08")
    accts = {s["account_id"] for s in resp.data["outflow_streams"] + resp.data["inflow_streams"]}
    batch = module.normalize(item(excluded_account_ids=frozenset(accts)), [resp])
    assert batch.rows["recurring_streams"] == []
    # no lookups: currency falls back to USD
    batch = RecurringModule(clock).normalize(item(), [resp])
    assert {s["currency"] for s in batch.rows["recurring_streams"]} == {"USD"}


# --- base ----------------------------------------------------------------------------------


def test_base_helpers() -> None:
    assert resolve_currency("usd", None) == {"currency": "USD", "currency_exponent": 2}
    assert resolve_currency(None, "ETH")["currency_exponent"] == 8
    assert resolve_currency(None, None, ("JPY", False)) == {
        "currency": "JPY",
        "currency_exponent": 0,
    }
    assert resolve_currency(None, None)["currency"] == "USD"
    assert NoLookups().account_currency("i", "a") is None
    assert action_for({}, "SOMETHING_NEW") is ErrorAction.BUG
    unknown_endpoint = RawResponse("/new/endpoint", "{}", {"x": 1}, None, 200, 0)
    assert unknown_fields([unknown_endpoint]) == []
