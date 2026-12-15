# SPDX-License-Identifier: Apache-2.0
"""The scheduled task definition matches the plan's Windows scheduling notes."""

from __future__ import annotations

import datetime as dt
import xml.etree.ElementTree as ET

from tallyport import branding
from tallyport.contracts.platform import Schedule
from tallyport.platform import task_xml

NS = {"t": task_xml.TASK_NS}
D5 = (dt.time(0), dt.time(6), dt.time(12), dt.time(18))
IDENT = branding.Identity(app_id="acme", display_name="Acme Sync")


def _parse(text: str) -> ET.Element:
    return ET.fromstring(text)


def test_default_schedule_has_every_trigger_and_setting() -> None:
    text = task_xml.build_task_xml(IDENT, Schedule(D5), r"C:\Apps\acme-worker.exe", "PC\\me")
    root = _parse(text)
    cal = root.findall("t:Triggers/t:CalendarTrigger", NS)
    assert [c.findtext("t:StartBoundary", namespaces=NS) for c in cal] == [
        "2026-01-01T00:00:00",
        "2026-01-01T06:00:00",
        "2026-01-01T12:00:00",
        "2026-01-01T18:00:00",
    ]
    assert all(c.findtext("t:ScheduleByDay/t:DaysInterval", namespaces=NS) == "1" for c in cal)
    assert root.findtext("t:Triggers/t:LogonTrigger/t:UserId", namespaces=NS) == "PC\\me"
    sub = root.findtext("t:Triggers/t:EventTrigger/t:Subscription", namespaces=NS)
    assert sub is not None
    assert "Power-Troubleshooter" in sub and "EventID=1" in sub and 'Path="System"' in sub

    settings = root.find("t:Settings", NS)
    assert settings is not None
    s = {el.tag.split("}")[1]: el.text for el in settings}
    assert s["StartWhenAvailable"] == "true"
    assert s["MultipleInstancesPolicy"] == "IgnoreNew"
    assert s["DisallowStartIfOnBatteries"] == "false"
    assert s["StopIfGoingOnBatteries"] == "false"
    assert s["WakeToRun"] == "false"
    assert s["ExecutionTimeLimit"] == "PT30M"

    p = root.find("t:Principals/t:Principal", NS)
    assert p is not None
    assert p.findtext("t:LogonType", namespaces=NS) == "InteractiveToken"
    assert p.findtext("t:RunLevel", namespaces=NS) == "LeastPrivilege"
    assert p.findtext("t:UserId", namespaces=NS) == "PC\\me"

    exe = root.find("t:Actions/t:Exec", NS)
    assert exe is not None
    assert exe.findtext("t:Command", namespaces=NS) == r"C:\Apps\acme-worker.exe"
    assert exe.findtext("t:Arguments", namespaces=NS) == "sync --trigger schedule"
    assert exe.findtext("t:WorkingDirectory", namespaces=NS) == r"C:\Apps"
    assert root.findtext("t:RegistrationInfo/t:URI", namespaces=NS) == "\\acme-sync"


def test_task_name_and_text_come_from_identity_not_a_literal() -> None:
    text = task_xml.build_task_xml(IDENT, Schedule(D5), r"C:\x.exe", "me")
    assert IDENT.task_name in text
    assert branding.APP_ID not in text


def test_options_turn_triggers_off_and_dedupe_times() -> None:
    sched = Schedule((dt.time(6), dt.time(6), dt.time(23, 30)), at_logon=False, on_wake=False)
    root = _parse(task_xml.build_task_xml(IDENT, sched, r"C:\x.exe", "me"))
    assert len(root.findall("t:Triggers/t:CalendarTrigger", NS)) == 2
    assert root.find("t:Triggers/t:LogonTrigger", NS) is None
    assert root.find("t:Triggers/t:EventTrigger", NS) is None


def test_wake_trigger_can_be_dropped_for_a_standard_user() -> None:
    text = task_xml.build_task_xml(IDENT, Schedule(D5), r"C:\x.exe", "me", wake_trigger=False)
    assert not task_xml.has_trigger(text, "EventTrigger")
    assert task_xml.has_trigger(text, "LogonTrigger")


def test_paths_with_special_characters_are_escaped() -> None:
    path = r"C:\Users\A & B <x>\acme-worker.exe"
    root = _parse(task_xml.build_task_xml(IDENT, Schedule(D5), path, "me"))
    assert root.findtext("t:Actions/t:Exec/t:Command", namespaces=NS) == path


def test_calendar_times_round_trip_with_declaration_and_disabled_triggers() -> None:
    text = task_xml.build_task_xml(IDENT, Schedule((dt.time(18), dt.time(6))), r"C:\x", "me")
    assert task_xml.calendar_times('\ufeff<?xml version="1.0" encoding="UTF-16"?>\n' + text) == [
        dt.time(6),
        dt.time(18),
    ]
    disabled = text.replace("<Enabled>true</Enabled>", "<Enabled>false</Enabled>", 1)
    assert task_xml.calendar_times(disabled) == [dt.time(18)]


def test_next_occurrence() -> None:
    now = dt.datetime(2026, 12, 15, 13, 5)
    assert task_xml.next_occurrence(D5, now) == dt.datetime(2026, 12, 15, 18, 0)
    late = dt.datetime(2026, 12, 15, 18, 0)  # exactly on a slot: the next one
    assert task_xml.next_occurrence(D5, late) == dt.datetime(2026, 12, 16, 0, 0)
    aware = dt.datetime(2026, 12, 15, 19, 0, tzinfo=dt.UTC)
    assert task_xml.next_occurrence([dt.time(6)], aware) == dt.datetime(
        2026, 12, 16, 6, tzinfo=dt.UTC
    )
    assert task_xml.next_occurrence([], now) is None
