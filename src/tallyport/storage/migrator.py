# SPDX-License-Identifier: Apache-2.0
"""Migration runner (rule 9, N8): back up first, then apply each pending migration
in its own transaction through `migrations.apply_pending` (coordinator-owned).

The caller passes the backup step, so the worker can use a full backup (lane F)
and start-up can use `pre_migration_backup`, a local encrypted snapshot.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from pathlib import Path
from typing import Final

from tallyport.storage import migrations
from tallyport.storage.db import SNAPSHOT_SUFFIX, Conn, snapshot

PRE_MIGRATION_PREFIX: Final = "pre-migration-v"
KEEP_PRE_MIGRATION: Final = 3


class SchemaTooNew(RuntimeError):
    """The database comes from a newer app version (worker exit SCHEMA_TOO_NEW)."""


class BackupFailed(RuntimeError):
    """The backup step returned no usable file, so nothing was migrated."""


class SqlMigrator:
    """Implements contracts.storage.Migrator."""

    def __init__(self, conn: Conn, app_version: str) -> None:
        self.conn = conn
        self.app_version = app_version

    def current_version(self) -> int:
        return migrations.current_version(self.conn)

    def latest_version(self) -> int:
        return int(migrations.LATEST)

    def pending(self) -> bool:
        return self.current_version() < self.latest_version()

    def migrate(self, backup: Callable[[], Path]) -> list[int]:
        current = self.current_version()
        latest = self.latest_version()
        if current > latest:
            raise SchemaTooNew(f"database schema {current} is newer than this app ({latest})")
        if current == latest:
            return []
        if current > 0:  # a brand-new database holds nothing to back up
            path = backup()
            if not path.is_file() or path.stat().st_size == 0:
                raise BackupFailed("the pre-migration backup was not written")
        return migrations.apply_pending(self.conn, self.app_version)


def pre_migration_backup(
    conn: Conn, key: bytes | None, folder: Path, *, keep: int = KEEP_PRE_MIGRATION
) -> Callable[[], Path]:
    """A backup step for SqlMigrator.migrate: an encrypted snapshot (same key) in
    `folder`, named after the schema version it holds. Older pre-migration
    snapshots beyond `keep` are deleted, the new one never."""

    def run() -> Path:
        version = migrations.current_version(conn)
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")
        dest = folder / f"{PRE_MIGRATION_PREFIX}{version}-{stamp}{SNAPSHOT_SUFFIX}"
        snapshot(conn, dest, key)
        old = sorted(
            (p for p in folder.glob(f"{PRE_MIGRATION_PREFIX}*{SNAPSHOT_SUFFIX}") if p != dest),
            key=lambda p: (p.stat().st_mtime_ns, p.name),
        )
        for p in old[: max(0, len(old) - (keep - 1))]:
            p.unlink(missing_ok=True)
        return dest

    return run
