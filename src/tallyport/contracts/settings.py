# SPDX-License-Identifier: Apache-2.0
"""Settings registry: every setting's key, type, default, group and description (rule 23).

Stored as JSON values in the `settings` table (user data). Unknown keys from a
newer version are kept, not dropped. Settings migrations run like schema
migrations; SETTINGS_VERSION is bumped by any change here. Descriptions are
glossary keys (`setting.<key>`), so the UI shows the user-facing text from the
glossary file only (rule 22). Lane B implements the store; this list is the contract.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final, Protocol, runtime_checkable

SETTINGS_VERSION: Final = 1


class Group(StrEnum):
    PLAID = "plaid"
    SCHEDULE = "schedule"
    STARTUP = "startup"
    NOTIFICATIONS = "notify"
    BACKUP = "backup"
    EXPORT = "export"
    ADVANCED = "advanced"
    AI = "ai"
    INTERNAL = "internal"  # not shown in Options


@dataclass(frozen=True)
class Setting:
    key: str
    type: type
    default: Any
    group: Group
    description: str  # one line, for contributors; the UI uses glossary key setting.<key>
    user_visible: bool = True
    exported: bool = True  # included in Options -> Export settings

    @property
    def glossary_key(self) -> str:
        return f"setting.{self.key}"


REGISTRY: Final[tuple[Setting, ...]] = (
    Setting(
        "plaid.environment",
        str,
        "sandbox",
        Group.PLAID,
        "Plaid environment the Direct provider uses: sandbox or production. Production "
        "is set only when the owner enters Production keys (M9).",
        exported=False,
    ),
    Setting(
        "schedule.times",
        list,
        ["00:00", "06:00", "12:00", "18:00"],
        Group.SCHEDULE,
        "Local times of the scheduled syncs (D5).",
    ),
    Setting("schedule.at_logon", bool, True, Group.SCHEDULE, "Sync when the user logs on."),
    Setting("schedule.after_wake", bool, True, Group.SCHEDULE, "Sync when the PC wakes."),
    Setting(
        "schedule.paused_until",
        str,
        "",
        Group.SCHEDULE,
        "ISO time until which syncing is paused; 'forever' until resumed; '' not paused.",
        exported=False,
    ),
    Setting("startup.with_windows", bool, True, Group.STARTUP, "Start the tray app at logon."),
    Setting(
        "startup.close_to_tray",
        bool,
        True,
        Group.STARTUP,
        "Closing the window keeps the tray app running.",
    ),
    Setting("notify.errors", bool, True, Group.NOTIFICATIONS, "Notify on sync errors."),
    Setting(
        "notify.recurring",
        bool,
        True,
        Group.NOTIFICATIONS,
        "Notify on new or changed recurring charges.",
    ),
    Setting(
        "notify.weekly_summary", bool, False, Group.NOTIFICATIONS, "A weekly summary notification."
    ),
    Setting("backup.folder", str, "", Group.BACKUP, "Backup folder; '' until first run sets it."),
    Setting("backup.schedule", str, "daily", Group.BACKUP, "daily, weekly or off."),
    Setting(
        "backup.keep", int, 14, Group.BACKUP, "How many backups to keep; never the last good one."
    ),
    Setting("export.folder", str, "", Group.EXPORT, "Default CSV export folder; '' = Documents."),
    Setting("export.default_range_days", int, 90, Group.EXPORT, "Default CSV date range in days."),
    Setting("advanced.log_level", str, "info", Group.ADVANCED, "debug, info, warning or error."),
    Setting(
        "advanced.preview_features",
        dict,
        {},
        Group.ADVANCED,
        "Feature flags in preview: name -> on/off (all off by default).",
    ),
    Setting("ai.enabled", bool, True, Group.AI, "MCP server on (F35)."),
    Setting("ai.hidden_groups", list, [], Group.AI, "Account groups the AI can't see."),
    Setting("ai.allow_sql", bool, False, Group.AI, "Offer the read-only sql tool."),
    Setting("ai.http_enabled", bool, True, Group.AI, "Streamable HTTP server in the tray."),
    Setting("ai.http_port", int, 47815, Group.AI, "HTTP port; the next free one if taken."),
    Setting(
        "ai.allow_other_devices",
        bool,
        False,
        Group.AI,
        "Listen beyond 127.0.0.1 (token still required).",
    ),
    Setting(
        "internal.client_user_id",
        str,
        "",
        Group.INTERNAL,
        "Random per-install UUID for Link's client_user_id; set on first run.",
        user_visible=False,
        exported=False,
    ),
    Setting(
        "internal.first_run_done",
        bool,
        False,
        Group.INTERNAL,
        "First-run wizard completed.",
        user_visible=False,
        exported=False,
    ),
    Setting(
        "internal.last_update_check",
        str,
        "",
        Group.INTERNAL,
        "JSON: time and ETag of the last release check, and the newest release seen.",
        user_visible=False,
        exported=False,
    ),
)

BY_KEY: Final[Mapping[str, Setting]] = {s.key: s for s in REGISTRY}


@runtime_checkable
class SettingsStore(Protocol):
    def get(self, key: str) -> Any:
        """The stored value, or the registry default. Unknown keys raise KeyError."""
        ...

    def set(self, key: str, value: Any) -> None: ...
    def restore_defaults(self, group: Group | None = None) -> None: ...
    def export(self) -> dict[str, Any]: ...
    def import_(self, values: Mapping[str, Any]) -> list[str]:
        """Returns keys skipped; unknown keys from a newer version are kept."""
        ...
