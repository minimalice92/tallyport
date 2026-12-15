# SPDX-License-Identifier: Apache-2.0
"""Recurring streams through /transactions/recurring/get (phase 2, F6).

Due on the first run each day, after new transactions on the bank, and on Sync
now. Each stream is compared with what the database holds (Lookups.previous_streams):
a new stream, or a change of amount, frequency, status, activity or predicted date,
adds a recurring_stream_history row (rule 13); a new stream or a change of amount,
frequency, status or activity also adds a notice for the Activity tab (names only,
never amounts). If the plan lacks Recurring, the product is recorded as not
enabled and syncing carries on (plan: products and plan limits).
"""

from __future__ import annotations

import json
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
    StreamSnapshot,
    base_ctx,
    first_run_today,
    local_now,
    resolve_currency,
    state_allows,
    unknown_fields,
    utc_iso,
)

NOTICE_NEW: Final = "notice.recurring_new"
NOTICE_CHANGED: Final = "notice.recurring_changed"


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
            FieldMap("first_seen_at", "@first_seen_at", "TEXT", required=True),
            FieldMap("last_changed_at", "@last_changed_at", "TEXT", required=True),
            *RAW_FIELDS,
        ),
    )


INFLOW_TABLE = _stream_table("$.inflow_streams[*]")
OUTFLOW_TABLE = _stream_table("$.outflow_streams[*]")
_DIRECTIONS: Final = ((INFLOW_TABLE, "inflow"), (OUTFLOW_TABLE, "outflow"))

# What the Activity tab calls a change (a new predicted date alone is history only).
_NOTICE_KEYS: Final = (
    "average_amount_minor",
    "last_amount_minor",
    "frequency",
    "status",
    "is_active",
)
_HISTORY_KEYS: Final = (*_NOTICE_KEYS, "predicted_next_date")


def _snapshot(row: Mapping[str, Any]) -> dict[str, Any]:
    return {k: row[k] for k in _HISTORY_KEYS}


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
        now_iso = utc_iso(now)
        previous = self._lookups.previous_streams(item.item_id)
        streams: dict[str, dict[str, Any]] = {}
        for resp in raw:
            base = base_ctx(item, resp, now)
            for table, direction in _DIRECTIONS:
                for obj in fieldmap.rows_of(table, resp.data):
                    account_id = str(obj.get("account_id"))
                    if account_id in item.excluded_account_ids:
                        continue
                    amount = obj.get("average_amount") or {}
                    prev = previous.get(str(obj.get("stream_id")))
                    ctx = (
                        dict(base)
                        | resolve_currency(
                            amount.get("iso_currency_code"),
                            amount.get("unofficial_currency_code"),
                            self._lookups.account_currency(item.item_id, account_id),
                        )
                        | {
                            "direction": direction,
                            "first_seen_at": prev.first_seen_at if prev else now_iso,
                            "last_changed_at": prev.last_changed_at if prev else now_iso,
                        }
                    )
                    row = fieldmap.apply(table.fields, obj, ctx)
                    streams[row["stream_id"]] = row
        history: list[Mapping[str, Any]] = []
        notices: list[Mapping[str, Any]] = []
        for row in streams.values():
            prev = previous.get(row["stream_id"])
            new = _snapshot(row)
            old = None if prev is None else {k: getattr(prev, k) for k in _HISTORY_KEYS}
            if old == new:
                continue
            if prev is not None:
                row["last_changed_at"] = now_iso
            history.append(
                {
                    "stream_id": row["stream_id"],
                    "seen_at": now_iso,
                    "currency": row["currency"],
                    "currency_exponent": row["currency_exponent"],
                    **new,
                }
            )
            if old is None or any(old[k] != new[k] for k in _NOTICE_KEYS):
                notices.append(
                    {
                        "created_at": now_iso,
                        "kind": "recurring_new" if old is None else "recurring_changed",
                        "item_id": item.item_id,
                        "message_key": NOTICE_NEW if old is None else NOTICE_CHANGED,
                        # Names only, never amounts (rule 20 spirit; notices table).
                        "args_json": json.dumps(
                            {"merchant": row["merchant_name"] or row["description"]},
                            ensure_ascii=False,
                        ),
                    }
                )
        batch.rows = {
            "recurring_streams": list(streams.values()),
            "recurring_stream_history": history,
            "notices": notices,
        }
        batch.unknown_fields = unknown_fields(raw)
        return batch


def snapshot_from_row(row: Mapping[str, Any]) -> StreamSnapshot:
    """A StreamSnapshot from a recurring_streams row (for Lookups implementations)."""
    return StreamSnapshot(
        average_amount_minor=int(row["average_amount_minor"]),
        last_amount_minor=int(row["last_amount_minor"]),
        frequency=str(row["frequency"]),
        status=str(row["status"]),
        is_active=int(row["is_active"]),
        predicted_next_date=row["predicted_next_date"],
        first_seen_at=str(row["first_seen_at"]),
        last_changed_at=str(row["last_changed_at"]),
    )


__all__ = [
    "INFLOW_TABLE",
    "NOTICE_CHANGED",
    "NOTICE_NEW",
    "OUTFLOW_TABLE",
    "RecurringModule",
    "snapshot_from_row",
]
