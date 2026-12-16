# SPDX-License-Identifier: Apache-2.0
"""Investments: holdings, securities and investment transactions (phase 2, F24).

Plan, Implementation notes (liabilities and investments):
- /investments/holdings/get has no pagination; one holdings snapshot per account
  per local day. Securities are keyed by security_id, never cusip.
- /investments/transactions/get is not cursor-based: a date window paged with
  count (max 500) and offset. The first run fetches 24 months, later runs a rolling
  30 days; rows are upserted by investment_transaction_id, and rows of the
  re-fetched window that are missing from it are tombstoned (WindowReplace).
- PRODUCT_NOT_READY means "try next run"; NO_INVESTMENT_ACCOUNTS means not
  applicable for this bank.
Due on the first run each day and on Sync now.
"""

from __future__ import annotations

import datetime as dt
import threading
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any, Final

from tallyport.contracts.products import (
    DueContext,
    ErrorAction,
    FieldMap,
    ItemContext,
    NormalizedBatch,
    Phase,
    TableMap,
    WindowReplace,
)
from tallyport.contracts.provider import ConnectionProvider, InvestmentWindow, RawResponse
from tallyport.products.base import (
    Cancelled,
    Clock,
    InvestmentHistory,
    Lookups,
    NoLookups,
    base_ctx,
    build_rows,
    first_run_today,
    local_now,
    resolve_currency,
    state_allows,
    table_map,
    unknown_fields,
)

FIRST_RUN_DAYS: Final = 730  # Plaid keeps at most 24 months
ROLLING_DAYS: Final = 30
PAGE_SIZE: Final = 500
MAX_PAGES: Final = 100  # 50,000 rows; a guard against a total that never converges

HOLDINGS = "/investments/holdings/get"
TRANSACTIONS = "/investments/transactions/get"

_CURRENCY: Final = ("currency", "currency_exponent")

SECURITIES_TABLE = table_map(
    table="securities",
    rows_path="$.securities[*]",
    key=("security_id",),
    fields=(
        FieldMap("security_id", "$.security_id", "TEXT", "text", required=True),
        FieldMap("name", "$.name", "TEXT", "text"),
        FieldMap("ticker_symbol", "$.ticker_symbol", "TEXT", "text"),
        FieldMap("type", "$.type", "TEXT", "text"),
        FieldMap("is_cash_equivalent", "$.is_cash_equivalent", "INTEGER", "bool_to_int"),
        FieldMap("close_price", "$.close_price", "TEXT", "decimal_text"),
        FieldMap("close_price_as_of", "$.close_price_as_of", "TEXT", "text"),
    ),
    context=("currency",),
)

HOLDINGS_TABLE = table_map(
    table="investment_holdings",
    rows_path="$.holdings[*]",
    key=("account_id", "security_id"),  # + as_of_date (context; check_map wants mapped keys)
    fields=(
        FieldMap("account_id", "$.account_id", "TEXT", "text", required=True),
        FieldMap("security_id", "$.security_id", "TEXT", "text", required=True),
        FieldMap("quantity", "$.quantity", "TEXT", "decimal_text", required=True),
        FieldMap("institution_price", "$.institution_price", "TEXT", "decimal_text"),
        FieldMap("institution_price_as_of", "$.institution_price_as_of", "TEXT", "text"),
        FieldMap("institution_value_minor", "$.institution_value", "INTEGER", "decimal_to_minor"),
        FieldMap("cost_basis_minor", "$.cost_basis", "INTEGER", "decimal_to_minor"),
    ),
    context=("as_of_date", *_CURRENCY),
)

INVESTMENT_TRANSACTIONS_TABLE = table_map(
    table="investment_transactions",
    rows_path="$.investment_transactions[*]",
    key=("investment_transaction_id",),
    fields=(
        FieldMap("investment_transaction_id", "$.investment_transaction_id", "TEXT", "text", True),
        FieldMap("account_id", "$.account_id", "TEXT", "text", required=True),
        FieldMap("security_id", "$.security_id", "TEXT", "text"),
        FieldMap("date", "$.date", "TEXT", "text", required=True),
        FieldMap("name", "$.name", "TEXT", "text_or_empty"),
        FieldMap("type", "$.type", "TEXT", "text_or_empty"),
        FieldMap("subtype", "$.subtype", "TEXT", "text"),
        FieldMap("quantity", "$.quantity", "TEXT", "decimal_text"),
        FieldMap("price", "$.price", "TEXT", "decimal_text"),
        FieldMap("amount_minor", "$.amount", "INTEGER", "decimal_to_minor", required=True),
        FieldMap("fees_minor", "$.fees", "INTEGER", "decimal_to_minor"),
    ),
    context=_CURRENCY,
)


def history_complete(item: ItemContext, history: InvestmentHistory | None) -> bool:
    """Right after a link Plaid's investment history fills in over a day or more, so
    the full window is requested until the earliest date stops moving: complete when
    the earliest stored transaction was first stored on an earlier local day than the
    last successful sync, i.e. a full-window run on a later day found nothing older.
    An account with no investment transactions yet keeps the full window."""
    if history is None or item.last_success is None:
        return False
    tz = item.last_success.tzinfo
    return history.first_stored_at.astimezone(tz).date() < item.last_success.date()


def window_for(
    item: ItemContext, today: dt.date, history: InvestmentHistory | None = None
) -> InvestmentWindow:
    days = ROLLING_DAYS if history_complete(item, history) else FIRST_RUN_DAYS
    return InvestmentWindow(start_date=today - dt.timedelta(days=days), end_date=today)


def _amount_ctx(base: Mapping[str, Any], obj: Mapping[str, Any]) -> Mapping[str, Any]:
    return dict(base) | resolve_currency(
        obj.get("iso_currency_code"), obj.get("unofficial_currency_code")
    )


def _security_ctx(base: Mapping[str, Any], obj: Mapping[str, Any]) -> Mapping[str, Any]:
    price_currency = obj.get("iso_currency_code") or obj.get("unofficial_currency_code")
    return dict(base) | {"currency": None if price_currency is None else str(price_currency)}


class InvestmentsModule:
    name = "investments"
    phase = Phase.DETAIL
    status_label = "product.investments"
    default_weight_ms = 2000
    tables: Sequence[TableMap] = (SECURITIES_TABLE, HOLDINGS_TABLE, INVESTMENT_TRANSACTIONS_TABLE)
    errors: Mapping[str, ErrorAction] = {"ADDITIONAL_CONSENT_REQUIRED": ErrorAction.NOT_APPLICABLE}

    def __init__(self, clock: Clock = local_now, lookups: Lookups | None = None) -> None:
        self._clock = clock
        self._lookups: Lookups = lookups or NoLookups()
        # The window fetched per Item, for normalize (fetch and normalize of one bank run
        # in its own thread, one after the other).
        # A window only partly fetched (page guard hit) must not tombstone anything.
        self._windows: dict[str, tuple[InvestmentWindow, bool]] = {}
        self._lock = threading.Lock()

    def due(self, item: ItemContext, ctx: DueContext) -> bool:
        return state_allows(item, ctx) and (ctx.sync_now or first_run_today(item, ctx))

    def fetch(
        self,
        provider: ConnectionProvider,
        item: ItemContext,
        should_cancel: Callable[[], bool],
        on_page: Callable[[int, bool], None],
    ) -> list[RawResponse]:
        out = [provider.get_holdings(item.access_token)]
        on_page(1, True)
        history = self._lookups.investment_history(item.item_id)
        window = window_for(item, self._clock().date(), history)
        offset = 0
        complete = False
        for _ in range(MAX_PAGES):
            if should_cancel():
                raise Cancelled
            resp = provider.get_investment_transactions(
                item.access_token,
                InvestmentWindow(window.start_date, window.end_date, PAGE_SIZE, offset),
            )
            out.append(resp)
            got = len(resp.data.get("investment_transactions") or ())
            total = int(resp.data.get("total_investment_transactions") or 0)
            offset += got
            more = got > 0 and offset < total
            on_page(len(out), more)
            if not more:
                complete = True
                break
        with self._lock:
            self._windows[item.item_id] = (window, complete)
        return out

    def normalize(self, item: ItemContext, raw: list[RawResponse]) -> NormalizedBatch:
        batch = NormalizedBatch(product=self.name, raw=list(raw))
        now = self._clock()
        with self._lock:
            fetched = self._windows.pop(item.item_id, None)
        window, complete = fetched or (
            window_for(item, now.date(), self._lookups.investment_history(item.item_id)),
            True,
        )
        excluded = item.excluded_account_ids
        securities: dict[str, Mapping[str, Any]] = {}
        holdings: list[Mapping[str, Any]] = []
        txns: dict[str, Mapping[str, Any]] = {}
        investment_accounts: set[str] = set()
        saw_transactions = False
        for resp in raw:
            base = base_ctx(item, resp, now)
            for row in build_rows(SECURITIES_TABLE, resp, partial(_security_ctx, base)):
                securities[row["security_id"]] = row
            if resp.endpoint == HOLDINGS:
                holdings += build_rows(HOLDINGS_TABLE, resp, partial(_amount_ctx, base), excluded)
            elif resp.endpoint == TRANSACTIONS:
                saw_transactions = True
                for a in resp.data.get("accounts") or ():
                    if a.get("type") == "investment" and a.get("account_id") not in excluded:
                        investment_accounts.add(str(a["account_id"]))
                for row in build_rows(
                    INVESTMENT_TRANSACTIONS_TABLE, resp, partial(_amount_ctx, base), excluded
                ):
                    txns[row["investment_transaction_id"]] = row
        batch.rows = {
            "securities": list(securities.values()),
            "investment_holdings": holdings,
            "investment_transactions": list(txns.values()),
        }
        if saw_transactions and investment_accounts and complete:
            batch.windows = [
                WindowReplace(
                    "investment_transactions",
                    frozenset(investment_accounts),
                    window.start_date,
                    window.end_date,
                )
            ]
        batch.unknown_fields = unknown_fields(raw)
        return batch


__all__ = [
    "FIRST_RUN_DAYS",
    "HOLDINGS_TABLE",
    "INVESTMENT_TRANSACTIONS_TABLE",
    "ROLLING_DAYS",
    "SECURITIES_TABLE",
    "InvestmentsModule",
    "window_for",
]
