# SPDX-License-Identifier: Apache-2.0
"""Data access for the MCP server: one read-only session per request (plan: AI access,
Self-healing and Safety).

- The database is opened per request through `tallyport.reader` (read-only file,
  `query_only`, views only), so a sync never blocks the server for long and a
  restarted or rotated database is picked up on the next call.
- Hidden account groups are filtered here, inside the server: every `v_*` view is
  shadowed by a TEMP view of the same name that leaves out the hidden groups' rows,
  and while groups are hidden, SQL may not name `main.` objects directly or count a
  table's rows, so no tool and no SQL can reach around the filter. A view this code
  doesn't know how to filter shows no rows at all while a group is hidden (fail
  closed). TEMP views live only in this connection's temp schema: the database
  file stays read-only and unchanged.
- Where the AI writes the SQL (the `sql` tool), each shadow view also hides its
  filter behind a `LIMIT -1` barrier, so no user expression ever runs on a hidden
  row (an expression that fails on hidden rows would be an oracle). The fixed tools
  bind every value and evaluate no expression of the AI's, so their shadow views
  have no barrier and SQLite can use the indexes. User SQL refuses to run in such a session.
- Opening problems become `NeedsAttention` with a plain message the AI can relay.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Final

from tallyport.branding import Identity, identity
from tallyport.config.settings_store import DbSettingsStore
from tallyport.contracts.platform import SecretUnavailable
from tallyport.reader import NotAllowed, QueryTimeout, ReaderError, SqlReader
from tallyport.storage import migrations
from tallyport.storage.cipher import DatabaseBusy, WrongKeyError
from tallyport.storage.db import Conn
from tallyport.storage.keys import KeyInvalid, KeyMissing, KeyRotationInProgress

log = logging.getLogger(__name__)

QUERY_TIMEOUT_S: Final = 2.0
STALE_AFTER: Final = dt.timedelta(hours=24)

# sqlite3 authorizer codes (identical in SQLCipher).
_DENY: Final = 1
_READ: Final = 20

# Views without an account_group column, and how their rows map to accounts.
_STATUS_VIEW: Final = "v_status"

_SCHEMA_NAMES: Final = frozenset({"main", "temp", "temporary"})

# User SQL: at most this many columns, each cut to this many characters inside SQLite
# (so a huge value such as zeroblob(5e8) is never built), and SQLite's heap is capped.
USER_SQL_MAX_COLUMNS: Final = 100
USER_SQL_CELL_CHARS: Final = 500
USER_SQL_RESULT_CHARS: Final = 8000
HEAP_LIMIT_BYTES: Final = 256 * 1024 * 1024
# Off unless a dedicated MCP process turns it on (cli `mcp` and `mcp-http`): the cap is
# process-wide, so it must never be set in the tray or the worker.
_heap_cap_enabled = False

ReaderOpener = Callable[[], SqlReader]


class NeedsAttention(Exception):
    """The data can't be read right now. The message is plain, safe to show, and says
    what to do."""


@dataclass(frozen=True)
class AiSettings:
    enabled: bool
    hidden_groups: tuple[str, ...]
    allow_sql: bool


def read_ai_settings(conn: Conn) -> AiSettings:
    store = DbSettingsStore(conn)
    hidden = tuple(sorted({str(g) for g in store.get("ai.hidden_groups")}))
    return AiSettings(
        enabled=bool(store.get("ai.enabled")),
        hidden_groups=hidden,
        allow_sql=bool(store.get("ai.allow_sql")),
    )


def _quote(text: str) -> str:
    return "'" + text.replace("\x00", "").replace("'", "''") + "'"


def shadow_filter(view: str, columns: Sequence[str], hidden: Sequence[str]) -> str:
    """The WHERE clause that keeps a view's rows outside the hidden groups."""
    groups = ",".join(_quote(g) for g in hidden)
    visible_keys = (
        "(SELECT k.account_key FROM main.account_keys k"  # noqa: S608 (fixed columns; values are bound)
        f" WHERE k.account_group IS NULL OR k.account_group COLLATE NOCASE NOT IN ({groups}))"
    )
    if "account_group" in columns:
        return f"account_group IS NULL OR account_group COLLATE NOCASE NOT IN ({groups})"
    if "account_key" in columns:
        return f"account_key IS NULL OR account_key IN {visible_keys}"
    if view == _STATUS_VIEW and "connection_id" in columns:
        # A bank row stays when the connection has a visible account, or no account.
        return (
            "scope = 'overall'"  # noqa: S608 (fixed columns; values are bound)
            " OR connection_id IN (SELECT a.item_id FROM main.accounts a"
            f" WHERE a.account_key IN {visible_keys})"
            " OR connection_id NOT IN (SELECT a.item_id FROM main.accounts a)"
        )
    return "0"


def identifiers(sql: str) -> set[str]:
    """Every name the SQL could use as an identifier, lower-cased (ASCII): bare words
    and "double", [bracket] and `backtick` quoted names. String literals and comments
    are skipped. Over-inclusive on purpose: a keyword is a name here too."""
    names: set[str] = set()
    i, n = 0, len(sql)
    closers = {'"': '"', "`": "`", "[": "]"}
    while i < n:
        c = sql[i]
        if c == "-" and sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
        elif c == "/" and sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c == "'":
            i += 1
            while i < n:
                if sql[i] == "'":
                    if sql.startswith("''", i):
                        i += 2
                        continue
                    break
                i += 1
            i += 1
        elif c in closers:
            end = closers[c]
            i += 1
            buf = []
            while i < n:
                if sql[i] == end:
                    if end != "]" and sql.startswith(end * 2, i):
                        buf.append(end)
                        i += 2
                        continue
                    break
                buf.append(sql[i])
                i += 1
            i += 1
            names.add("".join(buf).lower())
        elif c.isalpha() or c == "_" or ord(c) > 127:
            j = i
            while j < n and (sql[j].isalnum() or sql[j] in "_$" or ord(sql[j]) > 127):
                j += 1
            names.add(sql[i:j].lower())
            i = j
        else:
            i += 1
    return names


class GuardedReader(SqlReader):
    """The reader's views-only authorizer, plus the hidden-group rules."""

    def __init__(
        self, conn: Conn, hidden_groups: Sequence[str] = (), *, barrier: bool = True
    ) -> None:
        super().__init__(conn, views_only=True)
        self.hidden_groups = tuple(hidden_groups)
        self._shadowed = False
        self.barrier = barrier
        if self.hidden_groups:
            self._shadow_views()

    def _shadow_views(self) -> None:
        views = self.views()
        stmts = []
        for v in views:
            cur = self.conn.execute(f'SELECT * FROM main."{v}" LIMIT 0')  # noqa: S608
            cols = [d[0] for d in cur.description or ()]
            cur.close()
            where = shadow_filter(v, cols, self.hidden_groups)
            if self.barrier:
                # LIMIT -1 is a barrier: SQLite never pushes an outer WHERE into a
                # subquery with a LIMIT, so a user's predicate only ever sees rows the
                # filter kept. Without it, a predicate that raises an error on hidden
                # rows is an oracle.
                body = f'SELECT * FROM (SELECT * FROM main."{v}" WHERE {where} LIMIT -1)'  # noqa: S608
            else:
                # Fixed tools only: the filter merges with their bound predicates.
                body = f'SELECT * FROM main."{v}" WHERE {where}'  # noqa: S608
            stmts.append(f'CREATE TEMP VIEW "{v}" AS {body}')
        # The file is opened mode=ro, so main can't change; query_only is lifted only
        # while the temp-schema views are made, then restored.
        self.conn.execute("PRAGMA temp_store = MEMORY")
        self.conn.execute("PRAGMA query_only = OFF")
        try:
            for s in stmts:
                self.conn.execute(s)
        finally:
            self.conn.execute("PRAGMA query_only = ON")
        self._shadowed = True

    def _authorize(
        self, action: int, arg1: str | None, arg2: str | None, db: str | None, source: str | None
    ) -> int:
        # Top-level reads must go through the shadowing TEMP views: naming main.v_x
        # (db 'main') or counting a table's rows (no column) would bypass them.
        if (
            self._shadowed
            and action == _READ
            and source is None
            and db != "temp"
            and (db == "main" or not arg2)
        ):
            return _DENY
        return super()._authorize(action, arg1, arg2, db, source)

    def user_query(
        self, sql: str, *, offset: int, limit: int, timeout_s: float
    ) -> tuple[list[str], list[list[Any]], bool]:
        """Run one user SELECT: (column names, rows, whether more rows follow)."""
        if self._shadowed and not self.barrier:
            # Fail closed: user SQL runs only in a session opened with the barrier.
            raise NotAllowed("user SQL needs a session with the hidden-group barrier")
        self.check_user_sql(sql)
        self._view_names()
        self.conn.set_authorizer(self._authorize)
        try:
            cur = self.conn.execute(f"SELECT * FROM (\n{sql}\n) LIMIT 0")  # noqa: S608
            names = [str(d[0]) for d in cur.description or ()]
            cur.close()
        except Exception as ex:
            text = str(ex)
            if "not authorized" in text or "prohibited" in text:
                raise NotAllowed("only reading views is allowed") from None
            raise ReaderError(f"query failed: {text[:200]}") from None
        finally:
            self.conn.set_authorizer(None)
        if len(names) > USER_SQL_MAX_COLUMNS:
            raise ReaderError(f"query failed: more than {USER_SQL_MAX_COLUMNS} columns")
        cols = ", ".join(f"c{i}" for i in range(len(names)))
        cells = ", ".join(f"substr(c{i}, 1, {USER_SQL_CELL_CHARS})" for i in range(len(names)))
        wrapped = f"WITH u({cols}) AS (\n{sql}\n) SELECT {cells} FROM u LIMIT ? OFFSET ?"  # noqa: S608
        return names, *self._fetch_bounded(wrapped, [limit + 1, offset], limit, timeout_s)

    def _fetch_bounded(
        self, sql: str, params: list[Any], limit: int, timeout_s: float
    ) -> tuple[list[list[Any]], bool]:
        """Rows one at a time, under the authorizer and the time limit, until `limit`
        rows or USER_SQL_RESULT_CHARS of cell text (more could never be shown)."""
        deadline = time.monotonic() + timeout_s
        timed_out = False

        def progress() -> int:
            nonlocal timed_out
            if time.monotonic() > deadline:
                timed_out = True
                return 1
            return 0

        rows: list[list[Any]] = []
        size = 0
        more = False
        self.conn.set_authorizer(self._authorize)
        self.conn.set_progress_handler(progress, 1000)
        try:
            cur = self.conn.execute(sql, params)
            while True:
                row = cur.fetchone()
                if row is None:
                    break
                if len(rows) >= limit or size > USER_SQL_RESULT_CHARS:
                    more = True
                    break
                rows.append(list(row))
                size += sum(len(str(v)) for v in row if v is not None)
            cur.close()
        except Exception as ex:
            if timed_out:
                raise QueryTimeout(f"the query took longer than {timeout_s:g} s") from None
            text = str(ex)
            if "not authorized" in text or "prohibited" in text:
                raise NotAllowed("only reading views is allowed") from None
            raise ReaderError(f"query failed: {text[:200]}") from None
        finally:
            self.conn.set_progress_handler(None, 0)
            self.conn.set_authorizer(None)
        return rows, more

    def check_user_sql(self, sql: str) -> None:
        """Refuse SQL that names anything but views and its own CTEs.

        SQLite's authorizer reports the innermost view *or CTE* as the source of a
        read, so `WITH x AS (SELECT * FROM accounts) ...` looks like a view reading
        its own tables. Naming a base table, a schema (main, temp) or an internal
        object is refused here, before the SQL runs."""
        tables = {
            str(r[0]).lower()
            for r in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'index', 'trigger')"
            )
        }
        for name in identifiers(sql):
            if name in tables or name in _SCHEMA_NAMES or name.startswith(("sqlite_", "pragma_")):
                raise NotAllowed("only reading views is allowed")


def _parse_utc(text: Any) -> dt.datetime | None:
    if not text:
        return None
    try:
        value = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=dt.UTC)


@dataclass
class Session:
    """One request's view of the data."""

    reader: GuardedReader
    settings: AiSettings
    data_as_of: dt.datetime | None

    def query(
        self,
        sql: str,
        params: Sequence[Any] | Mapping[str, Any] = (),
        *,
        max_rows: int | None = None,
        timeout_s: float | None = None,
    ) -> list[dict[str, Any]]:
        limit = QUERY_TIMEOUT_S if timeout_s is None else timeout_s
        return list(self.reader.query(sql, params, timeout_s=limit, max_rows=max_rows))


def _needs_app(ident: Identity) -> NeedsAttention:
    return NeedsAttention(
        f"{ident.display_name} needs attention: open the app. "
        "The data or its key can't be read until then."
    )


def busy_message(ident: Identity) -> str:
    return (
        f"{ident.display_name} is updating the data right now. Try again in a minute; "
        "if this keeps happening, open the app."
    )


def open_base(opener: ReaderOpener, ident: Identity) -> SqlReader:
    try:
        return opener()
    except KeyRotationInProgress, DatabaseBusy:
        raise NeedsAttention(busy_message(ident)) from None
    except (
        KeyMissing,
        KeyInvalid,
        SecretUnavailable,
        WrongKeyError,
        FileNotFoundError,
    ) as ex:
        log.warning("MCP could not open the data: %s", type(ex).__name__)
        raise _needs_app(ident) from None
    except Exception as ex:
        text = str(ex).lower()
        if "locked" in text or "busy" in text:
            raise NeedsAttention(busy_message(ident)) from None
        log.warning("MCP could not open the data: %s", type(ex).__name__)
        raise _needs_app(ident) from None


def enable_heap_cap() -> None:
    """Cap SQLite's heap for the rest of this process, from the next session on. Call
    only at the start of a process that does nothing but serve MCP (the CLI's `mcp`
    and `mcp-http`): hard_heap_limit is per process, so in the tray it would make the
    app's own database work fail under a heavy AI query."""
    global _heap_cap_enabled
    _heap_cap_enabled = True


def heap_cap_enabled() -> bool:
    return _heap_cap_enabled


def limit_heap(conn: Conn) -> None:
    """Cap SQLite's heap. hard_heap_limit is per process (and per SQLite library:
    SQLCipher's copy, not the standard sqlite3 module); it is only ever lowered."""
    current = int(conn.execute("PRAGMA hard_heap_limit").fetchone()[0])
    if current == 0 or current > HEAP_LIMIT_BYTES:
        conn.execute(f"PRAGMA hard_heap_limit = {HEAP_LIMIT_BYTES}")


@contextmanager
def session(
    opener: ReaderOpener, *, ident: Identity | None = None, barrier: bool = True
) -> Iterator[Session]:
    """Open the data read-only for one request; always closes it. `barrier=False` is
    only for the fixed tools, which bind every value (see the module docstring)."""
    ident = ident or identity()
    base = open_base(opener, ident)
    try:
        try:
            if _heap_cap_enabled:
                limit_heap(base.conn)
            version = migrations.current_version(base.conn)
            settings = read_ai_settings(base.conn)
        except Exception as ex:
            text = str(ex).lower()
            if "locked" in text or "busy" in text:
                raise NeedsAttention(busy_message(ident)) from None
            log.warning("MCP could not read the schema or settings: %s", type(ex).__name__)
            raise _needs_app(ident) from None
        if version > migrations.LATEST:
            raise NeedsAttention(
                f"The data was written by a newer version of {ident.display_name}: "
                "update this app (or ask the user to)."
            )
        if version < migrations.LATEST:
            raise _needs_app(ident)
        reader = GuardedReader(
            base.conn, settings.hidden_groups if settings.enabled else (), barrier=barrier
        )
        try:
            as_of = _parse_utc(
                next(
                    iter(reader.query("SELECT data_as_of FROM v_status WHERE scope = 'overall'"))
                ).get("data_as_of")
            )
        except StopIteration:
            as_of = None
        yield Session(reader, settings, as_of)
    finally:
        base.close()
