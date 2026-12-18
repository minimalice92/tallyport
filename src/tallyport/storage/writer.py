# SPDX-License-Identifier: Apache-2.0
"""The single database writer (rule 21; contracts.storage.SyncWriter).

`commit_item` applies one bank's ItemUpdate in ONE transaction: the Item's fields,
every normalized row with its raw `plaid_json`, tombstones, re-fetched windows, the
transactions cursor, product states, closed accounts, drift paths, `plaid_calls`
and resync markers, and the run's counts. Any error rolls the whole update back,
cursor included, so the next run resumes from the last good cursor (N5).

Rules the writer enforces whatever the product module sends:
- only Plaid tables (PLAID_TABLES), only rows of this Item, never REAL or float;
- change tracking (F21): a new row gets added_run_id = changed_run_id = run; a
  row whose stored values differ gets changed_run_id = run; an unchanged row is
  left alone; a removed row keeps a tombstone (removed_at, removed_run_id);
- accounts: a new account gets a stable account_key and an account_keys row; an
  existing account keeps its key; an account Plaid returns again loses closed_at;
  Plaid stopping returning one sets closed_at, it is never deleted (rule 13);
- excluded accounts (F12): their rows in every other table are dropped;
- recurring streams: first_seen_at and last_changed_at are kept here, each change
  is appended to recurring_stream_history (rule 13), and Activity notices flag
  new and changed streams (F6);
- Replace a connection (F38): when a replaced account's cutover date moves, a
  resync marker is written and overrides the cutover now hides are carried over.

`ThreadedSyncWriter` runs a writer on one dedicated thread, so network threads
hand over finished updates and never share the connection.
"""

from __future__ import annotations

import json
import queue
import secrets
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

from tallyport.contracts.products import ErrorAction, NormalizedBatch, ProductState, classify
from tallyport.contracts.provider import PLAID_API_VERSION, RawResponse
from tallyport.contracts.storage import PLAID_TABLES, ItemUpdate
from tallyport.contracts.worker import AccountMatch, RunResult
from tallyport.storage import replace
from tallyport.storage.db import Conn, transaction, utc_now
from tallyport.storage.fieldmaps import shape

TRACKING: Final = frozenset({"added_run_id", "changed_run_id"})
# Columns the writer keeps itself; a change to them alone is not a change of the row.
BOOKKEEPING: Final = frozenset({"last_synced_at"})
# The product whose batch makes a commit a sync of data (stamps items.last_synced_at).
SYNCED_PRODUCT: Final = "transactions"
# error_summary of a run cut off by a killed worker (close_interrupted_runs).
INTERRUPTED: Final = "interrupted"
# Placeholders for the NOT NULL columns of a minimal items row (written right after a
# token exchange, rule 17); the details commit that follows fills them in.
ITEM_PLACEHOLDERS: Final = {"institution_name": "", "status": "active", "plaid_json": "{}"}
# Parents first, so foreign keys hold inside one update.
TABLE_ORDER: Final = (
    "items",
    "item_products",
    "accounts",
    "securities",
    "balances",
    "transactions",
    "liabilities_credit",
    "liabilities_loans",
    "investment_holdings",
    "investment_transactions",
    "recurring_streams",
    "recurring_stream_history",
)
RESYNC_REASONS: Final = frozenset(
    {"replace", "exclude", "include", "category_override", "nickname", "group", "rebuild"}
)
# Error actions that need the user: the bank's status changes so the tray says so.
_USER_STATUS: Final = {
    ErrorAction.RELOGIN: "login_required",
    ErrorAction.FIX_AT_BANK: "needs_action",
    ErrorAction.ASK_ORIGINAL_USERNAME: "needs_action",
    ErrorAction.NO_ACCOUNTS: "needs_action",
    ErrorAction.DISCONNECTED: "disconnected",
}
# record_failure's code for a bank rolled back by Cancel sync: not an error.
CANCELLED_CODE: Final = "CANCELLED"


@dataclass(frozen=True)
class HistorySpec:
    """A table whose changes are kept as history rows (rule 13)."""

    table: str
    history_table: str
    key: str
    tracked: tuple[str, ...]  # a change to any of these appends a history row
    notify: tuple[str, ...]  # a change to any of these raises a "changed" notice
    snapshot: tuple[str, ...]  # columns copied into each history row


HISTORY: Final[Mapping[str, HistorySpec]] = {
    "recurring_streams": HistorySpec(
        "recurring_streams",
        "recurring_stream_history",
        "stream_id",
        tracked=(
            "average_amount_minor",
            "last_amount_minor",
            "currency",
            "currency_exponent",
            "frequency",
            "status",
            "is_active",
        ),
        notify=("average_amount_minor", "frequency"),
        snapshot=(
            "average_amount_minor",
            "last_amount_minor",
            "currency",
            "currency_exponent",
            "frequency",
            "status",
            "is_active",
            "predicted_next_date",
        ),
    )
}


@dataclass
class _Commit:
    """State of one commit_item call."""

    update: ItemUpdate
    now: str
    excluded: set[str]  # accounts the user excluded (F12)
    mine: set[str]  # this Item's account_ids, growing as accounts are written
    had_rows: dict[str, int]  # history tables: the Item's rows before this commit
    counts: dict[str, int]


class WriterError(ValueError):
    """An update breaks a writer rule; the whole update was rolled back."""


@dataclass(frozen=True)
class TableInfo:
    name: str
    columns: tuple[str, ...]
    key: tuple[str, ...]
    autoincrement: bool

    def has(self, column: str) -> bool:
        return column in self.columns


def new_account_key() -> str:
    """A stable local account ID: never derived from Plaid's IDs (F38)."""
    return "acct_" + secrets.token_hex(6)


class DbSyncWriter:
    """SyncWriter on one connection. Use it from one thread only (ThreadedSyncWriter)."""

    def __init__(
        self,
        conn: Conn,
        *,
        clock: Callable[[], str] = utc_now,
        key_factory: Callable[[], str] = new_account_key,
    ) -> None:
        self.conn = conn
        self.clock = clock
        self.key_factory = key_factory
        self._info: dict[str, TableInfo] = {}

    # --- runs ------------------------------------------------------------------------
    def begin_run(self, trigger: str, app_version: str, *, refresh: bool = False) -> int:
        with transaction(self.conn):
            cur = self.conn.execute(
                "INSERT INTO sync_runs (trigger, started_at, result, refresh, app_version)"
                " VALUES (?, ?, ?, ?, ?)",
                (trigger, self.clock(), RunResult.RUNNING.value, int(refresh), app_version),
            )
            return int(cur.lastrowid)

    def close_interrupted_runs(self) -> int:
        """Runs still marked running when a worker holds the sync locks were cut off
        (the worker was killed or the PC lost power): record them as failed so the
        tray stops showing "running since". Called only with the locks held."""
        with transaction(self.conn):
            cur = self.conn.execute(
                "UPDATE sync_runs SET finished_at = ?, result = ?, error_summary = ?"
                " WHERE finished_at IS NULL AND result = ?",
                (self.clock(), RunResult.FAILED.value, INTERRUPTED, RunResult.RUNNING.value),
            )
            return int(cur.rowcount)

    def finish_run(self, run_id: int, result: str, error_summary: str | None) -> None:
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE sync_runs SET finished_at = ?, result = ?, error_summary = ?"
                " WHERE run_id = ?",
                (self.clock(), result, error_summary, run_id),
            )

    def close(self) -> None:
        self.conn.close()

    # --- failures ----------------------------------------------------------------------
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
        """The bank's update was rolled back. Record the outcome for the run and, for
        errors the user must act on (or bugs), on the Item; transient errors and
        Cancel leave the Item's health alone."""
        now = self.clock()
        if error_code == CANCELLED_CODE:
            result, action = RunResult.CANCELLED.value, None
        else:
            action = classify(error_code)
            result = (RunResult.NEEDS_USER if action in _USER_STATUS else RunResult.FAILED).value
        with transaction(self.conn):
            self._run_item(run_id, item_id, now, phase=None, result=result)
            self.conn.execute(
                "UPDATE sync_run_items SET error_code = ?, request_id = ?"
                " WHERE run_id = ? AND item_id = ?",
                (None if action is None else error_code, request_id, run_id, item_id),
            )
            if (
                action is not None
                and (request_id is not None or endpoint is not None)
                and not self._call_recorded(run_id, request_id)
            ):  # the bank's evidence (commit_item) may already hold the failing call (R5)
                self.conn.execute(
                    "INSERT INTO plaid_calls (run_id, item_id, endpoint, request_id, error_code,"
                    " http_status, duration_ms, called_at, plaid_api_version)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_id,
                        item_id,
                        endpoint or "unknown",
                        request_id,
                        error_code,
                        http_status,
                        duration_ms or 0,
                        now,
                        PLAID_API_VERSION,
                    ),
                )
            if action is None or action is ErrorAction.TRANSIENT:
                return
            fields: dict[str, Any] = {"error_code": error_code, "error_request_id": request_id}
            if action in _USER_STATUS:
                fields["status"] = _USER_STATUS[action]
            self._update_item(item_id, fields, run_id)

    # --- one bank's update ---------------------------------------------------------------
    def commit_item(self, update: ItemUpdate) -> None:
        with transaction(self.conn):
            self._apply(update)

    def _apply(self, u: ItemUpdate) -> None:
        now = self.clock()
        if u.item_fields:
            self._upsert_item(u.item_id, u.item_fields, u.run_id, now)
        elif not self._exists("items", ("item_id",), (u.item_id,)):
            raise WriterError("the first update of an Item must carry its item_fields")
        cutovers = {
            new: replace.cutover_date(self.conn, new)
            for _, new, _ in replace.successors(self.conn, u.item_id)
        }

        ctx = _Commit(
            u,
            now,
            self._excluded_accounts(u.item_id),
            self._item_accounts(u.item_id),
            {
                t: self.conn.execute(
                    f"SELECT COUNT(*) FROM {t} WHERE item_id = ?",  # noqa: S608
                    (u.item_id,),
                ).fetchone()[0]
                for t in HISTORY
            },
            {"added": 0, "modified": 0, "removed": 0},
        )
        counts = ctx.counts
        for table, rows, batch in self._ordered_rows(u.batches):
            for row in rows:
                self._write_row(table, dict(row), batch, ctx)
        for batch in u.batches:
            for table, keys in batch.tombstones.items():
                n = self._tombstone(table, keys, u, now)
                if table == "transactions":
                    counts["removed"] += n
            for w in batch.windows:
                n = self._window(batch, w.table, w.account_ids, w.start, w.end, ctx)
                if w.table == "transactions":
                    counts["removed"] += n
            if batch.cursor:
                self.conn.execute(
                    "UPDATE items SET cursor = ? WHERE item_id = ?", (batch.cursor, u.item_id)
                )
            self._drift(batch, u.run_id, now)

        for product, state in u.product_states.items():
            self._product_state(u.item_id, product, ProductState(state), now)
        self._close_accounts(u, now)
        self._calls(u, now)

        resync = list(dict.fromkeys(u.resync))
        for old, new, key in replace.successors(self.conn, u.item_id):
            before, after = cutovers.get(new), replace.cutover_date(self.conn, new)
            if before == after:
                continue
            if (key, "replace") not in resync:
                resync.append((key, "replace"))
            if after is not None and (before is None or after < before):
                replace.carry_overrides(self.conn, old, new, run_id=u.run_id, now=now, until=before)
        for key, reason in resync:
            if reason not in RESYNC_REASONS:
                raise WriterError(f"unknown resync reason: {reason}")
            self.conn.execute(
                "INSERT INTO resync_markers (created_at, reason, account_key, run_id)"
                " VALUES (?, ?, ?, ?)",
                (now, reason, key, u.run_id),
            )

        if any(b.product == SYNCED_PRODUCT for b in u.batches):
            # Only a sync of data moves data_as_of (v_status); recording a link, a
            # minimal row after the token exchange or item details alone does not.
            self.conn.execute(
                "UPDATE items SET last_synced_at = ? WHERE item_id = ?", (now, u.item_id)
            )
        self._run_item(u.run_id, u.item_id, now, phase=u.phase, result=RunResult.OK.value)
        self.conn.execute(
            "UPDATE sync_run_items SET added = added + ?, modified = modified + ?,"
            " removed = removed + ?, error_code = NULL, request_id = NULL"
            " WHERE run_id = ? AND item_id = ?",
            (counts["added"], counts["modified"], counts["removed"], u.run_id, u.item_id),
        )

    # --- Replace a connection ------------------------------------------------------------
    def apply_replace(
        self, run_id: int, old_item_id: str, new_item_id: str, matches: Sequence[AccountMatch]
    ) -> replace.ReplaceResult:
        """replace-apply (F38): one transaction, see storage.replace.apply_replace."""
        with transaction(self.conn):
            return replace.apply_replace(
                self.conn, old_item_id, new_item_id, matches, run_id=run_id, now=self.clock()
            )

    # --- purge an excluded account (worker command purge-account, contract v5) -------
    def purge_account(self, account_key: str) -> dict[str, int]:
        """Permanently delete the stored Plaid rows of one EXCLUDED account, in one
        transaction, and return the rows deleted per table.

        Refuses (WriterError) unless account_keys.included = 0. The tables are found
        from the schema: every Plaid table with an account_id column (accounts itself
        excepted), and before them every Plaid table whose foreign key points at one
        of those (recurring_stream_history). The account_keys and accounts rows stay,
        so re-including the account later starts clean. Writes an `exclude` resync
        marker in the same commit."""
        with transaction(self.conn):
            found = self.conn.execute(
                "SELECT included FROM account_keys WHERE account_key = ?", (account_key,)
            ).fetchone()
            if found is None:
                raise WriterError("no such account")
            if found[0] != 0:
                raise WriterError("only an excluded account can be purged")
            ids = [
                r[0]
                for r in self.conn.execute(
                    "SELECT account_id FROM accounts WHERE account_key = ?", (account_key,)
                )
            ]
            marks = ", ".join("?" * len(ids))
            counts: dict[str, int] = {}
            scoped, dependents = self._account_scoped_tables()
            for table, col, parent, parent_col in dependents:
                n = self.conn.execute(
                    f"DELETE FROM {table} WHERE {col} IN (SELECT {parent_col}"  # noqa: S608
                    f" FROM {parent} WHERE account_id IN ({marks}))",
                    ids,
                ).rowcount
                counts[table] = counts.get(table, 0) + n
            for table in scoped:
                n = self.conn.execute(
                    f"DELETE FROM {table} WHERE account_id IN ({marks})",  # noqa: S608
                    ids,
                ).rowcount
                counts[table] = counts.get(table, 0) + n
            self.conn.execute(
                "INSERT INTO resync_markers (created_at, reason, account_key, run_id)"
                " VALUES (?, 'exclude', ?, NULL)",
                (self.clock(), account_key),
            )
        return counts

    def _account_scoped_tables(
        self,
    ) -> tuple[list[str], list[tuple[str, str, str, str]]]:
        """(Plaid tables with an account_id column, other than accounts) and the
        (table, column, parent, parent column) foreign keys of Plaid tables that
        point at one of them."""
        scoped = sorted(
            t for t in PLAID_TABLES if t != "accounts" and self.info(t).has("account_id")
        )
        dependents = []
        for t in sorted(PLAID_TABLES - set(scoped)):
            for fk in self.conn.execute(f"PRAGMA foreign_key_list({t})"):
                parent, col, parent_col = fk[2], fk[3], fk[4]
                if parent in scoped:
                    dependents.append((t, col, parent, parent_col))
        return scoped, dependents

    # --- helpers ---------------------------------------------------------------------------
    def info(self, table: str) -> TableInfo:
        if table not in self._info:
            cols = self.conn.execute(f"PRAGMA table_info({table})").fetchall()
            if not cols:
                raise WriterError(f"no such table: {table}")
            key = tuple(c[1] for c in sorted((c for c in cols if c[5]), key=lambda c: c[5]))
            sql = self.conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
            ).fetchone()[0]
            self._info[table] = TableInfo(
                table, tuple(c[1] for c in cols), key, "AUTOINCREMENT" in sql.upper()
            )
        return self._info[table]

    def _exists(self, table: str, cols: Sequence[str], values: Sequence[Any]) -> bool:
        where = " AND ".join(f"{c} = ?" for c in cols)
        return (
            self.conn.execute(f"SELECT 1 FROM {table} WHERE {where}", list(values)).fetchone()  # noqa: S608
            is not None
        )

    def _ordered_rows(
        self, batches: Sequence[NormalizedBatch]
    ) -> list[tuple[str, Sequence[Mapping[str, Any]], NormalizedBatch]]:
        out: list[tuple[str, Sequence[Mapping[str, Any]], NormalizedBatch]] = []
        for batch in batches:
            for table, rows in batch.rows.items():
                if table not in PLAID_TABLES:
                    raise WriterError(f"the sync writer writes Plaid tables only, not {table}")
                out.append((table, rows, batch))
        out.sort(key=lambda t: TABLE_ORDER.index(t[0]) if t[0] in TABLE_ORDER else 99)
        return out

    def _excluded_accounts(self, item_id: str) -> set[str]:
        return {
            r[0]
            for r in self.conn.execute(
                "SELECT a.account_id FROM accounts a JOIN account_keys k"
                " ON k.account_key = a.account_key WHERE a.item_id = ? AND k.included = 0",
                (item_id,),
            )
        }

    def _item_accounts(self, item_id: str) -> set[str]:
        return {
            r[0]
            for r in self.conn.execute(
                "SELECT account_id FROM accounts WHERE item_id = ?", (item_id,)
            )
        }

    @staticmethod
    def _check_values(table: str, row: Mapping[str, Any]) -> None:
        for col, v in row.items():
            if isinstance(v, float | Decimal):
                raise WriterError(f"{table}.{col}: {type(v).__name__} values are never stored")

    def _version(self, batch: NormalizedBatch) -> str:
        return batch.raw[0].plaid_api_version if batch.raw else PLAID_API_VERSION

    def _write_row(
        self,
        table: str,
        row: dict[str, Any],
        batch: NormalizedBatch,
        ctx: _Commit,
    ) -> None:
        u, now, counts = ctx.update, ctx.now, ctx.counts
        info = self.info(table)
        unknown = [c for c in row if not info.has(c)]
        if unknown:
            raise WriterError(f"{table}: unknown column(s) {', '.join(sorted(unknown))}")
        for c in TRACKING:
            row.pop(c, None)
        if info.has("item_id"):
            row.setdefault("item_id", u.item_id)
            if row["item_id"] != u.item_id:
                raise WriterError(f"{table}: row belongs to another Item")
        if info.has("plaid_api_version"):
            row.setdefault("plaid_api_version", self._version(batch))
        if info.has("plaid_json") and "plaid_json" not in row:
            raise WriterError(f"{table}: every Plaid row keeps its plaid_json (N9)")
        self._check_values(table, row)
        if table == "accounts":
            self._prepare_account(row, now)
            ctx.mine.add(row["account_id"])
        elif info.has("account_id"):
            if row.get("account_id") in ctx.excluded:
                return
            if row.get("account_id") not in ctx.mine:
                raise WriterError(f"{table}: row for an account this Item doesn't have")
        history = HISTORY.get(table)
        key = info.key
        if info.autoincrement and not all(k in row for k in key):
            self._insert(table, row, u.run_id)
            return
        if not all(k in row for k in key):
            raise WriterError(f"{table}: row lacks its key {', '.join(key)}")
        cols = list(row)
        existing = self.conn.execute(
            f"SELECT {', '.join(cols)}"  # noqa: S608
            + (", removed_at" if info.has("removed_at") else "")
            + f" FROM {table} WHERE "
            + " AND ".join(f"{k} = ?" for k in key),
            [row[k] for k in key],
        ).fetchone()
        if existing is None:
            if history:
                row.setdefault("first_seen_at", now)
                row.setdefault("last_changed_at", now)
            self._insert(table, row, u.run_id)
            if table == "transactions":
                counts["added"] += 1
            if history:
                self._history(history, row, ctx, new=True)
            return
        old = dict(zip(cols, existing, strict=False))
        changed = {
            c: row[c] for c in cols if c not in key and c not in BOOKKEEPING and old[c] != row[c]
        }
        revived = info.has("removed_at") and existing[-1] is not None
        if table == "accounts":
            changed.pop("account_key", None)  # an existing account keeps its key
        if history:
            for c in ("first_seen_at", "last_changed_at"):
                changed.pop(c, None)
            if any(c in changed for c in history.tracked):
                changed["last_changed_at"] = now
        if not changed and not revived:
            return
        sets = [f"{c} = ?" for c in changed] + ["changed_run_id = ?"]
        args = [*changed.values(), u.run_id]
        if revived:
            sets += ["removed_at = NULL", "removed_run_id = NULL"]
        self.conn.execute(
            f"UPDATE {table} SET {', '.join(sets)} WHERE "  # noqa: S608
            + " AND ".join(f"{k} = ?" for k in key),
            [*args, *(row[k] for k in key)],
        )
        if table == "transactions":
            counts["modified"] += 1
        if history and any(c in changed for c in history.tracked):
            self._history(history, {**old, **row}, ctx, new=False, changed=changed)

    def _insert(self, table: str, row: Mapping[str, Any], run_id: int) -> None:
        cols = [*row, "added_run_id", "changed_run_id"]
        self.conn.execute(
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",  # noqa: S608
            [*row.values(), run_id, run_id],
        )

    def _prepare_account(self, row: dict[str, Any], now: str) -> None:
        found = self.conn.execute(
            "SELECT account_key FROM accounts WHERE account_id = ?", (row["account_id"],)
        ).fetchone()
        if found is not None:
            row["account_key"] = found[0]
        else:
            key = row.get("account_key") or self.key_factory()
            row["account_key"] = key
            self.conn.execute(
                "INSERT OR IGNORE INTO account_keys (account_key, nickname, created_at)"
                " VALUES (?, ?, ?)",
                (key, row.get("name") or "", now),
            )
        row["closed_at"] = None  # Plaid returned it, so it is open

    def _history(
        self,
        spec: HistorySpec,
        row: Mapping[str, Any],
        ctx: _Commit,
        *,
        new: bool,
        changed: Mapping[str, Any] | None = None,
    ) -> None:
        u, now = ctx.update, ctx.now
        cols = [spec.key, "seen_run_id", "seen_at", *spec.snapshot]
        values = [row[spec.key], u.run_id, now, *(row.get(c) for c in spec.snapshot)]
        self.conn.execute(
            f"INSERT INTO {spec.history_table} ({', '.join(cols)})"  # noqa: S608
            f" VALUES ({', '.join('?' * len(cols))})",
            values,
        )
        if new:
            if not ctx.had_rows.get(spec.table):  # the Item's first streams are not news
                return
            kind = "recurring_new"
        elif changed and any(c in changed for c in spec.notify):
            kind = "recurring_changed"
        else:
            return
        name = row.get("merchant_name") or row.get("description") or ""
        key = self.conn.execute(
            "SELECT account_key FROM accounts WHERE account_id = ?", (row.get("account_id"),)
        ).fetchone()
        self.conn.execute(
            "INSERT INTO notices (created_at, run_id, kind, item_id, account_key, message_key,"
            " args_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                now,
                u.run_id,
                kind,
                u.item_id,
                None if key is None else key[0],
                f"notice.{kind}",
                json.dumps({"merchant": name}),
            ),
        )

    def _tombstone(self, table: str, keys: Sequence[str], u: ItemUpdate, now: str) -> int:
        info = self.info(table)
        if not info.has("removed_at") or len(info.key) != 1:
            raise WriterError(f"{table} has no tombstones")
        n = 0
        for k in keys:
            cur = self.conn.execute(
                f"UPDATE {table} SET removed_at = ?, removed_run_id = ?"  # noqa: S608
                f" WHERE {info.key[0]} = ? AND removed_at IS NULL"
                " AND account_id IN (SELECT account_id FROM accounts WHERE item_id = ?)",
                (now, u.run_id, k, u.item_id),
            )
            n += cur.rowcount
        return n

    def _window(
        self,
        batch: NormalizedBatch,
        table: str,
        account_ids: frozenset[str],
        start: Any,
        end: Any,
        ctx: _Commit,
    ) -> int:
        u, now = ctx.update, ctx.now
        info = self.info(table)
        if not info.has("removed_at") or not info.has("date") or len(info.key) != 1:
            raise WriterError(f"{table} can't take a re-fetched window")
        if not account_ids <= ctx.mine:
            raise WriterError(f"{table}: window covers an account this Item doesn't have")
        kept = [r[info.key[0]] for r in batch.rows.get(table, [])]
        cur = self.conn.execute(
            f"UPDATE {table} SET removed_at = ?, removed_run_id = ?"  # noqa: S608
            " WHERE removed_at IS NULL AND date BETWEEN ? AND ?"
            " AND account_id IN (SELECT value FROM json_each(?))"
            f" AND {info.key[0]} NOT IN (SELECT value FROM json_each(?))",
            (
                now,
                u.run_id,
                str(start),
                str(end),
                json.dumps(sorted(account_ids)),
                json.dumps(kept),
            ),
        )
        return int(cur.rowcount)

    def _drift(self, batch: NormalizedBatch, run_id: int, now: str) -> None:
        shapes: dict[int, dict[str, str]] = {}
        for endpoint, path in batch.unknown_fields:
            kind = "null"
            for i, raw in enumerate(batch.raw):
                if raw.endpoint == endpoint:
                    if i not in shapes:
                        shapes[i] = shape(raw.data)
                    kind = shapes[i].get(path, "null")
                    if kind != "null":
                        break
            self.conn.execute(
                "INSERT OR IGNORE INTO schema_drift (endpoint, field_path, example_type,"
                " first_seen_at, first_seen_run_id) VALUES (?, ?, ?, ?, ?)",
                (endpoint, path, kind, now, run_id),
            )

    def _product_state(self, item_id: str, product: str, state: ProductState, now: str) -> None:
        success = now if state is ProductState.ACTIVE else None
        self.conn.execute(
            "INSERT INTO item_products (item_id, product, status, last_success_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT (item_id, product) DO UPDATE SET"
            " status = excluded.status, updated_at = excluded.updated_at,"
            " last_success_at = COALESCE(excluded.last_success_at, last_success_at)",
            (item_id, product, state.value, success, now),
        )

    def _close_accounts(self, u: ItemUpdate, now: str) -> None:
        for account_id in u.closed_account_ids:
            cur = self.conn.execute(
                "UPDATE accounts SET closed_at = ?, changed_run_id = ?"
                " WHERE account_id = ? AND item_id = ? AND closed_at IS NULL",
                (now, u.run_id, account_id, u.item_id),
            )
            if cur.rowcount:
                key, nick = self.conn.execute(
                    "SELECT a.account_key, COALESCE(NULLIF(k.nickname, ''), a.name,"
                    " CASE WHEN a.mask IS NOT NULL THEN '...' || a.mask END, '')"
                    " FROM accounts a LEFT JOIN account_keys k"
                    " ON k.account_key = a.account_key WHERE a.account_id = ?",
                    (account_id,),
                ).fetchone()
                self.conn.execute(
                    "INSERT INTO notices (created_at, run_id, kind, item_id, account_key,"
                    " message_key, args_json) VALUES (?, ?, 'account_closed', ?, ?,"
                    " 'notice.account_closed', ?)",
                    (now, u.run_id, u.item_id, key, json.dumps({"account": nick})),
                )

    def _calls(self, u: ItemUpdate, now: str) -> None:
        self.conn.executemany(
            "INSERT INTO plaid_calls (run_id, item_id, endpoint, request_id, error_code,"
            " http_status, duration_ms, called_at, plaid_api_version)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [_call_row(u, c, now) for c in u.calls],
        )

    def _call_recorded(self, run_id: int, request_id: str | None) -> bool:
        if request_id is None:
            return False
        row = self.conn.execute(
            "SELECT 1 FROM plaid_calls WHERE run_id = ? AND request_id = ? LIMIT 1",
            (run_id, request_id),
        ).fetchone()
        return row is not None

    def _upsert_item(self, item_id: str, fields: Mapping[str, Any], run_id: int, now: str) -> None:
        info = self.info("items")
        unknown = [c for c in fields if not info.has(c) or c in TRACKING or c == "item_id"]
        if unknown:
            raise WriterError(f"items: can't set {', '.join(sorted(unknown))}")
        self._check_values("items", fields)
        if self._exists("items", ("item_id",), (item_id,)):
            self._update_item(item_id, fields, run_id)
            return
        row = {
            "item_id": item_id,
            **ITEM_PLACEHOLDERS,
            "linked_at": now,
            "plaid_api_version": PLAID_API_VERSION,
        }
        row.update(fields)
        self._insert("items", row, run_id)

    def _update_item(self, item_id: str, fields: Mapping[str, Any], run_id: int) -> None:
        cols = list(fields)
        old = self.conn.execute(
            f"SELECT {', '.join(cols)} FROM items WHERE item_id = ?",  # noqa: S608
            (item_id,),
        ).fetchone()
        if old is None:
            return
        changed = {c: fields[c] for c, o in zip(cols, old, strict=True) if o != fields[c]}
        if not changed:
            return
        sets = ", ".join(f"{c} = ?" for c in changed)
        self.conn.execute(
            f"UPDATE items SET {sets}, changed_run_id = ? WHERE item_id = ?",  # noqa: S608
            [*changed.values(), run_id, item_id],
        )

    def _run_item(
        self, run_id: int, item_id: str, now: str, *, phase: str | None, result: str
    ) -> None:
        self.conn.execute(
            "INSERT INTO sync_run_items (run_id, item_id, result, phase, started_at, finished_at)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (run_id, item_id) DO UPDATE SET"
            " result = excluded.result, phase = COALESCE(?, phase),"
            " finished_at = excluded.finished_at",
            (run_id, item_id, result, phase or "plan", now, now, phase),
        )


def _call_row(u: ItemUpdate, c: RawResponse, now: str) -> tuple[Any, ...]:
    # A failed call carries its error_code (sync.health.error_response); a success none.
    code = c.data.get("error_code") if isinstance(c.data, Mapping) else None
    return (
        u.run_id,
        u.item_id,
        c.endpoint,
        c.request_id,
        code if isinstance(code, str) and code else None,
        c.http_status,
        c.duration_ms,
        now,
        c.plaid_api_version,
    )


class ThreadedSyncWriter:
    """Runs a DbSyncWriter on one dedicated thread (rule 21). Every SyncWriter call is
    executed there in order; `submit_item` returns at once with a Future so network
    threads never wait on the database."""

    def __init__(self, factory: Callable[[], DbSyncWriter]) -> None:
        self._queue: queue.Queue[tuple[Callable[[DbSyncWriter], Any], Future[Any]] | None] = (
            queue.Queue()
        )
        ready: Future[DbSyncWriter] = Future()
        self._thread = threading.Thread(target=self._loop, args=(factory, ready), daemon=True)
        self._thread.start()
        ready.result()  # re-raises if the writer could not be created
        self._closed = False

    def _loop(self, factory: Callable[[], DbSyncWriter], ready: Future[DbSyncWriter]) -> None:
        try:
            writer = factory()
        except BaseException as ex:
            ready.set_exception(ex)
            return
        ready.set_result(writer)
        while True:
            job = self._queue.get()
            if job is None:
                writer.close()
                return
            fn, fut = job
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(writer))
            except BaseException as ex:
                fut.set_exception(ex)

    def _submit(self, fn: Callable[[DbSyncWriter], Any]) -> Future[Any]:
        if self._closed:
            raise RuntimeError("the writer is closed")
        fut: Future[Any] = Future()
        self._queue.put((fn, fut))
        return fut

    def submit_item(self, update: ItemUpdate) -> Future[None]:
        return self._submit(lambda w: w.commit_item(update))

    def begin_run(self, trigger: str, app_version: str, *, refresh: bool = False) -> int:
        return int(
            self._submit(lambda w: w.begin_run(trigger, app_version, refresh=refresh)).result()
        )

    def close_interrupted_runs(self) -> int:
        return int(self._submit(lambda w: w.close_interrupted_runs()).result())

    def commit_item(self, update: ItemUpdate) -> None:
        self.submit_item(update).result()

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
        self._submit(
            lambda w: w.record_failure(
                run_id,
                item_id,
                error_code,
                request_id,
                endpoint=endpoint,
                http_status=http_status,
                duration_ms=duration_ms,
            )
        ).result()

    def finish_run(self, run_id: int, result: str, error_summary: str | None) -> None:
        self._submit(lambda w: w.finish_run(run_id, result, error_summary)).result()

    def apply_replace(
        self, run_id: int, old_item_id: str, new_item_id: str, matches: Sequence[AccountMatch]
    ) -> replace.ReplaceResult:
        result: replace.ReplaceResult = self._submit(
            lambda w: w.apply_replace(run_id, old_item_id, new_item_id, matches)
        ).result()
        return result

    def purge_account(self, account_key: str) -> dict[str, int]:
        result: dict[str, int] = self._submit(lambda w: w.purge_account(account_key)).result()
        return result

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._queue.put(None)
            self._thread.join()
