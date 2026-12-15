# SPDX-License-Identifier: Apache-2.0
"""Product modules and declarative field maps (plan: Extending without debt; F34).

Every Plaid product the app syncs is one ProductModule registered in
`tallyport.products.REGISTRY` (lane C). The sync loop, progress, error handling,
Connections and the catalog talk only to this interface; a new product is a new
module plus its migration, never a change to the core (rule 23).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from tallyport.contracts.provider import ConnectionProvider, RawResponse


class Phase(StrEnum):
    """Phase 1 commits fresh data first; phase 2 follows (plan: Sync performance)."""

    FRESH = "fresh"  # /item/get, /accounts/get, transactions sync
    DETAIL = "detail"  # liabilities, holdings, investment transactions, recurring


class ProductState(StrEnum):
    """items' per-product status, stored in item_products.status."""

    ACTIVE = "active"
    NOT_READY = "not_ready"  # PRODUCT_NOT_READY: retry next run, silently
    NOT_APPLICABLE = "not_applicable"  # NO_*_ACCOUNTS, PRODUCTS_NOT_SUPPORTED: stop calling
    NOT_ENABLED = "not_enabled"  # the plan lacks the product (e.g. Recurring)


@dataclass(frozen=True)
class FieldMap:
    """One normalized column: `amount_minor <- $.amount, decimal_to_minor`."""

    column: str
    path: str  # JSONPath subset: $.a.b, $.a[0].b
    type: str  # SQLite STRICT type: TEXT, INTEGER, REAL is never used for money
    # Name in tallyport.storage.fieldmaps.CONVERTERS (lane A). "decimal_to_minor" must
    # use money.plaid_to_minor (rounds half-to-even), never the strict to_minor.
    converter: str = "identity"
    required: bool = False


@dataclass(frozen=True)
class TableMap:
    table: str
    rows_path: str  # where the rows live in the response, e.g. $.added[*]
    key: tuple[str, ...]  # upsert key columns
    fields: tuple[FieldMap, ...]


@dataclass(frozen=True)
class DueContext:
    now: dt.datetime  # timezone-aware, local
    trigger: str  # see contracts.worker.Trigger
    sync_now: bool  # the user pressed Sync now
    last_success: dt.datetime | None  # this product's last success for this Item
    new_transactions_this_run: bool  # recurring runs after new transactions


@dataclass(frozen=True)
class ItemContext:
    item_id: str
    access_token: str  # memory only
    product_state: ProductState
    cursor: str | None  # transactions only
    consented_products: frozenset[str]
    last_success: dt.datetime | None = None  # this product's last success for this Item
    first_run: bool = False  # no success yet: e.g. investments fetch 24 months, else 30 days
    # Accounts the user excluded (F12): normalize drops their rows and the writer
    # refuses them, so excluded accounts are never written.
    excluded_account_ids: frozenset[str] = frozenset()


@dataclass(frozen=True)
class WindowReplace:
    """Rows of `table` for these accounts dated within [start, end] that the batch does
    not contain are tombstoned (re-fetched windows such as investment transactions)."""

    table: str
    account_ids: frozenset[str]
    start: dt.date
    end: dt.date


@dataclass
class NormalizedBatch:
    """Rows for the single writer; applied with the raw responses in one transaction."""

    product: str
    raw: list[RawResponse]
    rows: dict[str, list[Mapping[str, Any]]] = field(default_factory=dict)  # table -> rows
    tombstones: dict[str, list[str]] = field(default_factory=dict)  # table -> removed keys
    windows: list[WindowReplace] = field(default_factory=list)
    cursor: str | None = None  # new transactions cursor, saved in the same commit
    unknown_fields: list[tuple[str, str]] = field(default_factory=list)  # (endpoint, path)


class ErrorAction(StrEnum):
    """The app's response to an error_code (plan: errors table; rule 18)."""

    RELOGIN = "relogin"  # yellow tray, "Re-login to <bank>", update mode
    FIX_AT_BANK = "fix_at_bank"  # user acts on the bank's own site, then re-login
    ASK_ORIGINAL_USERNAME = "ask_original_username"
    DISCONNECTED = "disconnected"  # ITEM_NOT_FOUND: offer a new link with budget warning
    NO_ACCOUNTS = "no_accounts"  # offer update mode with account selection, or removal
    RETRY_NEXT_RUN = "retry_next_run"  # PRODUCT_NOT_READY, silently
    NOT_APPLICABLE = "not_applicable"  # record and stop calling
    NOT_ENABLED = "not_enabled"  # "recurring detection not available on this plan"
    LINK_ABANDONED = "link_abandoned"  # no Item created; let the user try again
    TRANSIENT = "transient"  # backoff 1, 4, 15 minutes
    RESTART_PAGINATION = "restart_pagination"  # sync mutation: restart from loop cursor
    BUG = "bug"  # anything else: log with request_id, mark the Item's run failed


# The plan's error table, keyed by error_code only (never HTTP status).
ERROR_TABLE: Mapping[str, ErrorAction] = {
    "ITEM_LOGIN_REQUIRED": ErrorAction.RELOGIN,
    "ITEM_LOCKED": ErrorAction.FIX_AT_BANK,
    "USER_SETUP_REQUIRED": ErrorAction.FIX_AT_BANK,
    "PASSWORD_RESET_REQUIRED": ErrorAction.FIX_AT_BANK,
    "INVALID_UPDATED_USERNAME": ErrorAction.ASK_ORIGINAL_USERNAME,
    "ITEM_NOT_FOUND": ErrorAction.DISCONNECTED,
    "NO_ACCOUNTS": ErrorAction.NO_ACCOUNTS,
    "PRODUCT_NOT_READY": ErrorAction.RETRY_NEXT_RUN,
    "PRODUCTS_NOT_SUPPORTED": ErrorAction.NOT_APPLICABLE,
    "NO_LIABILITY_ACCOUNTS": ErrorAction.NOT_APPLICABLE,
    "NO_INVESTMENT_ACCOUNTS": ErrorAction.NOT_APPLICABLE,
    "PRODUCT_NOT_ENABLED": ErrorAction.NOT_ENABLED,
    "INSUFFICIENT_CREDENTIALS": ErrorAction.LINK_ABANDONED,
    "USER_INPUT_TIMEOUT": ErrorAction.LINK_ABANDONED,
    "LINK_ABANDONED": ErrorAction.LINK_ABANDONED,  # poll_link: user closed Link
    "LINK_EXPIRED": ErrorAction.LINK_ABANDONED,  # poll_link: token expired unused
    "RATE_LIMIT_EXCEEDED": ErrorAction.TRANSIENT,
    "INTERNAL_SERVER_ERROR": ErrorAction.TRANSIENT,
    "PLANNED_MAINTENANCE": ErrorAction.TRANSIENT,
    "INSTITUTION_DOWN": ErrorAction.TRANSIENT,
    "INSTITUTION_NOT_RESPONDING": ErrorAction.TRANSIENT,
    "TRANSPORT_ERROR": ErrorAction.TRANSIENT,
    "TIMEOUT": ErrorAction.TRANSIENT,
    "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION": ErrorAction.RESTART_PAGINATION,
}

RETRY_BACKOFF_MINUTES: tuple[int, ...] = (1, 4, 15)


def classify(error_code: str) -> ErrorAction:
    return ERROR_TABLE.get(error_code, ErrorAction.BUG)


@runtime_checkable
class ProductModule(Protocol):
    name: str  # "transactions", "liabilities", "investments", "recurring", ...
    phase: Phase
    status_label: str  # glossary key, e.g. "product.transactions"
    default_weight_ms: int  # progress estimate before any history
    tables: Sequence[TableMap]  # the schema it owns, via field maps
    errors: Mapping[str, ErrorAction]  # product-specific additions to ERROR_TABLE

    def due(self, item: ItemContext, ctx: DueContext) -> bool: ...

    def fetch(
        self,
        provider: ConnectionProvider,
        item: ItemContext,
        should_cancel: Callable[[], bool],
        on_page: Callable[[int, bool], None],
    ) -> list[RawResponse]:
        """Plaid calls only. on_page(pages_done, has_more) drives progress."""
        ...

    def normalize(self, item: ItemContext, raw: list[RawResponse]) -> NormalizedBatch: ...
