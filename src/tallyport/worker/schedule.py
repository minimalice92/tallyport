# SPDX-License-Identifier: Apache-2.0
"""Schedule settings, Pause syncing, start jitter and trigger classification (M4).

- `schedule_from_settings` / `apply_schedule`: the Options tab's Schedule group
  becomes a `Schedule`, and Apply re-registers the task (the tray calls this).
- `is_paused` / `pause_value`: the `schedule.paused_until` setting. Automatic runs
  are skipped while paused ("skipped: paused"); Sync now and the first sync after a
  link are explicit user actions and run anyway.
- `jitter_seconds`: automatic runs wait 0 to 5 minutes at random so wake, logon and
  interval triggers don't pile up; Sync now never waits.
- `classify_trigger`: Task Scheduler gives every trigger the same arguments, so a
  run started as "schedule" is recorded as catch-up unless it starts close to one of
  the scheduled times (missed starts, logon and wake).
"""

from __future__ import annotations

import datetime as dt
import random
from collections.abc import Iterable, Sequence
from enum import StrEnum
from typing import Final

from tallyport.contracts.platform import Schedule, Scheduler
from tallyport.contracts.settings import SettingsStore
from tallyport.contracts.worker import Trigger

JITTER_MAX_S: Final = 300.0
# A scheduled start within this long after a configured time counts as on schedule.
ON_SCHEDULE_GRACE: Final = dt.timedelta(minutes=10)
PAUSED_FOREVER: Final = "forever"
AUTOMATIC_TRIGGERS: Final = frozenset(
    {Trigger.SCHEDULE, Trigger.LOGON, Trigger.WAKE, Trigger.CATCH_UP}
)


def parse_times(values: Iterable[object]) -> list[dt.time]:
    """ "HH:MM" strings to times, sorted and de-duplicated. Raises ValueError on junk."""
    out: set[dt.time] = set()
    for v in values:
        if not isinstance(v, str):
            raise ValueError(f"schedule time must be 'HH:MM', got {type(v).__name__}")
        hh, sep, mm = v.strip().partition(":")
        if not sep or not (hh.isdigit() and mm.isdigit()) or len(mm) != 2:
            raise ValueError(f"schedule time must be 'HH:MM', got {v!r}")
        out.add(dt.time(int(hh), int(mm)))
    return sorted(out)


def format_times(times: Iterable[dt.time]) -> list[str]:
    return [t.strftime("%H:%M") for t in sorted(set(times))]


def schedule_from_settings(settings: SettingsStore) -> Schedule:
    return Schedule(
        times=tuple(parse_times(settings.get("schedule.times"))),
        at_logon=bool(settings.get("schedule.at_logon")),
        on_wake=bool(settings.get("schedule.after_wake")),
    )


def apply_schedule(settings: SettingsStore, scheduler: Scheduler, worker_path: str) -> Schedule:
    """Register (or re-register) the task from the current settings. Called by the
    installer's first run and by Options → Apply when a Schedule setting changed."""
    schedule = schedule_from_settings(settings)
    scheduler.register(schedule, worker_path)
    return schedule


# --- Pause syncing ---------------------------------------------------------------------


class PauseChoice(StrEnum):
    """The tray menu's Pause syncing submenu, plus Resume."""

    ONE_HOUR = "1h"
    UNTIL_TOMORROW = "tomorrow"
    UNTIL_RESUMED = "forever"
    RESUME = "resume"


def _local(now: dt.datetime) -> dt.datetime:
    return now if now.tzinfo is not None else now.astimezone()


def pause_value(choice: PauseChoice, now: dt.datetime) -> str:
    """The `schedule.paused_until` value for a menu choice ('' resumes)."""
    now = _local(now)
    if choice is PauseChoice.ONE_HOUR:
        return (now + dt.timedelta(hours=1)).isoformat(timespec="seconds")
    if choice is PauseChoice.UNTIL_TOMORROW:
        tomorrow = dt.datetime.combine(now.date() + dt.timedelta(days=1), dt.time(), now.tzinfo)
        return tomorrow.isoformat(timespec="seconds")
    if choice is PauseChoice.UNTIL_RESUMED:
        return PAUSED_FOREVER
    return ""


def paused_until(value: str, now: dt.datetime) -> dt.datetime | None:
    """When the pause ends; datetime.max (aware) for 'forever'; None if not paused.

    A value that can't be read is treated as not paused: a broken setting must not
    stop syncing silently.
    """
    value = (value or "").strip()
    if not value:
        return None
    now = _local(now)
    if value == PAUSED_FOREVER:
        return dt.datetime.max.replace(tzinfo=dt.UTC)
    try:
        until = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if until.tzinfo is None:
        until = until.astimezone()  # naive values are local time
    return until if until > now else None


def is_paused(value: str, now: dt.datetime) -> bool:
    return paused_until(value, now) is not None


# --- Jitter and trigger ----------------------------------------------------------------


def is_automatic(trigger: str) -> bool:
    return trigger in AUTOMATIC_TRIGGERS


def jitter_seconds(trigger: str, rng: random.Random | None = None) -> float:
    """0..5 minutes for automatic runs, 0 for Sync now and link."""
    if not is_automatic(trigger):
        return 0.0
    return (rng or random.SystemRandom()).uniform(0.0, JITTER_MAX_S)


def classify_trigger(
    trigger: str,
    now: dt.datetime,
    times: Sequence[dt.time],
    grace: dt.timedelta = ON_SCHEDULE_GRACE,
) -> str:
    """Refine `schedule` into `schedule` or `catch-up` by the clock; others unchanged.

    `now` is local time (naive or aware) taken before the jitter wait.
    """
    if trigger != Trigger.SCHEDULE:
        return trigger
    for day in (now.date(), now.date() - dt.timedelta(days=1)):
        for t in times:
            slot = dt.datetime.combine(day, t.replace(tzinfo=None), tzinfo=now.tzinfo)
            if dt.timedelta(0) <= now - slot <= grace:
                return Trigger.SCHEDULE.value
    return Trigger.CATCH_UP.value
