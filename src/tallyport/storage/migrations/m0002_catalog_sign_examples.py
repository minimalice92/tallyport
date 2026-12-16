# SPDX-License-Identifier: Apache-2.0
"""Migration 2: catalog examples that agree with each column's sign convention.

Migration 1 gave every money column the generic example -12.34, which contradicts
"positive = money out" (v_spending, v_monthly_by_category) and the positive
available balance and credit limit in v_balances_latest. Catalog text only: no
table, view or column changes.
"""

from __future__ import annotations

from typing import Final

from tallyport.storage.migrations.schema_dsl import CatalogEntry

VERSION: Final = 2
DESCRIPTION: Final = "Catalog examples match the sign convention of money columns"

_EXAMPLES: Final = (
    ("v_spending", "amount", "12.34"),
    ("v_spending", "amount_minor", "1234"),
    ("v_monthly_by_category", "total", "12.34"),
    ("v_monthly_by_category", "total_minor", "1234"),
    ("v_balances_latest", "available", "1234.56"),
    ("v_balances_latest", "available_minor", "123456"),
    ("v_balances_latest", "limit", "5000.00"),
    ("v_balances_latest", "limit_minor", "500000"),
)

CATALOG: Final[list[CatalogEntry]] = []


def statements() -> list[str]:
    return [
        f"UPDATE catalog SET example = '{example}' WHERE object = '{obj}' AND column_name = '{col}'"
        for obj, col, example in _EXAMPLES
    ]
