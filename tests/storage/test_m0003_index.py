# SPDX-License-Identifier: Apache-2.0
"""Migration 3: v_transactions' first_new step reads the partial index."""

from tallyport.storage import migrations
from tallyport.testing import fixture_db


def test_first_live_date_per_account_uses_the_partial_index() -> None:
    db = fixture_db.build(None)
    assert migrations.LATEST >= 3
    plan = " ".join(
        str(row[-1])
        for row in db.execute(
            "EXPLAIN QUERY PLAN SELECT account_id, MIN(date) FROM transactions "
            "WHERE removed_at IS NULL GROUP BY account_id"
        )
    )
    assert "transactions_live_account" in plan, plan
