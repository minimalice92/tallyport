# SPDX-License-Identifier: Apache-2.0
"""Schedule settings, Pause syncing, jitter and trigger classification."""

from __future__ import annotations

import datetime as dt
import random
from collections.abc import Mapping
from typing import Any

import pytest

from tallyport.contracts.platform import Schedule
from tallyport.contracts.settings import BY_KEY, Group
from tallyport.contracts.worker import Trigger
from tallyport.testing.fakes import FakeScheduler
from tallyport.worker import schedule as sch

D5 = [dt.time(0), dt.time(6), dt.time(12), dt.time(18)]
TZ = dt.timezone(dt.timedelta(hours=-5))


class DictSettings:
    """SettingsStore over a dict, defaults from the registry."""

    def __init__(self, values: Mapping[str, Any] | None = None) -> None:
        self.values = dict(values or {})

    def get(self, key: str) -> Any:
        return self.values.get(key, BY_KEY[key].default)

    def set(self, key: str, value: Any) -> None:
        if key not in BY_KEY:
            raise KeyError(key)
        self.values[key] = value

    def restore_defaults(self, group: Group | None = None) -> None:
        self.values.clear()

    def export(self) -> dict[str, Any]:
        return dict(self.values)

    def import_(self, values: Mapping[str, Any]) -> list[str]:
        self.values.update(values)
        return []


def test_default_settings_give_the_d5_schedule() -> None:
    s = sch.schedule_from_settings(DictSettings())
    assert s == Schedule(tuple(D5), at_logon=True, on_wake=True)


def test_apply_schedule_registers_with_current_options() -> None:
    settings = DictSettings({"schedule.times": ["18:00", "07:30", "07:30"]})
    settings.set("schedule.after_wake", False)
    fake = FakeScheduler()
    sch.apply_schedule(settings, fake, r"C:\w.exe")
    assert fake.schedule == Schedule((dt.time(7, 30), dt.time(18)), True, False)
    assert fake.worker_path == r"C:\w.exe"


@pytest.mark.parametrize("bad", [["7"], ["25:00"], ["07:5"], [7], ["aa:bb"]])
def test_bad_times_are_rejected(bad: list[object]) -> None:
    with pytest.raises(ValueError):
        sch.parse_times(bad)


def test_format_times_round_trip() -> None:
    assert sch.format_times(sch.parse_times(["6:00", "18:05"])) == ["06:00", "18:05"]


def test_pause_values_and_checks() -> None:
    now = dt.datetime(2026, 12, 15, 21, 10, tzinfo=TZ)
    hour = sch.pause_value(sch.PauseChoice.ONE_HOUR, now)
    assert sch.is_paused(hour, now)
    assert sch.is_paused(hour, now + dt.timedelta(minutes=59))
    assert not sch.is_paused(hour, now + dt.timedelta(minutes=61))

    tomorrow = sch.pause_value(sch.PauseChoice.UNTIL_TOMORROW, now)
    assert tomorrow == "2026-12-16T00:00:00-05:00"
    assert sch.is_paused(tomorrow, now)
    assert not sch.is_paused(tomorrow, dt.datetime(2026, 12, 16, 0, 1, tzinfo=TZ))

    forever = sch.pause_value(sch.PauseChoice.UNTIL_RESUMED, now)
    assert forever == sch.PAUSED_FOREVER
    assert sch.is_paused(forever, now + dt.timedelta(days=3650))
    assert sch.pause_value(sch.PauseChoice.RESUME, now) == ""
    assert not sch.is_paused("", now)


def test_broken_or_naive_pause_values() -> None:
    now = dt.datetime(2026, 12, 15, 12, 0).astimezone()
    assert not sch.is_paused("not a time", now)  # never stops syncing silently
    naive_future = (now + dt.timedelta(hours=2)).replace(tzinfo=None).isoformat()
    assert sch.is_paused(naive_future, now)
    assert sch.is_paused(naive_future, now.replace(tzinfo=None))  # naive now too
    assert sch.paused_until("2000-01-01T00:00:00+00:00", now) is None


def test_jitter_only_for_automatic_runs() -> None:
    rng = random.Random(7)
    for trig in (Trigger.SCHEDULE, Trigger.LOGON, Trigger.WAKE, Trigger.CATCH_UP):
        j = sch.jitter_seconds(trig, rng)
        assert 0.0 <= j <= sch.JITTER_MAX_S
    assert sch.jitter_seconds(Trigger.MANUAL, rng) == 0.0
    assert sch.jitter_seconds(Trigger.LINK, rng) == 0.0
    assert 0.0 <= sch.jitter_seconds(Trigger.SCHEDULE) <= sch.JITTER_MAX_S


def test_classify_trigger() -> None:
    at = dt.datetime(2026, 12, 15, 6, 3)
    assert sch.classify_trigger("schedule", at, D5) == "schedule"
    assert sch.classify_trigger("schedule", at.replace(hour=9), D5) == "catch-up"
    # Just after midnight's slot, and late on the previous day's last slot.
    assert sch.classify_trigger("schedule", dt.datetime(2026, 12, 15, 0, 9), D5) == "schedule"
    assert sch.classify_trigger("schedule", dt.datetime(2026, 12, 15, 0, 5), [dt.time(23, 58)]) == (
        "schedule"
    )
    assert sch.classify_trigger("manual", at, D5) == "manual"
    assert sch.classify_trigger("schedule", at, []) == "catch-up"
