# SPDX-License-Identifier: Apache-2.0
"""Shared pieces for product modules: clock, lookups, due rules, row building,
excluded accounts and drift detection. Nothing here knows any one product."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from tallyport.contracts.products import (
    DueContext,
    ErrorAction,
    FieldMap,
    ItemContext,
    ProductState,
    TableMap,
    classify,
)
from tallyport.contracts.provider import RawResponse
from tallyport.money import currency_of, exponent_for
from tallyport.products import fieldmap
from tallyport.products.known_fields import KNOWN_FIELDS

Clock = Callable[[], dt.datetime]  # timezone-aware local time


def local_now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def utc_iso(ts: dt.datetime) -> str:
    return ts.astimezone(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class Cancelled(Exception):  # a request, not an error
    """The user cancelled: the bank in flight is dropped, nothing of it committed."""


@dataclass(frozen=True)
class StreamSnapshot:
    """What the database holds for a recurring stream (for new and changed flags)."""

    average_amount_minor: int
    last_amount_minor: int
    frequency: str
    status: str
    is_active: int
    predicted_next_date: str | None
    first_seen_at: str
    last_changed_at: str


class Lookups(Protocol):
    """Facts a module needs that its own response doesn't carry. The sync engine
    implements this from the run's /accounts/get and the database."""

    def account_currency(self, item_id: str, account_id: str) -> tuple[str, bool] | None:
        """(code, is_unofficial) of an account's balances, if known."""
        ...

    def previous_streams(self, item_id: str) -> Mapping[str, StreamSnapshot]: ...


class NoLookups:
    """Default: nothing known (every stream is new; currency from the response only)."""

    def account_currency(self, item_id: str, account_id: str) -> tuple[str, bool] | None:
        return None

    def previous_streams(self, item_id: str) -> Mapping[str, StreamSnapshot]:
        return {}


# Plaid serves US and Canadian institutions only; an amount that arrives with no
# currency code at all (Sandbox recurring streams) is taken in its account's
# currency, and only failing that in USD.
FALLBACK_CURRENCY = "USD"


def currency_ctx(code: str, unofficial: bool) -> dict[str, Any]:
    return {"currency": code, "currency_exponent": exponent_for(code, unofficial=unofficial)}


def resolve_currency(
    iso: Any, unofficial: Any, fallback: tuple[str, bool] | None = None
) -> dict[str, Any]:
    if iso or unofficial:
        code, is_unofficial = currency_of(
            str(iso) if iso else None, str(unofficial) if unofficial else None
        )
        return currency_ctx(code, is_unofficial)
    return currency_ctx(*(fallback or (FALLBACK_CURRENCY, False)))


# --- due-schedule (plan: Sync performance, item 5) ---------------------------------------


def state_allows(item: ItemContext, ctx: DueContext) -> bool:
    """NOT_APPLICABLE: stop calling (the engine resets it when accounts change).
    NOT_ENABLED: only when the user presses Sync now (the plan may have changed)."""
    if item.product_state is ProductState.NOT_APPLICABLE:
        return False
    if item.product_state is ProductState.NOT_ENABLED:
        return ctx.sync_now
    return True


def first_run_today(item: ItemContext, ctx: DueContext) -> bool:
    last = item.last_success or ctx.last_success
    if last is None:
        return True
    return last.astimezone(ctx.now.tzinfo).date() < ctx.now.date()


def action_for(errors: Mapping[str, ErrorAction], code: str) -> ErrorAction:
    return errors.get(code) or classify(code)


# --- rows ---------------------------------------------------------------------------------


def base_ctx(item: ItemContext, raw: RawResponse, now: dt.datetime) -> dict[str, Any]:
    return {
        "item_id": item.item_id,
        "as_of_date": now.date().isoformat(),
        "fetched_at": utc_iso(now),
        "plaid_api_version": raw.plaid_api_version,
    }


def build_rows(
    table: TableMap,
    response: RawResponse,
    ctx_for: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    excluded: Iterable[str] = (),
) -> list[Mapping[str, Any]]:
    """Rows of `table` from one response, dropping excluded accounts (F12)."""
    skip = frozenset(excluded)
    out: list[Mapping[str, Any]] = []
    for obj in fieldmap.rows_of(table, response.data):
        if obj.get("account_id") in skip:
            continue
        out.append(fieldmap.apply(table.fields, obj, ctx_for(obj)))
    return out


# --- drift detection (plan: New fields from Plaid) ---------------------------------------


def unknown_fields(
    raw: Sequence[RawResponse],
    aliases: Mapping[str, str] | None = None,
    extra_known: frozenset[str] = frozenset(),
) -> list[tuple[str, str]]:
    """(endpoint, path) for response paths not in KNOWN_FIELDS; never values.
    `aliases` maps a path prefix to one whose children are known (e.g. modified ->
    added, which carry the same transaction objects)."""
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for resp in raw:
        known = KNOWN_FIELDS.get(resp.endpoint)
        if known is None:
            continue
        for path in sorted(fieldmap.field_paths(resp.data)):
            check = path
            for src, dst in (aliases or {}).items():
                if check.startswith(src):
                    check = dst + check[len(src) :]
            key = (resp.endpoint, path)
            if check not in known and check not in extra_known and key not in seen:
                seen.add(key)
                out.append(key)
    return out


# plaid_json and plaid_api_version: every Plaid row keeps its object whole (N9, rule 12).
RAW_FIELDS: tuple[FieldMap, ...] = (
    FieldMap("plaid_json", "$", "TEXT", "json_text", required=True),
    FieldMap("plaid_api_version", "@plaid_api_version", "TEXT", required=True),
)


__all__ = [
    "FALLBACK_CURRENCY",
    "RAW_FIELDS",
    "Cancelled",
    "Clock",
    "Lookups",
    "NoLookups",
    "StreamSnapshot",
    "action_for",
    "base_ctx",
    "build_rows",
    "currency_ctx",
    "first_run_today",
    "local_now",
    "resolve_currency",
    "state_allows",
    "unknown_fields",
    "utc_iso",
]
