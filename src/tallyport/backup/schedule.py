# SPDX-License-Identifier: Apache-2.0
"""When a scheduled backup is due (settings backup.schedule, backup.folder and
backup.keep; F11). The worker calls `run_if_due` after a sync; the tray's Back up
now calls the service directly."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Final

from tallyport.contracts.services import BackupInfo, BackupService

# A little slack, so a backup made at 06:01 yesterday doesn't wait for 06:01 today
# when the sync that triggers it runs at 06:00.
INTERVALS: Final = {
    "daily": dt.timedelta(hours=23),
    "weekly": dt.timedelta(days=7) - dt.timedelta(hours=1),
}
OFF: Final = "off"


def is_due(schedule: str, last: dt.datetime | None, now: dt.datetime) -> bool:
    """True if a backup should run now. Unknown schedules count as daily, so a
    damaged setting never silently stops backups."""
    if schedule == OFF:
        return False
    if last is None:
        return True
    if last > now:  # clock moved back: don't wait for it to catch up
        return True
    return now - last >= INTERVALS.get(schedule, INTERVALS["daily"])


def run_if_due(
    service: BackupService, folder: Path, schedule: str, keep: int, now: dt.datetime
) -> BackupInfo | None:
    """Back up and prune if due; None if not due or no folder is set yet."""
    if not str(folder) or str(folder) == "." or schedule == OFF:
        return None
    existing = service.list_backups(folder)
    last = existing[0].created_at if existing else None
    if not is_due(schedule, last, now):
        return None
    info = service.back_up(folder)
    service.prune(folder, keep)
    return info
