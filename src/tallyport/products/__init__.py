# SPDX-License-Identifier: Apache-2.0
"""Product modules (contracts.products.ProductModule), one per Plaid product.

REGISTRY is the one list the sync loop, progress, Connections and the catalog read
(rule 23). Adding a product is a new module here plus its migration, catalog
entries, recorded fixtures and tests; the core never names a product.

`build_registry` gives modules the clock and the lookups the engine supplies
(account currencies, the previous recurring streams); REGISTRY uses the defaults
and serves introspection (names, tables, field maps).
"""

from __future__ import annotations

from tallyport.contracts.products import ProductModule
from tallyport.products.accounts import AccountsModule
from tallyport.products.base import Clock, Lookups, local_now
from tallyport.products.investments import InvestmentsModule
from tallyport.products.liabilities import LiabilitiesModule
from tallyport.products.recurring import RecurringModule
from tallyport.products.transactions import TransactionsModule


def build_registry(
    clock: Clock = local_now, lookups: Lookups | None = None
) -> tuple[ProductModule, ...]:
    """Phase order: transactions (fresh), then liabilities, investments, recurring."""
    return (
        TransactionsModule(clock),
        LiabilitiesModule(clock),
        InvestmentsModule(clock, lookups),
        RecurringModule(clock, lookups),
    )


REGISTRY: tuple[ProductModule, ...] = build_registry()
ACCOUNTS = AccountsModule()

__all__ = ["ACCOUNTS", "REGISTRY", "AccountsModule", "build_registry"]
