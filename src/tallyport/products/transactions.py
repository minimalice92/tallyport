# SPDX-License-Identifier: Apache-2.0
"""Transactions through /transactions/sync (phase 1, every run).

Plan, Implementation notes (transactions sync and data semantics):
- count 500, original description, personal finance categories v2;
- every page is collected while has_more, then the whole update is one batch with
  the new cursor (the pending twin arrives in `removed`, the posted one in `added`,
  possibly on different pages, so the update is applied as one unit);
- TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION restarts from the cursor the loop
  began with, never the failed page's cursor;
- an empty next_cursor means the data isn't ready: keep the stored cursor;
- `removed` entries carry only transaction_id and account_id: tombstones (F21).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from tallyport.contracts.products import (
    DueContext,
    ErrorAction,
    FieldMap,
    ItemContext,
    NormalizedBatch,
    Phase,
    TableMap,
)
from tallyport.contracts.provider import (
    ConnectionProvider,
    ProviderError,
    RawResponse,
    SyncPageRequest,
)
from tallyport.products import fieldmap
from tallyport.products.base import (
    RAW_FIELDS,
    Cancelled,
    Clock,
    action_for,
    base_ctx,
    local_now,
    resolve_currency,
    state_allows,
    unknown_fields,
)

# A mutation during pagination restarts the loop; a bank that keeps changing under us
# gets a few restarts, then the error goes to the engine's retry with backoff.
MAX_PAGINATION_RESTARTS: Final = 3

# Documented, but empty in the recordings: a removal carries only these.
REMOVED_FIELDS: Final = frozenset(
    {"$.removed[]", "$.removed[].transaction_id", "$.removed[].account_id"}
)

TRANSACTIONS_TABLE = TableMap(
    table="transactions",
    rows_path="$.added[*]",  # and $.modified[*]: the same objects
    key=("transaction_id",),
    fields=(
        FieldMap("transaction_id", "$.transaction_id", "TEXT", "text", required=True),
        FieldMap("account_id", "$.account_id", "TEXT", "text", required=True),
        FieldMap("date", "$.date", "TEXT", "text", required=True),
        FieldMap("datetime", "$.datetime", "TEXT", "text"),
        FieldMap("authorized_date", "$.authorized_date", "TEXT", "text"),
        FieldMap("authorized_datetime", "$.authorized_datetime", "TEXT", "text"),
        FieldMap("name", "$.name", "TEXT", "text_or_empty"),
        FieldMap("merchant_name", "$.merchant_name", "TEXT", "text"),
        FieldMap("merchant_entity_id", "$.merchant_entity_id", "TEXT", "text"),
        FieldMap("original_description", "$.original_description", "TEXT", "text"),
        FieldMap("amount_minor", "$.amount", "INTEGER", "decimal_to_minor", required=True),
        FieldMap("currency", "@currency", "TEXT", required=True),
        FieldMap("currency_exponent", "@currency_exponent", "INTEGER", required=True),
        FieldMap("iso_currency_code", "$.iso_currency_code", "TEXT", "text"),
        FieldMap("unofficial_currency_code", "$.unofficial_currency_code", "TEXT", "text"),
        FieldMap("pending", "$.pending", "INTEGER", "bool_to_int", required=True),
        FieldMap("pending_transaction_id", "$.pending_transaction_id", "TEXT", "text"),
        FieldMap("category_primary", "$.personal_finance_category.primary", "TEXT", "text"),
        FieldMap("category_detailed", "$.personal_finance_category.detailed", "TEXT", "text"),
        FieldMap(
            "category_confidence",
            "$.personal_finance_category.confidence_level",
            "TEXT",
            "text",
        ),
        FieldMap(
            "category_taxonomy_version", "$.personal_finance_category.version", "TEXT", "text"
        ),
        FieldMap("counterparty_name", "$.counterparties[0].name", "TEXT", "text"),
        FieldMap("counterparty_entity_id", "$.counterparties[0].entity_id", "TEXT", "text"),
        FieldMap("payment_channel", "$.payment_channel", "TEXT", "text"),
        *RAW_FIELDS,
    ),
)


def _ctx_for(base: Mapping[str, Any], obj: Mapping[str, Any]) -> dict[str, Any]:
    return dict(base) | resolve_currency(
        obj.get("iso_currency_code"), obj.get("unofficial_currency_code")
    )


class TransactionsModule:
    name = "transactions"
    phase = Phase.FRESH
    status_label = "product.transactions"
    default_weight_ms = 2500
    tables: Sequence[TableMap] = (TRANSACTIONS_TABLE,)
    errors: Mapping[str, ErrorAction] = {}

    def __init__(self, clock: Clock = local_now) -> None:
        self._clock = clock

    def due(self, item: ItemContext, ctx: DueContext) -> bool:
        return state_allows(item, ctx)  # every run (plan: due-schedule)

    def fetch(
        self,
        provider: ConnectionProvider,
        item: ItemContext,
        should_cancel: Callable[[], bool],
        on_page: Callable[[int, bool], None],
    ) -> list[RawResponse]:
        restarts = 0
        while True:
            pages: list[RawResponse] = []
            cursor = item.cursor  # the cursor this loop began with
            try:
                while True:
                    if should_cancel():
                        raise Cancelled
                    resp = provider.sync_transactions(
                        item.access_token, SyncPageRequest(cursor=cursor)
                    )
                    pages.append(resp)
                    next_cursor = str(resp.data.get("next_cursor") or "")
                    has_more = bool(resp.data.get("has_more")) and bool(next_cursor)
                    on_page(len(pages), has_more)
                    if not next_cursor or not has_more:
                        return pages
                    cursor = next_cursor
            except ProviderError as ex:
                restart = action_for(self.errors, ex.error_code) is ErrorAction.RESTART_PAGINATION
                if not restart or restarts >= MAX_PAGINATION_RESTARTS:
                    raise
                restarts += 1  # discard the collected pages; start over

    def normalize(self, item: ItemContext, raw: list[RawResponse]) -> NormalizedBatch:
        batch = NormalizedBatch(product=self.name, raw=list(raw))
        now = self._clock()
        upserts: dict[str, dict[str, Any]] = {}
        removed: dict[str, None] = {}  # ordered set
        excluded = item.excluded_account_ids
        for resp in raw:
            base = base_ctx(item, resp, now)
            for key in ("added", "modified"):
                for obj in resp.data.get(key) or ():
                    if obj.get("account_id") in excluded:
                        continue
                    row = fieldmap.apply(TRANSACTIONS_TABLE.fields, obj, _ctx_for(base, obj))
                    upserts[row["transaction_id"]] = row
                    removed.pop(row["transaction_id"], None)
            for obj in resp.data.get("removed") or ():
                tid = obj.get("transaction_id")
                if not tid or obj.get("account_id") in excluded:
                    continue
                upserts.pop(str(tid), None)  # the last word on a transaction wins
                removed[str(tid)] = None
        batch.rows = {"transactions": list(upserts.values())}
        batch.tombstones = {"transactions": list(removed)} if removed else {}
        last_cursor = str(raw[-1].data.get("next_cursor") or "") if raw else ""
        # Empty next_cursor: data not ready; None keeps the stored cursor.
        batch.cursor = last_cursor or None
        batch.unknown_fields = unknown_fields(raw, {"$.modified[]": "$.added[]"}, REMOVED_FIELDS)
        return batch

    # --- optional hooks the engine calls on any module that has them --------------------
    def item_fields(self, item: ItemContext, raw: Sequence[RawResponse]) -> dict[str, Any]:
        status = raw[-1].data.get("transactions_update_status") if raw else None
        return {"transactions_update_status": str(status)} if status else {}

    def counts(self, raw: Sequence[RawResponse]) -> tuple[int, int, int]:
        """(added, modified, removed) as Plaid reported them, for the sync log (F9)."""
        a = m = r = 0
        for resp in raw:
            a += len(resp.data.get("added") or ())
            m += len(resp.data.get("modified") or ())
            r += len(resp.data.get("removed") or ())
        return a, m, r


__all__ = ["MAX_PAGINATION_RESTARTS", "TRANSACTIONS_TABLE", "TransactionsModule"]
