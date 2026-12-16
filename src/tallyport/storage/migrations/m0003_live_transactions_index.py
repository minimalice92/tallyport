# SPDX-License-Identifier: Apache-2.0
"""Migration 3: a partial index on live transactions per account.

v_transactions finds each replaced account's first live transaction
(`first_new`: MIN(date) of rows with removed_at IS NULL, grouped by account). Without
this index that step scans every transaction on every read (about 0.4 s at 50,000
rows); with it SQLite reads the answer from the index. Index only: no table, view or
column changes, so no catalog entries.
"""

from __future__ import annotations

from typing import Final

from tallyport.storage.migrations.schema_dsl import CatalogEntry

VERSION: Final = 3
DESCRIPTION: Final = "Partial index on live transactions by account and date"

CATALOG: Final[list[CatalogEntry]] = []


def statements() -> list[str]:
    return [
        "CREATE INDEX IF NOT EXISTS transactions_live_account "
        "ON transactions(account_id, date) WHERE removed_at IS NULL",
    ]
