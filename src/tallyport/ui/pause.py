# SPDX-License-Identifier: Apache-2.0
"""Pause syncing (tray menu): 1 hour, until tomorrow, or until resumed.

Stored in the `schedule.paused_until` setting: an ISO time, "forever", or "" when
not paused. The worker reads the same setting and logs "skipped: paused".
"""

from __future__ import annotations

import datetime as dt
from enum import StrEnum
from typing import Final

from tallyport.contracts.settings import SettingsStore

KEY: Final = "schedule.paused_until"
FOREVER: Final = "forever"


class PauseChoice(StrEnum):
    HOUR = "hour"
    TOMORROW = "tomorrow"
    FOREVER = "forever"


def until_value(choice: PauseChoice, now: dt.datetime) -> str:
    """The setting value for a choice. 'Until tomorrow' ends at 06:00 local time
    tomorrow, so the morning sync runs."""
    if choice is PauseChoice.FOREVER:
        return FOREVER
    local = now.astimezone()
    if choice is PauseChoice.HOUR:
        end = local + dt.timedelta(hours=1)
    else:
        tomorrow = local.date() + dt.timedelta(days=1)
        end = dt.datetime.combine(tomorrow, dt.time(6), tzinfo=local.tzinfo)
    return end.astimezone(dt.UTC).isoformat(timespec="seconds")


def paused_until(value: str, now: dt.datetime) -> dt.datetime | str | None:
    """None if not paused (or the time has passed), FOREVER, or the end time."""
    if not value:
        return None
    if value == FOREVER:
        return FOREVER
    try:
        end = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if end.tzinfo is None:
        end = end.replace(tzinfo=dt.UTC)
    return end if end > now else None


def is_paused(settings: SettingsStore, now: dt.datetime) -> bool:
    return paused_until(str(settings.get(KEY) or ""), now) is not None


def pause(settings: SettingsStore, choice: PauseChoice, now: dt.datetime) -> None:
    settings.set(KEY, until_value(choice, now))


def resume(settings: SettingsStore) -> None:
    settings.set(KEY, "")
