# SPDX-License-Identifier: Apache-2.0
"""The scheduled task's XML definition (plan: Implementation notes, Windows: scheduling).

One per-user task, `Identity.task_name`, runs `<worker> sync --trigger schedule`:

- one daily CalendarTrigger per configured local time (D5: 00:00, 06:00, 12:00, 18:00),
  in local time with no time-zone offset, so the times follow the PC's clock;
- a LogonTrigger for this user only;
- an EventTrigger on the System log, Power-Troubleshooter Event ID 1 (resume from sleep);
- StartWhenAvailable (missed-start catch-up), IgnoreNew, never stopped or blocked on
  battery, never wakes the PC, 30-minute limit, InteractiveToken with least privilege.

Pure functions only: `tallyport.platform.windows` registers the result with schtasks.
"""

from __future__ import annotations

import datetime as dt
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Sequence
from pathlib import PureWindowsPath
from typing import Final

from tallyport.branding import Identity
from tallyport.contracts.platform import Schedule
from tallyport.contracts.worker import Command, Trigger

TASK_NS: Final = "http://schemas.microsoft.com/windows/2004/02/mit/task"
EXECUTION_TIME_LIMIT: Final = "PT30M"
# A fixed past date: daily triggers only need a start boundary in the past.
START_DAY: Final = dt.date(2026, 1, 1)
WAKE_QUERY: Final = (
    '<QueryList><Query Id="0" Path="System"><Select Path="System">'
    "*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]"
    "</Select></Query></QueryList>"
)
# The arguments every trigger runs with. Task Scheduler gives one action to all
# triggers, so the worker tells scheduled runs from catch-up runs by the clock
# (tallyport.worker.schedule.classify_trigger).
ACTION_ARGUMENTS: Final = f"{Command.SYNC.value} --trigger {Trigger.SCHEDULE.value}"

_BOUNDARY = re.compile(r"^\d{4}-\d{2}-\d{2}T(\d{2}):(\d{2})(?::(\d{2}))?")


def _sub(parent: ET.Element, tag: str, text: str | None = None) -> ET.Element:
    el = ET.SubElement(parent, f"{{{TASK_NS}}}{tag}")
    if text is not None:
        el.text = text
    return el


def _bool(value: bool) -> str:
    return "true" if value else "false"


def build_task_xml(
    identity: Identity,
    schedule: Schedule,
    worker_path: str,
    user_id: str,
    *,
    wake_trigger: bool = True,
) -> str:
    """The task definition as XML text (without the declaration; schtasks takes UTF-16).

    `wake_trigger` is False when registering the event trigger failed for a standard
    user; the tray's resume handler (lane E) then starts the worker instead.
    """
    ET.register_namespace("", TASK_NS)
    task = ET.Element(f"{{{TASK_NS}}}Task", {"version": "1.2"})

    reg = _sub(task, "RegistrationInfo")
    _sub(reg, "Description", identity.display_name)  # no prose: UI text lives in the glossary
    _sub(reg, "URI", "\\" + identity.task_name)

    triggers = _sub(task, "Triggers")
    for t in sorted(set(schedule.times)):
        cal = _sub(triggers, "CalendarTrigger")
        start = dt.datetime.combine(START_DAY, t.replace(second=0, microsecond=0, tzinfo=None))
        _sub(cal, "StartBoundary", start.isoformat(timespec="seconds"))
        _sub(cal, "Enabled", "true")
        by_day = _sub(cal, "ScheduleByDay")
        _sub(by_day, "DaysInterval", "1")
    if schedule.at_logon:
        logon = _sub(triggers, "LogonTrigger")
        _sub(logon, "Enabled", "true")
        _sub(logon, "UserId", user_id)
    if schedule.on_wake and wake_trigger:
        event = _sub(triggers, "EventTrigger")
        _sub(event, "Enabled", "true")
        _sub(event, "Subscription", WAKE_QUERY)

    principals = _sub(task, "Principals")
    principal = _sub(principals, "Principal", None)
    principal.set("id", "Author")
    _sub(principal, "UserId", user_id)
    _sub(principal, "LogonType", "InteractiveToken")
    _sub(principal, "RunLevel", "LeastPrivilege")

    settings = _sub(task, "Settings")
    for tag, value in (
        ("MultipleInstancesPolicy", "IgnoreNew"),
        ("DisallowStartIfOnBatteries", _bool(False)),
        ("StopIfGoingOnBatteries", _bool(False)),
        ("AllowHardTerminate", _bool(True)),
        ("StartWhenAvailable", _bool(True)),
        ("RunOnlyIfNetworkAvailable", _bool(False)),
        ("AllowStartOnDemand", _bool(True)),
        ("Enabled", _bool(True)),
        ("Hidden", _bool(False)),
        ("RunOnlyIfIdle", _bool(False)),
        ("WakeToRun", _bool(False)),
        ("ExecutionTimeLimit", EXECUTION_TIME_LIMIT),
        ("Priority", "7"),
    ):
        _sub(settings, tag, value)
    idle = _sub(settings, "IdleSettings")
    _sub(idle, "StopOnIdleEnd", _bool(False))
    _sub(idle, "RestartOnIdle", _bool(False))

    actions = _sub(task, "Actions")
    actions.set("Context", "Author")
    exe = _sub(actions, "Exec")
    _sub(exe, "Command", worker_path)
    _sub(exe, "Arguments", ACTION_ARGUMENTS)
    _sub(exe, "WorkingDirectory", str(PureWindowsPath(worker_path).parent))

    ET.indent(task)
    return ET.tostring(task, encoding="unicode")


def _strip_declaration(text: str) -> str:
    text = text.lstrip("﻿").lstrip()
    if text.startswith("<?xml"):
        text = text[text.index("?>") + 2 :]
    return text


def calendar_times(xml_text: str) -> list[dt.time]:
    """Local times of the daily CalendarTriggers in a task definition (enabled only)."""
    # Our own task definition, read back from schtasks: not untrusted input.
    root = ET.fromstring(_strip_declaration(xml_text))  # noqa: S314
    out: set[dt.time] = set()
    for cal in root.iter(f"{{{TASK_NS}}}CalendarTrigger"):
        enabled = cal.findtext(f"{{{TASK_NS}}}Enabled", "true").strip().lower()
        boundary = cal.findtext(f"{{{TASK_NS}}}StartBoundary", "")
        m = _BOUNDARY.match(boundary.strip())
        if enabled != "false" and m:
            out.add(dt.time(int(m.group(1)), int(m.group(2))))
    return sorted(out)


def has_trigger(xml_text: str, tag: str) -> bool:
    # Our own task definition, read back from schtasks: not untrusted input.
    root = ET.fromstring(_strip_declaration(xml_text))  # noqa: S314
    return any(True for _ in root.iter(f"{{{TASK_NS}}}{tag}"))


def next_occurrence(times: Iterable[dt.time], now: dt.datetime) -> dt.datetime | None:
    """The first of `times` (local, daily) strictly after `now`; None if there are none.

    `now` may be naive (local) or aware; the result has the same tzinfo.
    """
    ordered: Sequence[dt.time] = sorted(set(times))
    if not ordered:
        return None
    for day in (now.date(), now.date() + dt.timedelta(days=1)):
        for t in ordered:
            candidate = dt.datetime.combine(day, t.replace(tzinfo=None), tzinfo=now.tzinfo)
            if candidate > now:
                return candidate
    return None  # pragma: no cover (tomorrow always has the first time)
