# SPDX-License-Identifier: Apache-2.0
"""What the engine reads before and during a run: the bank connections, cursors,
product states, excluded and open accounts, stored recurring streams and account
currencies.

The worker owns these tables (rule 5), so it reads them directly through its own
connection (any DB-API connection: the SQLCipher one from lane A's layer, or
plain SQLite in tests). Reads never write. Nothing here holds a secret: access
tokens come from the secret store by name (Identity.cred_item).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from tallyport.contracts.products import ProductState
from tallyport.products.base import StreamSnapshot
from tallyport.products.recurring import snapshot_from_row

# items.status values the engine does not sync: the user must act first (re-login,
# fix at the bank, a new link) or the connection is gone.
SKIP_STATUSES = frozenset({"login_required", "needs_action", "disconnected", "removed", "archived"})


@dataclass(frozen=True)
class ProductStatus:
    state: ProductState
    last_success: dt.datetime | None = None


@dataclass(frozen=True)
class ItemState:
    item_id: str
    institution_name: str
    status: str
    cursor: str | None
    error_code: str | None = None
    products: Mapping[str, ProductStatus] = field(default_factory=dict)
    excluded_account_ids: frozenset[str] = frozenset()
    open_account_ids: frozenset[str] = frozenset()  # known and not closed
    archived: bool = False

    @property
    def syncable(self) -> bool:
        return not self.archived and self.status not in SKIP_STATUSES

    def product(self, name: str) -> ProductStatus:
        return self.products.get(name) or ProductStatus(ProductState.ACTIVE)


@runtime_checkable
class StateSource(Protocol):
    def items(self) -> list[ItemState]: ...
    def previous_streams(self, item_id: str) -> Mapping[str, StreamSnapshot]: ...
    def account_currency(self, item_id: str, account_id: str) -> tuple[str, bool] | None: ...


def parse_utc(value: Any) -> dt.datetime | None:
    if not value:
        return None
    try:
        ts = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=dt.UTC)


class SqlStateSource:
    """StateSource over the database (tables from migration 1)."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def _rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        cur = self._conn.execute(sql, params)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]

    def items(self) -> list[ItemState]:
        products: dict[str, dict[str, ProductStatus]] = {}
        for r in self._rows("SELECT item_id, product, status, last_success_at FROM item_products"):
            try:
                state = ProductState(r["status"])
            except ValueError:
                state = ProductState.ACTIVE
            products.setdefault(r["item_id"], {})[r["product"]] = ProductStatus(
                state, parse_utc(r["last_success_at"])
            )
        excluded: dict[str, set[str]] = {}
        open_ids: dict[str, set[str]] = {}
        for r in self._rows(
            "SELECT a.item_id, a.account_id, a.closed_at, k.included FROM accounts a"
            " LEFT JOIN account_keys k ON k.account_key = a.account_key"
        ):
            if r["included"] is not None and not r["included"]:
                excluded.setdefault(r["item_id"], set()).add(r["account_id"])
            if r["closed_at"] is None:
                open_ids.setdefault(r["item_id"], set()).add(r["account_id"])
        out = []
        for r in self._rows(
            "SELECT item_id, institution_name, status, cursor, error_code, archived_at"
            " FROM items ORDER BY linked_at, item_id"
        ):
            iid = r["item_id"]
            out.append(
                ItemState(
                    item_id=iid,
                    institution_name=r["institution_name"],
                    status=r["status"],
                    cursor=r["cursor"],
                    error_code=r["error_code"],
                    products=products.get(iid, {}),
                    excluded_account_ids=frozenset(excluded.get(iid, ())),
                    open_account_ids=frozenset(open_ids.get(iid, ())),
                    archived=r["archived_at"] is not None,
                )
            )
        return out

    def previous_streams(self, item_id: str) -> Mapping[str, StreamSnapshot]:
        rows = self._rows(
            "SELECT stream_id, average_amount_minor, last_amount_minor, frequency, status,"
            " is_active, predicted_next_date, first_seen_at, last_changed_at"
            " FROM recurring_streams WHERE item_id = ?",
            (item_id,),
        )
        return {r["stream_id"]: snapshot_from_row(r) for r in rows}

    def account_currency(self, item_id: str, account_id: str) -> tuple[str, bool] | None:
        rows = self._rows(
            "SELECT b.currency, b.currency_exponent FROM balances b"
            " JOIN accounts a ON a.account_id = b.account_id"
            " WHERE a.item_id = ? AND b.account_id = ? ORDER BY b.as_of_date DESC LIMIT 1",
            (item_id, account_id),
        )
        if not rows:
            return None
        # Plaid's unofficial codes (crypto) are stored with exponent 8.
        return str(rows[0]["currency"]), int(rows[0]["currency_exponent"]) == 8


__all__ = ["SKIP_STATUSES", "ItemState", "ProductStatus", "SqlStateSource", "StateSource"]
