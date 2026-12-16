# SPDX-License-Identifier: Apache-2.0
"""Options tab (F15, F33): grouped settings from the settings registry, edited as a
Properties dialog: changes stay pending until Apply or OK; Cancel drops them.

Restore defaults (per group), Export and Import settings, per-kind notification
choices (needs action is always on), and the side effects of applying: the
scheduled task is re-registered when the schedule changes, and the startup entry
follows "start with Windows" at once, without a restart.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from tallyport.contracts.platform import Schedule, Scheduler
from tallyport.contracts.settings import (
    BY_KEY,
    REGISTRY,
    SETTINGS_VERSION,
    Group,
    Setting,
    SettingsStore,
)
from tallyport.contracts.worker import Command
from tallyport.ui.errors import UserMessage, job_message
from tallyport.ui.glossary import t
from tallyport.ui.services import StartupEntry
from tallyport.ui.workerclient import JobResult

log = logging.getLogger(__name__)

# Shown in this order. PLAID is set through the Plaid keys dialog, INTERNAL never.
GROUPS: Final = (
    Group.SCHEDULE,
    Group.STARTUP,
    Group.NOTIFICATIONS,
    Group.BACKUP,
    Group.EXPORT,
    Group.ADVANCED,
    Group.AI,
)
# Set elsewhere: the tray menu pauses syncing.
NOT_IN_OPTIONS: Final = frozenset({"schedule.paused_until"})
CHOICES: Final[Mapping[str, tuple[str, ...]]] = {
    "backup.schedule": ("daily", "weekly", "off"),
    "advanced.log_level": ("debug", "info", "warning", "error"),
}
RANGES: Final[Mapping[str, tuple[int, int]]] = {
    "backup.keep": (1, 1000),
    "export.default_range_days": (1, 36500),
    "ai.http_port": (1024, 65535),
}
EXPORT_FORMAT: Final = "settings"
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


class Effect(StrEnum):
    RESCHEDULE = "reschedule"
    STARTUP = "startup"
    LOG_LEVEL = "log_level"


def visible_settings(group: Group) -> list[Setting]:
    return [
        s for s in REGISTRY if s.group == group and s.user_visible and s.key not in NOT_IN_OPTIONS
    ]


def group_title(group: Group) -> str:
    return t(f"options.group.{group.value}")


def label(s: Setting) -> str:
    return t(s.glossary_key)


def help_text(s: Setting) -> str:
    return t(f"{s.glossary_key}.help")


def choice_label(key: str, value: str) -> str:
    return t(f"{BY_KEY[key].glossary_key}.{value}")


# --- schedule times ---------------------------------------------------------------------
def format_times(times: Sequence[str]) -> str:
    return ", ".join(times)


def parse_times(text: str) -> list[str] | None:
    """'6:00, 18:00' -> ['06:00', '18:00'] sorted and unique; None if any part is bad."""
    out = set()
    for part in re.split(r"[,;\s]+", text.strip()):
        if not part:
            continue
        m = _TIME.match(part)
        if not m:
            return None
        out.add(f"{int(m.group(1)):02d}:{m.group(2)}")
    if not out or len(out) > 24:
        return None
    return sorted(out)


def to_schedule(times: Sequence[str], at_logon: bool, on_wake: bool) -> Schedule:
    parsed = [dt.time(int(x[:2]), int(x[3:])) for x in times]
    return Schedule(times=parsed, at_logon=at_logon, on_wake=on_wake)


def validate(key: str, value: Any) -> str | None:
    """A glossary-rendered problem, or None."""
    s = BY_KEY[key]
    if s.type is int and (isinstance(value, bool) or not isinstance(value, int)):
        return t("options.bad_number", setting=label(s))
    if s.type is not int and not isinstance(value, s.type):
        return t("options.bad_value", setting=label(s))
    if key in RANGES:
        lo, hi = RANGES[key]
        if not lo <= value <= hi:
            return t("options.out_of_range", setting=label(s), low=lo, high=hi)
    if key in CHOICES and value not in CHOICES[key]:
        return t("options.bad_value", setting=label(s))
    if key == "schedule.times" and (not value or parse_times(format_times(value)) != value):
        return t("options.bad_times")
    return None


@dataclass
class ApplyResult:
    problems: list[str]
    effects: set[Effect]

    @property
    def ok(self) -> bool:
        return not self.problems


class OptionsModel:
    def __init__(self, settings: SettingsStore) -> None:
        self.settings = settings
        self.pending: dict[str, Any] = {}

    def value(self, key: str) -> Any:
        if key in self.pending:
            return self.pending[key]
        return self.settings.get(key)

    def stored(self, key: str) -> Any:
        return self.settings.get(key)

    def set(self, key: str, value: Any) -> None:
        if key not in BY_KEY:
            raise KeyError(key)
        if value == self.stored(key):
            self.pending.pop(key, None)
        else:
            self.pending[key] = value

    @property
    def dirty(self) -> bool:
        return bool(self.pending)

    def revert(self) -> None:
        self.pending.clear()

    def restore_defaults(self, group: Group) -> None:
        """Pending until Apply, like any other change in a Properties dialog."""
        for s in visible_settings(group):
            self.set(s.key, s.default)

    def problems(self) -> list[str]:
        return [p for k, v in self.pending.items() if (p := validate(k, v))]

    def apply(self) -> ApplyResult:
        problems = self.problems()
        if problems:
            return ApplyResult(problems, set())
        effects = effects_of(self.pending)
        for key, value in list(self.pending.items()):
            self.settings.set(key, value)
        self.pending.clear()
        return ApplyResult([], effects)


def effects_of(keys: Mapping[str, Any] | Sequence[str]) -> set[Effect]:
    names = set(keys)
    out: set[Effect] = set()
    if any(k.startswith("schedule.") and k not in NOT_IN_OPTIONS for k in names):
        out.add(Effect.RESCHEDULE)
    if "startup.with_windows" in names:
        out.add(Effect.STARTUP)
    if "advanced.log_level" in names:
        out.add(Effect.LOG_LEVEL)
    return out


def sync_startup_setting(settings: SettingsStore, startup: StartupEntry | None) -> None:
    """The Run entry is the truth for start with Windows: the installer writes it on a
    fresh install and the user may remove it in Task Manager, so the setting follows it
    at every start."""
    if startup is None:
        return
    try:
        on = startup.enabled()
        if bool(settings.get("startup.with_windows")) != on:
            settings.set("startup.with_windows", on)
    except Exception:
        log.exception("could not read the startup entry")


def apply_effects(
    effects: set[Effect],
    settings: SettingsStore,
    *,
    scheduler: Scheduler | None,
    worker_path: str,
    startup: StartupEntry | None,
) -> list[str]:
    """Carry out what applying settings means outside the database. Returns
    glossary-rendered problems (e.g. the task could not be registered)."""
    problems = []
    if Effect.RESCHEDULE in effects and scheduler is not None and worker_path:
        sched = to_schedule(
            settings.get("schedule.times"),
            bool(settings.get("schedule.at_logon")),
            bool(settings.get("schedule.after_wake")),
        )
        try:
            scheduler.register(sched, worker_path)
        except Exception:
            log.exception("could not re-register the scheduled task")
            problems.append(t("options.schedule_failed"))
    if Effect.STARTUP in effects and startup is not None:
        try:
            startup.set(bool(settings.get("startup.with_windows")))
        except OSError:
            log.exception("could not change the startup entry")
            problems.append(t("options.startup_failed"))
    if Effect.LOG_LEVEL in effects:
        level = str(settings.get("advanced.log_level")).upper()
        logging.getLogger().setLevel(getattr(logging, level, logging.INFO))
    return problems


# --- export and import -------------------------------------------------------------------
def export_settings(settings: SettingsStore, path: Path) -> None:
    doc = {"format": EXPORT_FORMAT, "version": SETTINGS_VERSION, "values": settings.export()}
    path.write_text(json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")


class ImportError_(ValueError):
    """The file is not a settings export."""


def read_export(path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as ex:
        raise ImportError_(type(ex).__name__) from None
    if not isinstance(doc, dict) or doc.get("format") != EXPORT_FORMAT:
        raise ImportError_("format")
    values = doc.get("values")
    if not isinstance(values, dict):
        raise ImportError_("values")
    return values


def import_settings(settings: SettingsStore, path: Path) -> tuple[list[str], set[Effect]]:
    """Returns (keys skipped, effects to apply). Unknown keys from a newer version are
    kept by the store, and invalid values are skipped here."""
    values = read_export(path)
    good = {k: v for k, v in values.items() if k not in BY_KEY or validate(k, v) is None}
    bad = [k for k in values if k not in good]
    skipped = settings.import_(good)
    return sorted(set(skipped) | set(bad)), effects_of([k for k in good if k in BY_KEY])


# --- one-time import from plaid-sync (F18) ---------------------------------------------------
LEFTOVERS_KEY: Final = "worker.imported_leftovers_not_deleted"


def import_args(ini: str, db: str, *, secure_delete: bool) -> list[str]:
    args = [Command.IMPORT_UPSTREAM.value, "--ini", ini, "--db", db]
    if secure_delete:
        args.append("--secure-delete")
    return args


def import_message(result: JobResult, ini: str, db: str) -> UserMessage | None:
    """The import's outcome. Plain-text plaid-sync files left behind are named, so the
    user can delete them (the status file doesn't list them; the tray chose them)."""
    if result.message_key == LEFTOVERS_KEY:
        return UserMessage(t(LEFTOVERS_KEY, files=f"{ini}, {db}"), "", is_error=False)
    msg = job_message(result)
    if msg is None and result.message_key:
        return UserMessage(t(result.message_key), "", is_error=False)
    return msg
