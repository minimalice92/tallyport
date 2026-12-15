# SPDX-License-Identifier: Apache-2.0
"""Item health from /item/get and from Item-level errors (plan: Link, update mode
and Items; errors and the app's response). Fields map to `items` columns and go to
the writer as ItemUpdate.item_fields."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from typing import Any, Final

from tallyport.contracts.products import ErrorAction, classify
from tallyport.contracts.provider import ProviderError, RawResponse
from tallyport.products.base import utc_iso
from tallyport.products.fieldmap import exact_json

# items.status for each action that stops a bank until the user acts.
STATUS_FOR_ACTION: Final[Mapping[ErrorAction, str]] = {
    ErrorAction.RELOGIN: "login_required",
    ErrorAction.FIX_AT_BANK: "needs_action",
    ErrorAction.ASK_ORIGINAL_USERNAME: "needs_action",
    ErrorAction.NO_ACCOUNTS: "needs_action",
    ErrorAction.DISCONNECTED: "disconnected",
}
NEEDS_USER: Final = frozenset(STATUS_FOR_ACTION)


def item_fields(resp: RawResponse) -> dict[str, Any]:
    """items columns from a /item/get response, including its Item error, if any."""
    item: Mapping[str, Any] = resp.data.get("item") or {}
    status: Mapping[str, Any] = resp.data.get("status") or {}
    txn_status: Mapping[str, Any] = status.get("transactions") or {}
    fields: dict[str, Any] = {
        "update_type": item.get("update_type"),
        "consent_expires_at": item.get("consent_expiration_time"),
        "last_successful_update": txn_status.get("last_successful_update"),
        "last_failed_update": txn_status.get("last_failed_update"),
        "plaid_json": exact_json(item),
        "plaid_api_version": resp.plaid_api_version,
        "status": "active",
        "error_code": None,
        "error_request_id": None,
    }
    if item.get("institution_id"):
        fields["institution_id"] = item["institution_id"]
    if item.get("institution_name"):
        fields["institution_name"] = item["institution_name"]
    error = item.get("error")
    if isinstance(error, Mapping) and error.get("error_code"):
        fields |= error_fields(str(error["error_code"]), resp.request_id)
    return fields


def error_fields(code: str, request_id: str | None) -> dict[str, Any]:
    action = classify(code)
    return {
        "status": STATUS_FOR_ACTION.get(action, "error"),
        "error_code": code,
        "error_request_id": request_id,
    }


def item_error(resp: RawResponse) -> str | None:
    item = resp.data.get("item") or {}
    error = item.get("error")
    if isinstance(error, Mapping) and error.get("error_code"):
        return str(error["error_code"])
    return None


def consented_products(resp: RawResponse) -> frozenset[str]:
    """Sandbox Items made without Link omit consented_products, so fall back to the
    Item's products (tests must not gate a product on it; plan: Sandbox Items)."""
    item = resp.data.get("item") or {}
    names = item.get("consented_products") or item.get("products") or ()
    return frozenset(str(n) for n in names)


def error_response(err: ProviderError) -> RawResponse:
    """A failed call as a RawResponse for plaid_calls (rule 13): the error_code and
    request_id only, never the body Plaid sent, a key or a token."""
    data = {
        "error_code": err.error_code,
        "error_type": err.error_type,
        "request_id": err.request_id,
    }
    return RawResponse(
        endpoint=err.endpoint,
        text=json.dumps(data),
        data=data,
        request_id=err.request_id,
        http_status=err.http_status or 0,
        duration_ms=err.duration_ms,
    )


def synced_at(now: dt.datetime) -> dict[str, Any]:
    return {"last_synced_at": utc_iso(now)}


__all__ = [
    "NEEDS_USER",
    "STATUS_FOR_ACTION",
    "consented_products",
    "error_fields",
    "error_response",
    "item_error",
    "item_fields",
    "synced_at",
]
