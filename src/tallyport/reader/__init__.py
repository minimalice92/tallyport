# SPDX-License-Identifier: Apache-2.0
"""Read-only access for consumers (F19): the CLI's query and describe, the MCP
server, CSV export and any script running as the same Windows user.

`open_reader` takes the database key from the secret store and opens the database
read-only (mode=ro plus PRAGMA query_only), so no consumer ever handles the key.
With `views_only` (the default), user SQL may read views (`v_*`) only: an
authorizer refuses base tables, pragmas, ATTACH and every write. One limit of
SQLite's authorizer: a bare `count(*)` of a table reports no column, so table
row counts stay visible; no table value is.

SQLite reports a read inside a view or a CTE with the innermost view or CTE name as
its source, and the views' own CTEs (e.g. `h` in v_status) hide the view's name. So a
read with a source passes only when the source is a view, or one of the views' own
CTE names (learnt once by preparing each view); user SQL may not use those names, and
a read under any other source (a CTE of the user's) must itself read a view.
"""

from __future__ import annotations

import datetime as dt
import re
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from tallyport.branding import Identity
from tallyport.contracts.platform import SecretStore
from tallyport.storage.db import Conn, open_database

# sqlite3 authorizer action codes and results (identical in SQLCipher).
_OK: Final = 0
_DENY: Final = 1
_READ: Final = 20
_SELECT: Final = 21
_FUNCTION: Final = 31
_RECURSIVE: Final = 33
_ALLOWED_ACTIONS: Final = frozenset({_READ, _SELECT, _FUNCTION, _RECURSIVE})
_PROGRESS_STEPS: Final = 1000
# Comments, string literals and identifiers (quoted or bare) of user SQL.
_SQL_TOKENS: Final = re.compile(
    r"--[^\n]*|/\*.*?(?:\*/|$)|'(?:[^']|'')*'"
    r'|"((?:[^"]|"")*)"|`((?:[^`]|``)*)`|\[([^\]]*)\]|([A-Za-z_][A-Za-z0-9_$]*)',
    re.DOTALL,
)
_REFUSED_FUNCTIONS: Final = frozenset(
    {"load_extension", "sqlcipher_export", "readfile", "writefile"}
)


class ReaderError(Exception):
    """A query was refused or failed; the message is safe to show (no data, no key)."""


class QueryTimeout(ReaderError):
    """The query ran past its time limit and was interrupted."""


class NotAllowed(ReaderError):
    """The SQL tried something a read-only views consumer may not do."""


class SqlReader:
    """Implements contracts.services.Reader on an open read-only connection."""

    def __init__(self, conn: Conn, *, views_only: bool = True) -> None:
        self.conn = conn
        self.views_only = views_only
        self._views: frozenset[str] | None = None
        self._lower_views: frozenset[str] = frozenset()
        self._inner: frozenset[str] | None = None

    # --- authorization --------------------------------------------------------------------
    def _view_names(self) -> frozenset[str]:
        if self._views is None:
            self._views = frozenset(self.views())
            self._lower_views = frozenset(v.lower() for v in self._views)
        return self._views

    def _inner_names(self) -> frozenset[str]:
        """The CTE names the views use internally (lower case), learnt by preparing
        each view under a recording authorizer."""
        if self._inner is None:
            views = {v.lower() for v in self._view_names()}
            seen: set[str] = set()

            def record(
                action: int, a1: str | None, a2: str | None, db: str | None, src: str | None
            ) -> int:
                if action == _READ and src is not None:
                    seen.add(src.lower())
                return _OK

            self.conn.set_authorizer(record)
            try:
                for v in self._view_names():
                    self.conn.execute(f'SELECT * FROM "{v}" LIMIT 0').fetchall()  # noqa: S608
            finally:
                self.conn.set_authorizer(None)
            self._inner = frozenset(seen - views)
        return self._inner

    def _check_names(self, sql: str) -> None:
        """Refuse user SQL that uses one of the views' internal CTE names."""
        inner = self._inner_names()
        for m in _SQL_TOKENS.finditer(sql):
            name = next((g for g in m.groups() if g is not None), None)
            if name is not None and name.lower() in inner:
                raise NotAllowed(f"the name {name} is reserved; choose another name")

    def _authorize(
        self, action: int, arg1: str | None, arg2: str | None, db: str | None, source: str | None
    ) -> int:
        if action not in _ALLOWED_ACTIONS:
            return _DENY
        if action == _FUNCTION:
            return _DENY if (arg2 or "").lower() in _REFUSED_FUNCTIONS else _OK
        if action != _READ or not self.views_only:
            return _OK
        if source is not None:
            src = source.lower()
            if src in self._lower_views or src in self._inner_names():
                return _OK  # inside a view (its own CTEs included)
            # else: inside a CTE of the user's, checked like a top-level read
        if arg1 in self._view_names():
            return _OK
        if arg2 == "" and not (arg1 or "").startswith("sqlite_"):
            return _OK  # count(*) shortcut: no column is read
        return _DENY

    # --- Reader ---------------------------------------------------------------------------
    def query(
        self,
        sql: str,
        params: Sequence[Any] | Mapping[str, Any] = (),
        *,
        timeout_s: float = 2.0,
        max_rows: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Rows as dicts. All rows (up to max_rows) are read before this returns, so
        the time limit and the authorizer cover the whole query."""
        self._view_names()
        if self.views_only:
            self._check_names(sql)
        deadline = time.monotonic() + timeout_s
        timed_out = False

        def progress() -> int:
            nonlocal timed_out
            if time.monotonic() > deadline:
                timed_out = True
                return 1
            return 0

        self.conn.set_authorizer(self._authorize)
        self.conn.set_progress_handler(progress, _PROGRESS_STEPS)
        try:
            cur = self.conn.execute(sql, params)
            names = [d[0] for d in cur.description or ()]
            raw = cur.fetchall() if max_rows is None else cur.fetchmany(max_rows)
        except Exception as ex:
            if timed_out:
                raise QueryTimeout(f"the query took longer than {timeout_s:g} s") from None
            text = str(ex)
            if "not authorized" in text or "prohibited" in text:
                raise NotAllowed("only reading views is allowed") from None
            raise ReaderError(f"query failed: {text}") from None
        finally:
            self.conn.set_progress_handler(None, 0)
            self.conn.set_authorizer(None)
        return iter([dict(zip(names, r, strict=True)) for r in raw])

    def views(self) -> list[str]:
        return [
            r[0]
            for r in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'view'"
                " AND name LIKE 'v\\_%' ESCAPE '\\' ORDER BY name"
            )
        ]

    def describe(self, name: str) -> list[dict[str, Any]]:
        cur = self.conn.execute(
            "SELECT object, column_name, kind, data_type, description, unit, sign_convention,"
            " example, known_values, since_version, deprecated FROM catalog WHERE object = ?"
            " ORDER BY column_name <> '', rowid",
            (name,),
        )
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]

    def data_as_of(self) -> dt.datetime | None:
        row = self.conn.execute(
            "SELECT data_as_of FROM v_status WHERE scope = 'overall'"
        ).fetchone()
        if row is None or not row[0]:
            return None
        return dt.datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))

    def close(self) -> None:
        self.conn.close()


def open_reader(
    store: SecretStore,
    *,
    path: Path | None = None,
    ident: Identity | None = None,
    views_only: bool = True,
) -> SqlReader:
    """Open the app's database read-only with the key from the secret store.

    Raises what storage.db.open_database raises (DatabaseKeyMissing, SecretUnavailable,
    WrongKeyError, FileNotFoundError); callers say "open the app" for all of them."""
    conn = open_database(store, path=path, ident=ident, read_only=True)
    conn.execute("PRAGMA query_only = ON")
    return SqlReader(conn, views_only=views_only)
