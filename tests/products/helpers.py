# SPDX-License-Identifier: Apache-2.0
"""Shared test helpers for product modules: recorded responses, contexts, a clock."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from tallyport.contracts.products import DueContext, ItemContext, ProductState
from tallyport.contracts.provider import RawResponse
from tallyport.testing.fakes import RECORDED_ENDPOINTS, dumps_exact

RECORDED = Path(__file__).parent.parent / "fixtures" / "recorded"
TZ = dt.timezone(dt.timedelta(hours=-5))
NOW = dt.datetime(2026, 12, 15, 9, 30, tzinfo=TZ)


def clock() -> dt.datetime:
    return NOW


def recorded(user: str, prefix: str) -> RawResponse:
    (path,) = (RECORDED / user).glob(f"{prefix}_*.json")
    text = path.read_text(encoding="utf-8")
    endpoint = RECORDED_ENDPOINTS[path.stem.split("_", 1)[1]]
    data = json.loads(text, parse_float=Decimal)
    return RawResponse(endpoint, text, data, data.get("request_id"), 200, 5)


def raw(endpoint: str, data: dict[str, Any]) -> RawResponse:
    return RawResponse(endpoint, dumps_exact(data), data, data.get("request_id"), 200, 1)


def item(**kw: Any) -> ItemContext:
    base: dict[str, Any] = {
        "item_id": "item-1",
        "access_token": "access-sandbox-test",
        "product_state": ProductState.ACTIVE,
        "cursor": None,
        "consented_products": frozenset(),
    }
    base.update(kw)
    return ItemContext(**base)


def due_ctx(**kw: Any) -> DueContext:
    base: dict[str, Any] = {
        "now": NOW,
        "trigger": "schedule",
        "sync_now": False,
        "last_success": None,
        "new_transactions_this_run": False,
    }
    base.update(kw)
    return DueContext(**base)


def noop(*args: Any) -> None:
    return None


def never() -> bool:
    return False
