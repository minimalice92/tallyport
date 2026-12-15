# SPDX-License-Identifier: Apache-2.0
"""`rebuild`: re-derive normalized columns from each row's plaid_json, without
calling Plaid (N9; plan: Migrations, New fields from Plaid).

The product modules' TableMaps say how each column comes from a row's own Plaid
object. Rebuild re-applies them to every stored row, so a new field-map line (plus
its migration) fills the column for all history, and an extraction bug is fixed in
place. Columns no map covers (keys from the app, dates, run stamps, user data) are
left as they are and given to the converters as context, so `decimal_to_minor`
still finds the row's currency_exponent.

Everything happens in one transaction. Rebuild is not a sync run, so it stamps no
changed_run_id; when anything changed it writes one `rebuild` resync marker for
every account, so change-feed consumers re-read in full (F21).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from tallyport.contracts.products import FieldMap, TableMap
from tallyport.storage.db import Conn, transaction, utc_now
from tallyport.storage.fieldmaps import check_map, map_row, parse_exact

_FETCH = 1000


class RebuildError(ValueError):
    """A table can't be rebuilt; nothing was changed."""


class SqlRebuilder:
    """Implements contracts.storage.Rebuilder. `backup`, if given, runs first."""

    def __init__(
        self,
        conn: Conn,
        table_maps: Sequence[TableMap],
        *,
        backup: Callable[[], Path] | None = None,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.conn = conn
        self.backup = backup
        self.clock = clock
        self.maps: dict[str, tuple[FieldMap, ...]] = {}
        for t in table_maps:
            check_map(t)
            known = self.maps.setdefault(t.table, t.fields)
            if known != t.fields:
                raise RebuildError(f"{t.table}: two maps disagree about its columns")

    def tables(self) -> list[str]:
        return sorted(self.maps)

    def rebuild(self, tables: Sequence[str] | None = None) -> dict[str, int]:
        """Rows changed per table."""
        chosen = list(tables) if tables is not None else self.tables()
        unknown = [t for t in chosen if t not in self.maps]
        if unknown:
            raise RebuildError(f"no field map for: {', '.join(unknown)}")
        for t in chosen:
            cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({t})")}
            missing = [f.column for f in self.maps[t] if f.column not in cols]
            if "plaid_json" not in cols or missing:
                raise RebuildError(f"{t}: can't be rebuilt from plaid_json")
        if self.backup is not None:
            self.backup()
        counts: dict[str, int] = {}
        with transaction(self.conn):
            for t in chosen:
                counts[t] = self._table(t, self.maps[t])
            if any(counts.values()):
                self.conn.execute(
                    "INSERT INTO resync_markers (created_at, reason, account_key, run_id)"
                    " VALUES (?, 'rebuild', NULL, NULL)",
                    (self.clock(),),
                )
        return counts

    def _table(self, table: str, fields: tuple[FieldMap, ...]) -> int:
        cur = self.conn.execute(f"SELECT rowid, * FROM {table}")  # noqa: S608
        names = [d[0] for d in cur.description]
        rows = []
        while batch := cur.fetchmany(_FETCH):
            rows.extend(batch)
        mapped = [f.column for f in fields]
        changed = 0
        for raw in rows:
            current = dict(zip(names, raw, strict=True))
            rowid = current.pop("rowid")
            context = {k: v for k, v in current.items() if k not in mapped}
            new = map_row(fields, parse_exact(current["plaid_json"]), context)
            diff = {c: new[c] for c in mapped if new[c] != current[c]}
            if diff:
                sets = ", ".join(f"{c} = ?" for c in diff)
                self.conn.execute(
                    f"UPDATE {table} SET {sets} WHERE rowid = ?",  # noqa: S608
                    [*diff.values(), rowid],
                )
                changed += 1
        return changed
