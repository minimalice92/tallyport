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
from tallyport.products.base import InvestmentHistory

UNOFFICIAL_EXPONENT = 8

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
    # Preloaded here so bank threads never touch the database connection:
    currencies: Mapping[str, tuple[str, bool]] = field(default_factory=dict)
    investment_history: InvestmentHistory | None = None
    # An account was included again since the last transactions sync: its history
    # was never written, so transactions sync from the start (cursor reset).
    resync_transactions: bool = False

    @property
    def syncable(self) -> bool:
        return not self.archived and self.status not in SKIP_STATUSES

    def product(self, name: str) -> ProductStatus:
        return self.products.get(name) or ProductStatus(ProductState.ACTIVE)


@runtime_checkable
class StateSource(Protocol):
    def items(self) -> list[ItemState]:
        """Everything the run needs, read once on the calling thread."""
        ...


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
        currencies: dict[str, dict[str, tuple[str, bool]]] = {}
        for r in self._rows(
            "SELECT a.item_id, b.account_id, b.currency, b.currency_exponent FROM balances b"
            " JOIN accounts a ON a.account_id = b.account_id ORDER BY b.as_of_date"
        ):  # the latest snapshot wins; Plaid's unofficial codes have exponent 8
            currencies.setdefault(r["item_id"], {})[r["account_id"]] = (
                str(r["currency"]),
                int(r["currency_exponent"]) == UNOFFICIAL_EXPONENT,
            )
        history: dict[str, InvestmentHistory | None] = {}
        for r in self._rows(
            "SELECT a.item_id, t.date, r.started_at FROM investment_transactions t"
            " JOIN accounts a ON a.account_id = t.account_id"
            " LEFT JOIN sync_runs r ON r.run_id = t.added_run_id"
            " ORDER BY a.item_id, t.date, r.started_at"
        ):
            if r["item_id"] not in history:
                stored = parse_utc(r["started_at"])
                history[r["item_id"]] = (
                    InvestmentHistory(str(r["date"]), stored) if stored else None
                )
        resync = {
            r["item_id"]
            for r in self._rows(
                "SELECT DISTINCT a.item_id FROM resync_markers m"
                " JOIN accounts a ON a.account_key = m.account_key"
                " LEFT JOIN item_products p"
                "   ON p.item_id = a.item_id AND p.product = 'transactions'"
                " WHERE m.reason = 'include'"
                "   AND (p.last_success_at IS NULL OR m.created_at > p.last_success_at)"
            )
        }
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
                    currencies=currencies.get(iid, {}),
                    investment_history=history.get(iid),
                    resync_transactions=iid in resync,
                )
            )
        return out


__all__ = ["SKIP_STATUSES", "ItemState", "ProductStatus", "SqlStateSource", "StateSource"]
