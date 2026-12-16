# SPDX-License-Identifier: Apache-2.0
"""Forward-only migrations (rule 9). CONTRACT: the coordinator owns every migration.

Each migration module defines VERSION, DESCRIPTION, statements() and SCHEMA (or
CATALOG for later plain-SQL migrations). `apply_pending` runs each pending
migration in its own transaction, together with its catalog rows and its
schema_version row. Lane A's Migrator wraps it with the automatic backup.

Two processes may open an old database at once (the tray and the logon worker):
each migration re-reads the schema version after BEGIN IMMEDIATE, under the write
lock, and skips itself if the other process has already applied it (review R5).
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from types import ModuleType
from typing import Any

from tallyport.storage.migrations import (
    m0001_initial,
    m0002_catalog_sign_examples,
    m0003_live_transactions_index,
)
from tallyport.storage.migrations.schema_dsl import CatalogEntry

MIGRATIONS: tuple[ModuleType, ...] = (
    m0001_initial,
    m0002_catalog_sign_examples,
    m0003_live_transactions_index,
)
LATEST = MIGRATIONS[-1].VERSION


def catalog_of(module: ModuleType) -> list[CatalogEntry]:
    if hasattr(module, "SCHEMA"):
        entries: list[CatalogEntry] = module.SCHEMA.catalog()
        return entries
    return list(getattr(module, "CATALOG", []))


def current_version(conn: Any) -> int:
    has = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'"
    ).fetchone()
    if not has:
        return 0
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    return int(row[0] or 0)


def apply_pending(conn: Any, app_version: str) -> list[int]:
    """Apply every pending migration; each commits or rolls back as a whole."""
    current = current_version(conn)
    if current > LATEST:
        raise RuntimeError(f"database schema {current} is newer than this app ({LATEST})")
    applied: list[int] = []
    for m in MIGRATIONS:
        if current >= m.VERSION:
            continue
        conn.execute("BEGIN IMMEDIATE")
        try:
            current = current_version(conn)  # under the write lock: the truth
            if current >= m.VERSION:  # another process applied it meanwhile
                conn.execute("ROLLBACK")
                continue
            for stmt in m.statements():
                conn.execute(stmt)
            conn.executemany(
                "INSERT OR REPLACE INTO catalog (object, column_name, kind, data_type, description,"
                " unit, sign_convention, example, known_values, owner, since_version, deprecated)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                [
                    (
                        e.object,
                        e.column_name,
                        e.kind,
                        e.data_type,
                        e.description,
                        e.unit,
                        e.sign_convention,
                        e.example,
                        e.known_values,
                        e.owner,
                        m.VERSION,
                    )
                    for e in catalog_of(m)
                ],
            )
            conn.execute(
                "INSERT INTO schema_version (version, description, applied_at, app_version)"
                " VALUES (?,?,?,?)",
                (
                    m.VERSION,
                    m.DESCRIPTION,
                    dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
                    app_version,
                ),
            )
            conn.execute("COMMIT")
        except sqlite3.Error, Exception:
            conn.execute("ROLLBACK")
            raise
        applied.append(m.VERSION)
        current = m.VERSION
    return applied
