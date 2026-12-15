# SPDX-License-Identifier: Apache-2.0
"""Recurring streams through /transactions/recurring/get (phase 2, F6).

Due on the first run each day, after new transactions on the bank, and on Sync
now. The module emits the current streams only: the writer compares them with
what the database holds, keeps first_seen_at and last_changed_at, appends
recurring_stream_history rows (rule 13) and raises the Activity notices. If the
plan lacks Recurring, the product is recorded as not enabled and syncing carries
on (plan: products and plan limits).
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
from tallyport.contracts.provider import ConnectionProvider, RawResponse
from tallyport.products import fieldmap
from tallyport.products.base import (
    RAW_FIELDS,
    Clock,
    Lookups,
    NoLookups,
    base_ctx,
    first_run_today,
    local_now,
    resolve_currency,
    state_allows,
    unknown_fields,
)


def _stream_table(rows_path: str) -> TableMap:
    return TableMap(
        table="recurring_streams",
        rows_path=rows_path,
        key=("stream_id",),
        fields=(
            FieldMap("stream_id", "$.stream_id", "TEXT", "text", required=True),
            FieldMap("item_id", "@item_id", "TEXT", required=True),
            FieldMap("account_id", "$.account_id", "TEXT", "text", required=True),
            FieldMap("direction", "@direction", "TEXT", required=True),
            FieldMap("merchant_name", "$.merchant_name", "TEXT", "text"),
            FieldMap("description", "$.description", "TEXT", "text_or_empty"),
            FieldMap("category_primary", "$.personal_finance_category.primary", "TEXT", "text"),
            FieldMap("category_detailed", "$.personal_finance_category.detailed", "TEXT", "text"),
            FieldMap("frequency", "$.frequency", "TEXT", "text_or_unknown"),
            FieldMap(
                "average_amount_minor",
                "$.average_amount.amount",
                "INTEGER",
                "decimal_to_minor",
                required=True,
            ),
            FieldMap(
                "last_amount_minor", "$.last_amount.amount", "INTEGER", "decimal_to_minor", True
            ),
            FieldMap("currency", "@currency", "TEXT", required=True),
            FieldMap("currency_exponent", "@currency_exponent", "INTEGER", required=True),
            FieldMap("first_date", "$.first_date", "TEXT", "text"),
            FieldMap("last_date", "$.last_date", "TEXT", "text"),
            FieldMap("predicted_next_date", "$.predicted_next_date", "TEXT", "text"),
            FieldMap("status", "$.status", "TEXT", "text_or_unknown"),
            FieldMap("is_active", "$.is_active", "INTEGER", "bool_to_int", required=True),
            FieldMap("transaction_ids_json", "$.transaction_ids", "TEXT", "json_text"),
            *RAW_FIELDS,
        ),
    )


INFLOW_TABLE = _stream_table("$.inflow_streams[*]")
OUTFLOW_TABLE = _stream_table("$.outflow_streams[*]")
_DIRECTIONS: Final = ((INFLOW_TABLE, "inflow"), (OUTFLOW_TABLE, "outflow"))


class RecurringModule:
    name = "recurring"
    phase = Phase.DETAIL
    status_label = "product.recurring"
    default_weight_ms = 1000
    tables: Sequence[TableMap] = (INFLOW_TABLE, OUTFLOW_TABLE)
    # Recurring is part of Transactions on the Trial; a plan without it answers with
    # one of these, which means "not available on this plan" and syncing goes on.
    errors: Mapping[str, ErrorAction] = {
        "INVALID_PRODUCT": ErrorAction.NOT_ENABLED,
        "PRODUCT_NOT_ENABLED": ErrorAction.NOT_ENABLED,
    }

    def __init__(self, clock: Clock = local_now, lookups: Lookups | None = None) -> None:
        self._clock = clock
        self._lookups: Lookups = lookups or NoLookups()

    def due(self, item: ItemContext, ctx: DueContext) -> bool:
        return state_allows(item, ctx) and (
            ctx.sync_now or ctx.new_transactions_this_run or first_run_today(item, ctx)
        )

    def fetch(
        self,
        provider: ConnectionProvider,
        item: ItemContext,
        should_cancel: Callable[[], bool],
        on_page: Callable[[int, bool], None],
    ) -> list[RawResponse]:
        resp = provider.get_recurring(item.access_token)
        on_page(1, False)
        return [resp]

    def normalize(self, item: ItemContext, raw: list[RawResponse]) -> NormalizedBatch:
        batch = NormalizedBatch(product=self.name, raw=list(raw))
        now = self._clock()
        streams: dict[str, dict[str, Any]] = {}
        for resp in raw:
            base = base_ctx(item, resp, now)
            for table, direction in _DIRECTIONS:
                for obj in fieldmap.rows_of(table, resp.data):
                    account_id = str(obj.get("account_id"))
                    if account_id in item.excluded_account_ids:
                        continue
                    amount = obj.get("average_amount") or {}
                    ctx = (
                        dict(base)
                        | resolve_currency(
                            amount.get("iso_currency_code"),
                            amount.get("unofficial_currency_code"),
                            self._lookups.account_currency(item.item_id, account_id),
                        )
                        | {"direction": direction}
                    )
                    row = fieldmap.apply(table.fields, obj, ctx)
                    streams[row["stream_id"]] = row
        batch.rows = {"recurring_streams": list(streams.values())}
        batch.unknown_fields = unknown_fields(raw)
        return batch


__all__ = ["INFLOW_TABLE", "OUTFLOW_TABLE", "RecurringModule"]
