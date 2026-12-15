# SPDX-License-Identifier: Apache-2.0
"""Storage interfaces: the database, the single writer, migrations and rebuild.

Lane A implements these in `tallyport.storage`. Only the worker's writer thread
writes Plaid data (rule 21); the tray writes only user tables through
UserDataStore. Reads by anyone else go through `tallyport.reader` (F19).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from tallyport.contracts.products import NormalizedBatch
from tallyport.contracts.provider import RawResponse

# Tables only the sync worker writes. Everything else is user data or operational.
PLAID_TABLES: frozenset[str] = frozenset(
    {
        "items",
        "item_products",
        "accounts",
        "transactions",
        "balances",
        "liabilities_credit",
        "liabilities_loans",
        "recurring_streams",
        "recurring_stream_history",
        "securities",
        "investment_holdings",
        "investment_transactions",
    }
)
USER_TABLES: frozenset[str] = frozenset(
    {
        "account_keys",
        "account_groups",
        "category_overrides",
        "settings",
        "connection_settings",
    }
)
# Written by both: the worker (Replace, cutover moves, account selection) and the tray
# (user edits), always in the same transaction as the change it announces.
SHARED_TABLES: frozenset[str] = frozenset({"resync_markers"})


@dataclass
class ItemUpdate:
    """Everything one bank's phase produces; committed in ONE transaction with its
    cursor, or rolled back whole (N5, rule 21)."""

    run_id: int
    item_id: str
    phase: str
    calls: list[RawResponse] = field(default_factory=list)  # every call -> plaid_calls
    batches: list[NormalizedBatch] = field(default_factory=list)
    item_fields: dict[str, Any] = field(default_factory=dict)  # status, error_code, ...
    product_states: dict[str, str] = field(default_factory=dict)  # product -> ProductState
    closed_account_ids: list[str] = field(default_factory=list)  # Plaid stopped returning
    # Accounts whose rows the views now show differently without the rows being stamped:
    # (account_key, reason). The writer adds one resync_markers row each, in the same
    # commit. Required whenever a replaced account's cutover date (the new connection's
    # earliest transaction) moves, which keeps happening until the new connection
    # reaches HISTORICAL_UPDATE_COMPLETE, and when update mode deselects accounts.
    resync: list[tuple[str, str]] = field(default_factory=list)


@runtime_checkable
class SyncWriter(Protocol):
    """The single database writer thread (rule 21)."""

    def begin_run(self, trigger: str, app_version: str) -> int: ...
    def commit_item(self, update: ItemUpdate) -> None:
        """Atomic: raw JSON, normalized rows, tombstones, cursor, plaid_calls, run counts."""
        ...

    def record_failure(
        self,
        run_id: int,
        item_id: str,
        error_code: str,
        request_id: str | None,
        *,
        endpoint: str | None = None,
        http_status: int | None = None,
        duration_ms: int | None = None,
    ) -> None:
        """A bank that failed this run; error_code "CANCELLED" records a cancelled bank.
        The keyword arguments come from the ProviderError when there is one (v3)."""
        ...

    def finish_run(self, run_id: int, result: str, error_summary: str | None) -> None: ...
    def close(self) -> None: ...


@runtime_checkable
class UserDataStore(Protocol):
    """Tray-side writes: user tables only (rule 5). Every method that changes what the
    views show (nickname, group, inclusion, category overrides) also writes a
    resync_markers row for the account(s) concerned, in the same transaction (F21);
    a merchant rule writes one marker with account_key NULL."""

    def set_connection_nickname(self, item_id: str, nickname: str | None) -> None:
        """None clears it; views then show the bank's name."""
        ...

    def set_account_fields(
        self,
        account_key: str,
        *,
        nickname: str | None = None,
        group: str | None = None,
        included: bool | None = None,
    ) -> None: ...
    def add_category_override(
        self,
        *,
        transaction_id: str | None,
        merchant: str | None,
        category_primary: str,
        category_detailed: str | None,
    ) -> int: ...
    def remove_category_override(self, override_id: int) -> None: ...


@runtime_checkable
class Migrator(Protocol):
    def current_version(self) -> int: ...
    def latest_version(self) -> int: ...
    def migrate(self, backup: Callable[[], Path]) -> list[int]:
        """Back up first, then apply pending migrations in one transaction each (rule 9)."""
        ...


@runtime_checkable
class Rebuilder(Protocol):
    def rebuild(self, tables: Sequence[str] | None = None) -> dict[str, int]:
        """Re-derive normalized tables from plaid_json, without calling Plaid (N9)."""
        ...
