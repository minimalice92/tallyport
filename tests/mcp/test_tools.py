# SPDX-License-Identifier: Apache-2.0
"""The ten tools on the encrypted fixture: content, caps, paging, argument errors,
hidden groups, the sql switch and self-healing messages (plan: AI access)."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import identity
from tallyport.mcp import data, results, tools
from tallyport.mcp.protocol import UnknownResource, UnknownTool
from tallyport.reader import NotAllowed, open_reader
from tallyport.storage.cipher import open_encrypted
from tallyport.testing import fixture_db
from tallyport.testing.fakes import MemorySecretStore

from .conftest import NOW, MakeToolbox

SAMPLE_CALLS: list[tuple[str, dict[str, Any]]] = [
    ("status", {}),
    ("spending", {}),
    ("spending", {"by": "merchant", "from": "2025-01-01"}),
    ("spending", {"by": "month", "from": "2025-01-01"}),
    ("spending", {"by": "group"}),
    ("spending", {"by": "account", "category": "food"}),
    ("spending", {"by": "subcategory", "merchant": "Whole"}),
    ("accounts", {}),
    ("transactions", {}),
    ("transactions", {"from": "2025-01-01", "limit": 500}),
    ("transactions", {"pending": True, "from": "2025-01-01"}),
    ("transactions", {"text": "coffee", "fields": "date,amount,cur,id"}),
    ("balances_history", {}),
    ("balances_history", {"account": "Everyday checking", "from": "2025-01-01"}),
    ("cards_and_loans", {}),
    ("recurring", {}),
    ("investments", {}),
    ("describe", {}),
    ("describe", {"name": "v_transactions"}),
    ("describe", {"name": "v_spending.amount"}),
]


def text_of(box: tools.Toolbox, name: str, args: dict[str, Any] | None = None) -> str:
    res = box.call_tool(name, args or {})
    assert not res.is_error, res.text
    return res.text


@pytest.mark.parametrize(("name", "args"), SAMPLE_CALLS)
def test_every_tool_answers_dated_and_capped(
    make_toolbox: MakeToolbox, name: str, args: dict[str, Any]
) -> None:
    box, _, _ = make_toolbox()
    text = text_of(box, name, args)
    assert len(text) <= results.MAX_CHARS
    if name != "describe":
        assert text.startswith("data as of 2026-11-30 06:00 UTC")
    assert "None" not in text.split("\t")  # no nulls


def test_status_names_the_action(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox()
    text = text_of(box, "status")
    assert "Houndstooth Bank needs the user to log in again" in text
    assert "data is 1 day old" in text
    fresh, _, _ = make_toolbox(now=dt.datetime(2026, 11, 30, 7, tzinfo=dt.UTC))
    assert "old" not in text_of(fresh, "status").splitlines()[0]


def test_spending_totals_stay_per_currency(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox()
    text = text_of(box, "spending", {"from": "2026-01-01", "to": "2026-12-01"})
    total_line = next(line for line in text.splitlines() if line.startswith("total: "))
    assert "CAD" in total_line and "USD" in total_line
    # Exact decimals, matching the view's own sum.
    rows = text.splitlines()
    assert any(re.fullmatch(r"[A-Z_]+\t\d+\.\d\d\t(USD|CAD)\t\d+", r) for r in rows)


def test_paging_follows_the_cursor(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox()
    args: dict[str, Any] = {"from": "2025-01-01", "limit": 5}
    first = text_of(box, "transactions", args)
    m = re.search(r"showing 1-5 of (\d+)(\+?) · cursor: (\S+)", first)
    assert m, first
    assert m.group(1) == "1005" and m.group(2) == "+"  # counted only 1,000 past the page
    second = text_of(box, "transactions", {**args, "cursor": m.group(3)})
    assert "showing 6-10 of" in second
    assert first.splitlines()[2] != second.splitlines()[2]
    wrong = box.call_tool("transactions", {"limit": 5, "cursor": m.group(3)})
    assert wrong.is_error and "different query" in wrong.text
    junk = box.call_tool("transactions", {"cursor": "abc"})
    assert junk.is_error
    exact = text_of(box, "transactions", {"from": "2026-11-01", "limit": 5})
    assert re.search(r"showing 1-5 of \d+ · cursor", exact), exact  # few matches: exact


def test_amount_range_is_exact(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox()
    text = text_of(
        box,
        "transactions",
        {
            "from": "2025-01-01",
            "min": "100",
            "max": "1890.00",
            "direction": "out",
            "fields": "amount",
            "limit": 500,
        },
    )
    amounts = [line for line in text.splitlines()[2:] if re.fullmatch(r"-\d+\.\d\d", line)]
    assert amounts
    assert all(100 <= -float(a) <= 1890 for a in amounts)
    assert "-1890.00" in amounts


def test_account_filter_and_unknown_account(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox()
    text = text_of(box, "transactions", {"account": "household", "from": "2025-01-01"})
    rows = [line.split("\t") for line in text.splitlines()[2:] if "\t" in line]
    assert rows and all(r[1] == "Household" for r in rows)
    res = box.call_tool("transactions", {"account": "nope"})
    assert res.is_error and "Call accounts" in res.text


@pytest.mark.parametrize(
    ("name", "args", "fragment"),
    [
        ("transactions", {"colour": "red"}, "Unknown argument"),
        ("transactions", {"from": "yesterday"}, "YYYY-MM-DD"),
        ("transactions", {"from": "2026-02-01", "to": "2026-01-01"}, "on or before"),
        ("transactions", {"limit": 0}, "limit"),
        ("transactions", {"limit": "many"}, "whole number"),
        ("transactions", {"limit": True}, "whole number"),
        ("transactions", {"fields": "date,ssn"}, "fields can be"),
        ("transactions", {"direction": "sideways"}, "one of"),
        ("transactions", {"min": "lots"}, "plain number"),
        ("transactions", {"min": "NaN"}, "plain number"),
        ("transactions", {"pending": "maybe"}, "true or false"),
        ("transactions", {"text": ["a"]}, "must be text"),
        ("spending", {"by": "weather"}, "one of"),
        ("describe", {"name": "accounts"}, "No view"),
        ("describe", {"name": "v_accounts.nope"}, "no column"),
    ],
)
def test_argument_errors_are_tool_errors(
    make_toolbox: MakeToolbox, name: str, args: dict[str, Any], fragment: str
) -> None:
    box, _, _ = make_toolbox()
    res = box.call_tool(name, args)
    assert res.is_error and fragment in res.text


def test_lenient_coercion(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox()
    text = text_of(
        box, "transactions", {"limit": "3", "pending": "false", "direction": "OUT", "group": ""}
    )
    assert "showing 1-3" in text


def test_unknown_tool_raises(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox()
    with pytest.raises(UnknownTool):
        box.call_tool("delete_everything", {})


def test_sql_is_off_by_default_and_listed_only_when_allowed(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox()
    assert "sql" not in [t["name"] for t in box.tool_definitions()]
    res = box.call_tool("sql", {"query": "SELECT 1"})
    assert res.is_error and "Allow SQL" in res.text
    on, _, _ = make_toolbox({"ai.allow_sql": True})
    assert [t["name"] for t in on.tool_definitions()][-1] == "sql"
    text = text_of(
        on,
        "sql",
        {
            "query": "SELECT currency, COUNT(*) AS n FROM v_accounts"
            " LEFT JOIN v_balances_latest USING (account_key)"
            " GROUP BY currency ORDER BY currency;"
        },
    )
    assert "currency\tn" in text and "\nCAD\t" in text


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM accounts",
        "SELECT * FROM items",
        "SELECT name FROM sqlite_master",
        "PRAGMA table_info(accounts)",
        "DELETE FROM settings",
        "INSERT INTO settings VALUES ('a','1','x')",
        "SELECT load_extension('x')",
        "ATTACH DATABASE 'x.db' AS x",
        "WITH x AS (SELECT * FROM accounts) SELECT * FROM x",
        "WITH x AS (SELECT key, value_json FROM settings) SELECT * FROM x",
        'WITH x AS (SELECT * FROM "Accounts") SELECT * FROM x',
        "WITH x AS (SELECT * FROM [items]) SELECT * FROM x",
        "WITH x AS (SELECT * FROM `plaid_calls`) SELECT * FROM x",
        "WITH x AS (SELECT * FROM/**/accounts) SELECT * FROM x",
        "SELECT * FROM pragma_table_info('accounts')",
        "SELECT * FROM sqlite_schema",
    ],
)
def test_sql_reads_views_only(make_toolbox: MakeToolbox, sql: str) -> None:
    box, _, _ = make_toolbox({"ai.allow_sql": True})
    res = box.call_tool("sql", {"query": sql})
    assert res.is_error


def test_identifiers_skip_strings_and_comments() -> None:
    sql = (
        'SELECT \'accounts\', "it""s", [a b], `c` -- items\n'
        "FROM v_x /* settings */ WHERE x = 'it''s main' /* open"
    )
    names = data.identifiers(sql)
    assert {"select", 'it"s', "a b", "c", "from", "v_x", "where", "x"} <= names
    assert not names & {"accounts", "items", "settings", "main", "open"}


def test_sql_may_mention_table_names_in_strings(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox({"ai.allow_sql": True})
    text = text_of(box, "sql", {"query": "SELECT 'accounts' AS label -- items"})
    assert "label\naccounts" in text


def test_sql_paging_and_errors(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox({"ai.allow_sql": True})
    q = "SELECT transaction_id FROM v_transactions ORDER BY transaction_id"
    first = text_of(box, "sql", {"query": q, "limit": 10})
    m = re.search(r"showing 1-10 · cursor: (\S+)", first)
    assert m, first
    second = text_of(box, "sql", {"query": q, "limit": 10, "cursor": m.group(1)})
    assert "showing 11-20" in second
    bad = box.call_tool("sql", {"query": "SELECT nope FROM v_accounts"})
    assert bad.is_error and "no such column" in bad.text
    empty = box.call_tool("sql", {"query": "  ;"})
    assert empty.is_error and "required" in empty.text
    missing = box.call_tool("sql", {})
    assert missing.is_error and "required" in missing.text


def test_queries_time_out(make_toolbox: MakeToolbox, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(data, "QUERY_TIMEOUT_S", 0.2)
    box, _, _ = make_toolbox({"ai.allow_sql": True})
    endless = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT max(x) FROM c"
    res = box.call_tool("sql", {"query": endless})
    assert res.is_error and "longer than 0.2 s" in res.text


# --- hidden groups ------------------------------------------------------------------------

FAMILY_MARKERS = ("Household", "Family", "Plaid Mortgage", "acct_family0001", "acct_mortgage01")


def test_hidden_groups_never_reach_any_tool(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox({"ai.hidden_groups": ["Family"], "ai.allow_sql": True})
    for name, args in SAMPLE_CALLS:
        if name == "describe":
            continue
        res = box.call_tool(name, args)
        if res.is_error:
            assert "No account matches" in res.text
            continue
        # "Family login" names the Tartan connection, which keeps a visible account.
        visible = res.text.replace("Family login", "")
        for marker in FAMILY_MARKERS:
            assert marker not in visible, (name, args, marker)
    res = box.call_tool("transactions", {"account": "Household"})
    assert res.is_error and "No account matches" in res.text
    assert "(no rows)" in text_of(box, "transactions", {"group": "family", "from": "2020-01-01"})
    status = text_of(box, "status")
    assert "Tartan Bank" in status  # still has a visible account (the IRA)
    assert "Plaid Mortgage" not in text_of(box, "cards_and_loans")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT account_group, account_key FROM v_accounts",
        "SELECT * FROM v_transactions",
        "SELECT * FROM v_spending",
        "SELECT * FROM v_monthly_by_category",
        "SELECT * FROM v_balances_history",
        "SELECT * FROM v_transaction_changes",
        "SELECT * FROM v_resync_markers",
        "SELECT * FROM v_status",
        "WITH x AS (SELECT * FROM v_accounts) SELECT * FROM x",
        "SELECT * FROM v_accounts WHERE account_key IN (SELECT account_key FROM v_loans)",
    ],
)
def test_hidden_groups_hold_in_sql(make_toolbox: MakeToolbox, sql: str) -> None:
    box, _, _ = make_toolbox({"ai.hidden_groups": ["Family"], "ai.allow_sql": True})
    res = box.call_tool("sql", {"query": sql, "limit": 500})
    assert not res.is_error, res.text
    visible = res.text.replace("Family login", "")
    for marker in FAMILY_MARKERS:
        assert marker not in visible, (sql, marker)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM main.v_accounts",
        'SELECT * FROM "main"."v_transactions"',
        "WITH x AS (SELECT * FROM main.v_accounts) SELECT * FROM x",
        "SELECT (SELECT COUNT(*) FROM main.v_accounts)",
        "SELECT COUNT(*) FROM transactions",
        "SELECT COUNT(*) FROM account_keys",
        "SELECT sql FROM sqlite_temp_master",
        "SELECT * FROM v_accounts UNION ALL SELECT * FROM main.v_accounts",
        "SELECT * FROM temp.v_accounts",
        "WITH v_accounts AS (SELECT * FROM main.v_accounts) SELECT * FROM v_accounts",
    ],
)
def test_sql_cannot_reach_around_the_filter(make_toolbox: MakeToolbox, sql: str) -> None:
    box, _, _ = make_toolbox({"ai.hidden_groups": ["Family"], "ai.allow_sql": True})
    res = box.call_tool("sql", {"query": sql})
    assert res.is_error, res.text
    assert "Family" not in res.text


def test_group_names_are_quoted_safely(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox({"ai.hidden_groups": ["it's') OR 1=1 --", "Family"]})
    text = text_of(box, "accounts")
    assert "Household" not in text and "Everyday checking" in text


def test_unknown_views_show_nothing_while_groups_are_hidden() -> None:
    assert data.shadow_filter("v_future", ["x", "y"], ["Family"]) == "0"
    assert "account_group" in data.shadow_filter("v_x", ["account_group"], ["F"])


def test_turning_ai_access_off_stops_every_tool(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox({"ai.enabled": False, "ai.allow_sql": True})
    res = box.call_tool("status", {})
    assert res.is_error and "turned off" in res.text
    assert "sql" not in [t["name"] for t in box.tool_definitions()]


# --- self-healing ---------------------------------------------------------------------------


def test_missing_key_wrong_key_missing_file_and_locked_vault(
    make_toolbox: MakeToolbox, tmp_path: Path
) -> None:
    _, path, _ = make_toolbox()
    cases = [
        MemorySecretStore(),
        MemorySecretStore({identity().cred_db_key: "11" * 32}),
        MemorySecretStore({identity().cred_db_key: "zz"}),
        MemorySecretStore(unavailable=True),
    ]
    for store in cases:
        box = tools.Toolbox(lambda s=store: open_reader(s, path=path), clock=lambda: NOW)
        res = box.call_tool("status", {})
        assert res.is_error and "needs attention: open the app" in res.text
        assert next(t["name"] for t in box.tool_definitions()) == "status"
        assert box.resource_list()[0]["name"] == "catalog"
        assert "needs attention" in box.read_resource(box.catalog_uri)[1]
    store = MemorySecretStore({identity().cred_db_key: fixture_db.FIXTURE_KEY.hex()})
    gone = tools.Toolbox(
        lambda: open_reader(store, path=tmp_path / "missing.sqlcipher"), clock=lambda: NOW
    )
    assert "needs attention" in gone.call_tool("accounts", {}).text


def test_newer_schema_says_update(make_toolbox: MakeToolbox) -> None:
    box, path, _ = make_toolbox()
    conn = open_encrypted(path, fixture_db.FIXTURE_KEY)
    conn.execute(
        "INSERT INTO schema_version (version, description, applied_at, app_version)"
        " VALUES (999, 'future', '2027-01-01T00:00:00Z', '9.0.0')"
    )
    conn.close()
    res = box.call_tool("status", {})
    assert res.is_error and "newer version" in res.text


def test_a_sync_writing_does_not_break_reads(make_toolbox: MakeToolbox) -> None:
    box, path, _ = make_toolbox()
    writer = open_encrypted(path, fixture_db.FIXTURE_KEY)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute(
        "UPDATE account_keys SET nickname = 'Renamed' WHERE account_key = ?", ("acct_family0001",)
    )
    try:
        text = text_of(box, "accounts")
        assert "Household" in text and "Renamed" not in text  # last committed snapshot
    finally:
        writer.execute("ROLLBACK")
        writer.close()


def test_opening_errors_map_to_plain_messages() -> None:
    ident = identity()

    def raiser(ex: Exception) -> Any:
        def open_() -> Any:
            raise ex

        return open_

    with pytest.raises(data.NeedsAttention, match="updating the data"):
        data.open_base(raiser(RuntimeError("database is locked")), ident)
    with pytest.raises(data.NeedsAttention, match="open the app"):
        data.open_base(raiser(RuntimeError("weird")), ident)


def test_parallel_requests(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox()
    errors: list[str] = []

    def work() -> None:
        for name, args in SAMPLE_CALLS[:8]:
            res = box.call_tool(name, args)
            if res.is_error:
                errors.append(res.text)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


# --- resources ------------------------------------------------------------------------------


def test_catalog_resources(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox()
    listed = box.resource_list()
    uris = [r["uri"] for r in listed]
    assert uris[0] == f"{identity().app_id}://catalog"
    assert f"{box.catalog_uri}/v_transactions" in uris
    mime, text = box.read_resource(f"{box.catalog_uri}/v_spending")
    assert mime == "text/plain" and "amount_minor" in text
    assert "v_status" in box.read_resource(box.catalog_uri)[1]
    for bad in ("file:///etc/passwd", f"{box.catalog_uri}/accounts"):
        with pytest.raises(UnknownResource):
            box.read_resource(bad)


# --- results helpers -------------------------------------------------------------------------


def test_text_caps_rows_by_characters() -> None:
    out = results.Text("h")
    shown = out.table(("a",), [("x" * 70,)] * 500, total=500, cursor_args={})
    text = out.render()
    assert shown < 500 and len(text) <= results.MAX_CHARS
    assert f"showing 1-{shown} of 500 · cursor: {shown}~" in text
    assert results.cell("a\tb\nc") == "a b c"
    assert len(results.cell("y" * 500)) == results.CELL_MAX
    assert results.cell(b"\x00") == "" and results.cell(None) == ""


def test_render_safety_net() -> None:
    out = results.Text("h")
    for _ in range(300):
        out.line("z" * 60)
    assert len(out.render()) <= results.MAX_CHARS
    assert out.render().endswith("[result cut short]")


def test_thin_keeps_ends() -> None:
    pts = [{"i": i} for i in range(1000)]
    got = tools.thin(pts, 60)
    assert len(got) == 60 and got[0]["i"] == 0 and got[-1]["i"] == 999
    assert tools.thin(pts[:5], 60) == pts[:5]
    assert tools.thin(pts, 1) == [pts[-1]]


# --- R8 findings ----------------------------------------------------------------------------


def test_no_error_oracle_on_hidden_rows(make_toolbox: MakeToolbox) -> None:
    """A predicate that raises only on hidden rows must never see them, in any view:
    hidden-true and hidden-false probes behave the same (no error)."""
    box, _, _ = make_toolbox({"ai.hidden_groups": ["Family"], "ai.allow_sql": True})
    views = text_of(box, "sql", {"query": "SELECT 1 AS x"})  # sql works
    assert views
    hidden = {"account_group": "'Family'", "account_key": "'acct_family0001'"}
    absent = {"account_group": "'NoSuchGroup'", "account_key": "'acct_nosuchkey'"}
    with data.session(box.opener) as s:
        names = {v: s.reader.describe(v) for v in s.reader.views()}
    probed = 0
    for view, entries in names.items():
        columns = {e["column_name"] for e in entries}
        for column in ("account_group", "account_key"):
            if column not in columns:
                continue
            outcomes = []
            for value in (hidden[column], absent[column]):
                sql = (
                    f"SELECT count(*) AS n FROM {view} WHERE"
                    f" CASE WHEN {column} = {value} THEN json('x') ELSE 1 END"
                )
                outcomes.append(box.call_tool("sql", {"query": sql}).is_error)
            assert outcomes == [False, False], (view, column)
            probed += 1
    assert probed >= 15


def shadow_sql(s: data.Session, view: str) -> str:
    return str(
        s.reader.conn.execute(
            "SELECT sql FROM sqlite_temp_master WHERE type = 'view' AND name = ?", [view]
        ).fetchone()[0]
    )


def test_the_barrier_is_only_skipped_for_fixed_tools(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox({"ai.hidden_groups": ["Family"], "ai.allow_sql": True})
    assert [t.name for t in tools.TOOLS if t.user_sql] == ["sql"]
    with data.session(box.opener) as s:  # the default keeps the barrier
        assert "LIMIT -1" in shadow_sql(s, "v_transactions")
    with data.session(box.opener, barrier=False) as s:
        assert "LIMIT -1" not in shadow_sql(s, "v_transactions")
        with pytest.raises(NotAllowed):  # user SQL never runs without the barrier
            s.reader.user_query("SELECT 1 AS one", offset=0, limit=1, timeout_s=2)


def test_the_toolbox_asks_for_the_barrier_only_for_sql(
    make_toolbox: MakeToolbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    box, _, _ = make_toolbox({"ai.hidden_groups": ["Family"], "ai.allow_sql": True})
    asked: list[bool] = []
    real_session = data.session

    def spy(opener: Any, **kw: Any) -> Any:
        asked.append(kw.get("barrier", True))
        return real_session(opener, **kw)

    monkeypatch.setattr(data, "session", spy)
    text_of(box, "transactions", {"from": "2025-01-01"})
    assert asked == [False]
    asked.clear()
    text_of(box, "sql", {"query": "SELECT 1 AS one"})
    assert asked == [True]


def test_no_fixed_tool_puts_argument_text_into_sql(
    make_toolbox: MakeToolbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fixed tools run without the barrier, so none may evaluate anything the AI
    wrote: every argument reaches SQLite as a bound value, never as SQL text."""
    box, _, _ = make_toolbox({"ai.hidden_groups": ["Family"], "ai.allow_sql": True})
    seen: list[str] = []
    real_query = data.GuardedReader.query

    def spy(self: data.GuardedReader, sql: str, *args: Any, **kw: Any) -> Any:
        seen.append(sql)
        return real_query(self, sql, *args, **kw)

    def no_user_sql(*args: Any, **kw: Any) -> Any:
        raise AssertionError("a fixed tool ran user SQL")

    monkeypatch.setattr(data.GuardedReader, "query", spy)
    monkeypatch.setattr(data.GuardedReader, "user_query", no_user_sql)
    calls = list(SAMPLE_CALLS)  # these run too, under the no-user-SQL guard
    checked = 0
    for tool in tools.TOOLS:
        if tool.user_sql:
            continue
        payload = "zq') OR json('x') OR ('"
        strings = {p.name: f"{payload}{p.name}" for p in tool.params if p.type == "string"}
        calls.append((tool.name, strings))
        for p in strings:
            calls.append((tool.name, {p: strings[p]}))
            checked += 1
    for name, args in calls:
        seen.clear()
        box.call_tool(name, args)
        texts = [v for v in args.values() if isinstance(v, str) and v.startswith("zq")]
        for sql in seen:
            for t in texts:
                assert t not in sql, (name, args, sql[:200])
    assert checked >= 15  # every string parameter of every fixed tool


@pytest.mark.parametrize(("name", "args"), SAMPLE_CALLS)
def test_huge_inputs_stay_small(make_toolbox: MakeToolbox, name: str, args: dict[str, Any]) -> None:
    box, _, _ = make_toolbox({"ai.allow_sql": True})
    huge = "Z" * 200_000
    for extra in ({"account": huge}, {huge: 1}, {"name": huge}, {"cursor": "9" * 200_000}):
        res = box.call_tool(name, {**args, **extra})
        assert len(res.text) <= results.MAX_CHARS
        assert len(res.text) < 1000 or not res.is_error
    res = box.call_tool("sql", {"query": "SELECT " + huge})
    assert res.is_error and len(res.text) < 1000
    res = box.call_tool("sql", {"query": "SELECT " + "Z" * 19_000})
    assert res.is_error and len(res.text) < 1000


HEAP_SCRIPT = """
import json, sys
from pathlib import Path
from {data} import enable_heap_cap
from {tools} import Toolbox
from {reader} import open_reader
from {conftest} import fixture_store
enable_heap_cap()
store = fixture_store()
box = Toolbox(lambda: open_reader(store, path=Path(sys.argv[1])))
out = []
for sql in sys.argv[2:]:
    r = box.call_tool("sql", {{"query": sql}})
    out.append([r.is_error, r.text[:200]])
print(json.dumps(out))
"""


def test_user_sql_memory_is_bounded(make_toolbox: MakeToolbox, tmp_path: Path) -> None:
    """In its own process, as the CLI runs it: the heap cap is per process and can
    only be lowered, so it must never be set in the test (or tray) process."""
    import subprocess
    import sys

    from tallyport.reader import __name__ as reader_name
    from tests.mcp import conftest

    box, path, _ = make_toolbox({"ai.allow_sql": True})
    script = tmp_path / "heap.py"
    script.write_text(
        HEAP_SCRIPT.format(
            data=data.__name__,
            tools=tools.__name__,
            reader=reader_name,
            conftest=conftest.__name__,
        ),
        encoding="utf-8",
    )
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root / "src"), str(root)])}
    queries = [
        "SELECT zeroblob(5e8) AS a, zeroblob(5e8) AS b",
        "SELECT length(printf('%.*c', 600000000, 'x'))",
        "SELECT 1",
    ]
    proc = subprocess.run(
        [sys.executable, str(script), str(path), *queries],
        capture_output=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")[-2000:]
    results_ = json.loads(proc.stdout)
    for is_error, text in results_[:2]:
        assert is_error and "too much memory" in text
    assert results_[2][0] is False  # still fine after
    wide = "SELECT " + ", ".join(f"{i} AS c{i}" for i in range(150))
    res = box.call_tool("sql", {"query": wide})
    assert res.is_error and "columns" in res.text
    long_cells = text_of(box, "sql", {"query": "SELECT printf('%.*c', 5000, 'y') AS s"})
    assert len(long_cells) < 1000
    dupes = text_of(box, "sql", {"query": "SELECT 1, 1, 'a' AS x"})
    assert "1\t1\ta" in dupes


def test_heap_cap_is_off_unless_enabled(make_toolbox: MakeToolbox, master_db: Path) -> None:
    box, _, _ = make_toolbox()
    text_of(box, "status")
    conn = open_encrypted(master_db, fixture_db.FIXTURE_KEY, read_only=True)
    try:
        assert data._heap_cap_enabled is False
        assert conn.execute("PRAGMA hard_heap_limit").fetchone()[0] == 0
    finally:
        conn.close()


def test_user_sql_stops_at_the_character_budget(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox({"ai.allow_sql": True})
    with data.session(box.opener) as s:
        sql = (
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 500)"
            " SELECT printf('%.*c', 400, 'q') AS a, i FROM n"
        )
        names, rows, more = s.reader.user_query(sql, offset=0, limit=500, timeout_s=2)
    assert names == ["a", "i"] and more
    assert len(rows) <= data.USER_SQL_RESULT_CHARS // 400 + 1


def test_ai_access_off_hides_tools_and_resources(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox({"ai.enabled": False})
    assert box.tool_definitions() == [] and box.resource_list() == []
    assert "turned off" in box.read_resource(box.catalog_uri)[1]


def test_hidden_groups_ignore_case(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox({"ai.hidden_groups": ["FAMILY"]})
    assert "Household" not in text_of(box, "accounts")


def test_oversized_cursor_offset(make_toolbox: MakeToolbox) -> None:
    box, _, _ = make_toolbox()
    key = results.filter_key({})
    res = box.call_tool("transactions", {"cursor": f"{'9' * 20}~{key}"})
    assert res.is_error and "different query" in res.text
