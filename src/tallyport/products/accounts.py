# SPDX-License-Identifier: Apache-2.0
"""Accounts and balances from /accounts/get (phase 1, every run).

Not a registered product (item_products lists only transactions, liabilities,
investments and recurring): the sync engine runs it as the fixed first step of
every bank, with /item/get. Balances come from /accounts/get (cached by Plaid,
no per-call fee), never /accounts/balance/get (plan: transactions sync notes).

Accounts rows are written for every account Plaid returns, so the Connections tab
can list an excluded account and include it again; an excluded account's
balances, like its transactions, are never written (F12).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any

from tallyport.contracts.products import (
    DueContext,
    ErrorAction,
    FieldMap,
    ItemContext,
    NormalizedBatch,
    Phase,
    TableMap,
)
from tallyport.contracts.provider import ConnectionProvider, RawResponse
from tallyport.products.base import (
    RAW_FIELDS,
    Clock,
    base_ctx,
    build_rows,
    local_now,
    resolve_currency,
    unknown_fields,
)

ACCOUNTS_TABLE = TableMap(
    table="accounts",
    rows_path="$.accounts[*]",
    key=("account_id",),
    fields=(
        FieldMap("account_id", "$.account_id", "TEXT", "text", required=True),
        FieldMap("item_id", "@item_id", "TEXT", "text", required=True),
        FieldMap("name", "$.name", "TEXT", "text_or_empty"),
        FieldMap("official_name", "$.official_name", "TEXT", "text"),
        FieldMap("mask", "$.mask", "TEXT", "text"),
        FieldMap("type", "$.type", "TEXT", "text_or_empty"),
        FieldMap("subtype", "$.subtype", "TEXT", "text"),
        *RAW_FIELDS,
    ),
)

BALANCES_TABLE = TableMap(
    table="balances",
    rows_path="$.accounts[*]",
    key=("account_id", "as_of_date"),
    fields=(
        FieldMap("account_id", "$.account_id", "TEXT", "text", required=True),
        FieldMap("as_of_date", "@as_of_date", "TEXT", required=True),
        FieldMap("fetched_at", "@fetched_at", "TEXT", required=True),
        FieldMap("current_minor", "$.balances.current", "INTEGER", "decimal_to_minor"),
        FieldMap("available_minor", "$.balances.available", "INTEGER", "decimal_to_minor"),
        FieldMap("limit_minor", "$.balances.limit", "INTEGER", "decimal_to_minor"),
        FieldMap("currency", "@currency", "TEXT", required=True),
        FieldMap("currency_exponent", "@currency_exponent", "INTEGER", required=True),
        *RAW_FIELDS,
    ),
)


def account_currencies(raw: RawResponse) -> dict[str, tuple[str, bool]]:
    """account_id -> (currency, is_unofficial) from any response carrying `accounts`."""
    out: dict[str, tuple[str, bool]] = {}
    for acct in raw.data.get("accounts") or ():
        bal = acct.get("balances") or {}
        iso, unofficial = bal.get("iso_currency_code"), bal.get("unofficial_currency_code")
        if iso:
            out[str(acct.get("account_id"))] = (str(iso).upper(), False)
        elif unofficial:
            out[str(acct.get("account_id"))] = (str(unofficial).upper(), True)
    return out


def account_ids(raw: RawResponse) -> set[str]:
    return {str(a["account_id"]) for a in raw.data.get("accounts") or () if a.get("account_id")}


def _same(ctx: Mapping[str, Any], obj: Mapping[str, Any]) -> Mapping[str, Any]:
    return ctx


def _balance_ctx(ctx: Mapping[str, Any], obj: Mapping[str, Any]) -> Mapping[str, Any]:
    bal = obj.get("balances") or {}
    return dict(ctx) | resolve_currency(
        bal.get("iso_currency_code"), bal.get("unofficial_currency_code")
    )


class AccountsModule:
    name = "accounts"
    phase = Phase.FRESH
    status_label = "step.accounts"
    default_weight_ms = 800
    tables: Sequence[TableMap] = (ACCOUNTS_TABLE, BALANCES_TABLE)
    errors: Mapping[str, ErrorAction] = {}

    def __init__(self, clock: Clock = local_now) -> None:
        self._clock = clock

    def due(self, item: ItemContext, ctx: DueContext) -> bool:
        return True

    def fetch(
        self,
        provider: ConnectionProvider,
        item: ItemContext,
        should_cancel: Callable[[], bool],
        on_page: Callable[[int, bool], None],
    ) -> list[RawResponse]:
        resp = provider.get_accounts(item.access_token)
        on_page(1, False)
        return [resp]

    def normalize(self, item: ItemContext, raw: list[RawResponse]) -> NormalizedBatch:
        batch = NormalizedBatch(product=self.name, raw=list(raw))
        now = self._clock()
        accounts: list[Mapping[str, Any]] = []
        balances: list[Mapping[str, Any]] = []
        for resp in raw:
            ctx = base_ctx(item, resp, now)
            accounts += build_rows(ACCOUNTS_TABLE, resp, partial(_same, ctx))
            balances += build_rows(
                BALANCES_TABLE, resp, partial(_balance_ctx, ctx), item.excluded_account_ids
            )
        batch.rows = {"accounts": accounts, "balances": balances}
        batch.unknown_fields = unknown_fields(raw)
        return batch


__all__ = [
    "ACCOUNTS_TABLE",
    "BALANCES_TABLE",
    "AccountsModule",
    "account_currencies",
    "account_ids",
]
