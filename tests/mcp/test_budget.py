# SPDX-License-Identifier: Apache-2.0
"""Token and size budgets (plan: AI access, Acceptance): all tool definitions under
1,500 tokens, and every result under 8,000 characters on 50,000 transactions."""

from __future__ import annotations

import json
import math
import re
import shutil
import time
from pathlib import Path
from typing import Any, Final

import pytest

from tallyport.mcp import results, tools
from tallyport.reader import open_reader
from tallyport.storage.cipher import open_encrypted
from tallyport.testing import fixture_db

from .conftest import NOW, fixture_store, set_settings

TOKEN_BUDGET = 1500
CHARS_PER_TOKEN = 3


def estimate_tokens(text: str) -> int:
    """A pessimistic estimate: one token per 3 characters. Current tokenizers average
    about 3.5 to 4 characters per token on compact JSON with English words."""
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def test_estimator_is_pessimistic_on_plain_text() -> None:
    # About 1.3 tokens per English word with real tokenizers.
    sentence = "Start here for totals and drill down with transactions afterwards."
    assert estimate_tokens(sentence) >= 1.3 * len(sentence.split())


def test_tool_definitions_fit_the_token_budget() -> None:
    every_tool = [t.definition() for t in tools.TOOLS]  # sql included
    text = json.dumps({"tools": every_tool}, separators=(",", ":"))
    used = estimate_tokens(text)
    assert used < TOKEN_BUDGET, f"tool definitions use about {used} tokens"


def test_definitions_are_flat() -> None:
    for t in tools.TOOLS:
        d = t.definition()
        assert re.fullmatch(r"[a-z_]+", d["name"])
        props = d["inputSchema"]["properties"]
        for p in props.values():
            assert p["type"] in ("string", "integer", "boolean")
            assert not {"$ref", "oneOf", "anyOf", "allOf", "properties", "items"} & set(p)
    assert [t.name for t in tools.TOOLS][:2] == ["status", "spending"]  # totals first
    assert len(tools.TOOLS) == 10


@pytest.fixture(scope="module")
def big_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("big") / "big.sqlcipher"
    fixture_db.build(path, transactions=50_000).close()
    return path


BIG_CALLS: list[tuple[str, dict[str, Any]]] = [
    ("status", {}),
    ("spending", {"from": "2000-01-01"}),
    ("spending", {"from": "2000-01-01", "by": "merchant", "limit": 500}),
    ("spending", {"from": "2000-01-01", "by": "month", "limit": 500}),
    ("spending", {"from": "2000-01-01", "by": "subcategory", "limit": 500}),
    ("accounts", {}),
    ("transactions", {}),
    ("transactions", {"from": "2000-01-01", "limit": 500}),
    ("transactions", {"from": "2000-01-01", "text": "a", "min": "1", "limit": 500}),
    ("transactions", {"from": "2000-01-01", "fields": ",".join(tools.TXN_FIELDS), "limit": 500}),
    ("balances_history", {"from": "2000-01-01"}),
    ("cards_and_loans", {}),
    ("recurring", {"limit": 500}),
    ("investments", {"limit": 500}),
    ("describe", {}),
    ("describe", {"name": "v_transactions"}),
    ("sql", {"query": "SELECT * FROM v_transactions", "limit": 500}),
    ("sql", {"query": "SELECT * FROM v_spending ORDER BY amount_minor DESC", "limit": 500}),
]


# A tool's time as a multiple of one cold read of v_transactions on the same machine
# (about 0.4 s for 50,000 rows on a desktop). v_spending pairs transfers across all
# posted rows, so a spending call costs about 1.7 floors whatever the range.
FLOOR_FACTOR: Final = {"transactions": 1.5, "spending": 10.0, "sql": 10.0}
SLACK_S: Final = 0.15


def view_floor(path: Path) -> float:
    """This machine's speed: the best of three cold full scans of the transactions
    table reading every row's stored JSON. No index can shorten it, so it tracks the
    runner, not the schema (an index once made a v_transactions read nearly free and
    the ratios meaningless)."""
    best = float("inf")
    for _ in range(3):
        conn = open_encrypted(path, fixture_db.FIXTURE_KEY, read_only=True)
        try:
            started = time.monotonic()
            conn.execute("SELECT count(*), sum(length(plaid_json)) FROM transactions").fetchall()
            best = min(best, time.monotonic() - started)
        finally:
            conn.close()
    return best


@pytest.mark.parametrize("hidden", [[], ["Family"]])
def test_fifty_thousand_transactions_stay_capped_and_fast(
    big_db: Path, tmp_path: Path, hidden: list[str]
) -> None:
    path = tmp_path / "big.sqlcipher"
    shutil.copyfile(big_db, path)
    set_settings(path, {"ai.allow_sql": True, "ai.hidden_groups": hidden})
    store = fixture_store()
    box = tools.Toolbox(lambda: open_reader(store, path=path), clock=lambda: NOW)
    count = box.call_tool("sql", {"query": "SELECT COUNT(*) AS n FROM v_transactions"})
    assert int(count.text.splitlines()[-1]) > (20_000 if hidden else 45_000)
    floor = view_floor(path)
    for name, args in BIG_CALLS:
        started = time.monotonic()
        res = box.call_tool(name, args)
        elapsed = time.monotonic() - started
        assert not res.is_error, (name, args, res.text)
        assert len(res.text) <= results.MAX_CHARS, (name, args, len(res.text))
        # Measured against this machine's own full scan of the table, so a slow runner
        # scales both sides. Page tools read through indexes (about 0.5x the scan);
        # building every row (a full count, or a hidden-group filter the planner can't
        # push down) costs several scans and fails the 1.5x limit. Spending and sql
        # over v_spending aggregate everything (about 7x today; see the backlog).
        budget = FLOOR_FACTOR.get(name, 1.0) * floor + SLACK_S
        assert elapsed < budget, (name, args, round(elapsed, 3), round(floor, 3))
