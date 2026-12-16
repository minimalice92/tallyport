# SPDX-License-Identifier: Apache-2.0
"""Shared pieces for product modules: clock, lookups, due rules, row building,
excluded accounts and drift detection. Nothing here knows any one product.

Rows are built by the one field-map evaluator, storage.fieldmaps (lane A), so
`rebuild` re-derives exactly what a sync wrote (N9). A FieldMap reads only the
row's own Plaid object; anything from outside it (item_id, the snapshot date, a
currency taken from the account, a stream's direction) is a *context column*:
passed to map_row at sync time and stored, so rebuild finds it in the row."""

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
from tallyport.products.drift import field_paths
from tallyport.products.known_fields import KNOWN_FIELDS
from tallyport.storage import fieldmaps as fm

Clock = Callable[[], dt.datetime]  # timezone-aware local time


def local_now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def utc_iso(ts: dt.datetime) -> str:
    return ts.astimezone(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class Cancelled(Exception):  # a request, not an error
    """The user cancelled: the bank in flight is dropped, nothing of it committed."""


@dataclass(frozen=True)
class InvestmentHistory:
    """The earliest stored investment transaction of an Item, and when it was first
    stored (from its added run)."""

    earliest_date: str
    first_stored_at: dt.datetime


class Lookups(Protocol):
    """Facts a module needs that its own response doesn't carry. The sync engine
    implements this from the run's /accounts/get and the database."""

    def account_currency(self, item_id: str, account_id: str) -> tuple[str, bool] | None:
        """(code, is_unofficial) of an account's balances, if known."""
        ...

    def investment_history(self, item_id: str) -> InvestmentHistory | None: ...


class NoLookups:
    """Default: nothing known (currency from the response only)."""

    def account_currency(self, item_id: str, account_id: str) -> tuple[str, bool] | None:
        return None

    def investment_history(self, item_id: str) -> InvestmentHistory | None:
        return None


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


# Context columns per table: stored, not mapped (see the module docstring).
_CONTEXT: dict[str, tuple[str, ...]] = {}


def table_map(
    table: str,
    rows_path: str,
    key: tuple[str, ...],
    fields: tuple[FieldMap, ...],
    context: tuple[str, ...] = (),
) -> TableMap:
    """A TableMap checked against the evaluator, with its table's context columns.
    Several maps of one table (different rows_path) must agree on both. `key` lists
    the key columns the object supplies: check_map requires a key to be mapped, so a
    snapshot table's as_of_date (context) completes the table key but isn't listed."""
    tmap = TableMap(table=table, rows_path=rows_path, key=key, fields=fields)
    fm.check_map(tmap)
    mapped = {f.column for f in fields}
    if mapped & set(context) or mapped & {"plaid_json", "plaid_api_version"}:
        raise fm.FieldMapError(f"{table}: a column is both mapped and context")
    if _CONTEXT.setdefault(table, context) != context:
        raise fm.FieldMapError(f"{table}: maps disagree about context columns")
    return tmap


def context_columns(table: str) -> tuple[str, ...]:
    return _CONTEXT[table]


def map_object(
    table: TableMap, obj: Any, ctx: Mapping[str, Any], plaid_api_version: str
) -> dict[str, Any]:
    """One row: the map applied to its own object, the table's context columns from
    `ctx`, and the object itself as exact JSON."""
    context = {c: ctx[c] for c in _CONTEXT[table.table]}
    row = fm.map_row(table.fields, obj, context)
    row["plaid_json"] = fm.exact_json(obj)
    row["plaid_api_version"] = plaid_api_version
    return row


def register(name: str, fn: fm.Converter) -> None:
    """Add a product converter to the evaluator once (re-imports are harmless)."""
    if fm.CONVERTERS.get(name) is not fn:
        fm.register_converter(name, fn)


def _text_or_empty(value: Any, row: Mapping[str, Any]) -> Any:
    return "" if value is None else fm.CONVERTERS["text"](value, row)


def _text_or_unknown(value: Any, row: Mapping[str, Any]) -> Any:
    return "UNKNOWN" if value in (None, "") else fm.CONVERTERS["text"](value, row)


register("text_or_empty", _text_or_empty)
register("text_or_unknown", _text_or_unknown)


def build_rows(
    table: TableMap,
    response: RawResponse,
    ctx_for: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    excluded: Iterable[str] = (),
) -> list[Mapping[str, Any]]:
    """Rows of `table` from one response, dropping excluded accounts (F12)."""
    skip = frozenset(excluded)
    out: list[Mapping[str, Any]] = []
    for obj in fm.iter_rows(response.data, table.rows_path):
        if obj.get("account_id") in skip:
            continue
        out.append(map_object(table, obj, ctx_for(obj), response.plaid_api_version))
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
        for path in sorted(field_paths(resp.data)):
            check = path
            for src, dst in (aliases or {}).items():
                if check.startswith(src):
                    check = dst + check[len(src) :]
            key = (resp.endpoint, path)
            if check not in known and check not in extra_known and key not in seen:
                seen.add(key)
                out.append(key)
    return out


__all__ = [
    "FALLBACK_CURRENCY",
    "Cancelled",
    "Clock",
    "InvestmentHistory",
    "Lookups",
    "NoLookups",
    "action_for",
    "base_ctx",
    "build_rows",
    "context_columns",
    "currency_ctx",
    "first_run_today",
    "local_now",
    "map_object",
    "register",
    "resolve_currency",
    "state_allows",
    "table_map",
    "unknown_fields",
    "utc_iso",
]
