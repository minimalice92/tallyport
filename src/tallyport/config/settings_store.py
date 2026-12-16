# SPDX-License-Identifier: Apache-2.0
"""The settings store (contracts.settings.SettingsStore): the `settings` table replaces
upstream plaid-sync's INI file (M2).

- Keys, types, defaults and groups come from the frozen registry
  (contracts.settings.REGISTRY); values are JSON in `settings.value_json`.
- `get` returns the stored value, or the default when none is stored or the stored
  one is no longer valid (logged, never raised: a bad row must not stop a sync).
- `set` and `import_` validate the type and, where a setting has one, its allowed
  values (`VALIDATORS`). Unknown keys raise KeyError in get and set.
- Rows for keys this version doesn't know (written by a newer version, or imported
  from one) are kept untouched, never dropped.
- Restore defaults touches only settings shown in Options (`user_visible`), so the
  install's Link client_user_id and the first-run flag survive it.
- Export covers only `exported` settings: no Plaid environment, no pause, no
  internal state. No secret is ever a setting; secrets live in the secret store.

Settings are user data (rule 5): the tray writes them, the worker reads them.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import re
from collections.abc import Callable, Mapping
from typing import Any, Final, Protocol

from tallyport.contracts.settings import BY_KEY, REGISTRY, SETTINGS_VERSION, Group, Setting

log = logging.getLogger(__name__)

EXPORT_VERSION_KEY: Final = "$settings_version"


class SqlConnection(Protocol):
    """The part of a sqlite3 / sqlcipher3 connection (autocommit mode) used here."""

    def execute(self, sql: str, parameters: Any = ..., /) -> Any: ...


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


_TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


def _times(v: Any) -> bool:
    return (
        bool(v)
        and all(isinstance(t, str) and _TIME.fullmatch(t) for t in v)
        and len(set(v)) == len(v)
    )


def _paused_until(v: Any) -> bool:
    if v in ("", "forever"):
        return True
    try:
        dt.datetime.fromisoformat(v)
    except ValueError:
        return False
    return True


def _str_list(v: Any) -> bool:
    return all(isinstance(x, str) for x in v)


def _flags(v: Any) -> bool:
    return all(isinstance(k, str) and isinstance(x, bool) for k, x in v.items())


# Allowed values beyond the type, for settings that have them. Every registry default
# must pass its validator (tested).
VALIDATORS: Final[Mapping[str, Callable[[Any], bool]]] = {
    "plaid.environment": lambda v: v in ("sandbox", "production"),
    "schedule.times": _times,
    "schedule.paused_until": _paused_until,
    "backup.schedule": lambda v: v in ("daily", "weekly", "off"),
    "backup.keep": lambda v: 1 <= v <= 1000,
    "export.default_range_days": lambda v: 1 <= v <= 36500,
    "advanced.log_level": lambda v: v in ("debug", "info", "warning", "error"),
    "advanced.preview_features": _flags,
    "ai.hidden_groups": _str_list,
    "ai.http_port": lambda v: 1024 <= v <= 65535,
}


def is_valid(setting: Setting, value: Any) -> bool:
    if setting.type is int:
        ok = isinstance(value, int) and not isinstance(value, bool)
    else:
        ok = isinstance(value, setting.type)
    if not ok:
        return False
    check = VALIDATORS.get(setting.key)
    return check is None or bool(check(value))


class InvalidSetting(ValueError):
    """A value of the wrong type or outside the setting's allowed values."""


class DbSettingsStore:
    """SettingsStore over the database's `settings` table."""

    def __init__(self, conn: SqlConnection, *, now: Callable[[], str] = _utc_now) -> None:
        self._conn = conn
        self._now = now

    def _row(self, key: str) -> str | None:
        row = self._conn.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def get(self, key: str) -> Any:
        setting = BY_KEY[key]
        raw = self._row(key)
        if raw is not None:
            try:
                value = json.loads(raw)
            except ValueError:
                value = None
            if is_valid(setting, value):
                return value
            log.warning("setting %s holds an invalid value; using its default", key)
        return copy.deepcopy(setting.default)

    def _write(self, key: str, value: Any) -> None:
        self._conn.execute(
            "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value_json = excluded.value_json, "
            "updated_at = excluded.updated_at",
            (key, json.dumps(value, sort_keys=True), self._now()),
        )

    def set(self, key: str, value: Any) -> None:
        setting = BY_KEY[key]
        if not is_valid(setting, value):
            raise InvalidSetting(f"invalid value for setting {key}")
        self._write(key, value)

    def restore_defaults(self, group: Group | None = None) -> None:
        keys = [s.key for s in REGISTRY if s.user_visible and (group is None or s.group is group)]
        if not keys:
            return
        marks = ",".join("?" * len(keys))
        self._conn.execute(f"DELETE FROM settings WHERE key IN ({marks})", keys)  # noqa: S608

    def export(self) -> dict[str, Any]:
        out: dict[str, Any] = {EXPORT_VERSION_KEY: SETTINGS_VERSION}
        for s in REGISTRY:
            if s.exported:
                out[s.key] = self.get(s.key)
        return out

    def import_(self, values: Mapping[str, Any]) -> list[str]:
        """Apply an exported file in one transaction. Known keys that aren't exported
        (environment, pause, internal state) or whose value is invalid are skipped
        and returned; unknown keys from a newer version are stored as they are."""
        skipped: list[str] = []
        writes: list[tuple[str, Any]] = []
        for key, value in values.items():
            if key == EXPORT_VERSION_KEY:
                continue
            setting = BY_KEY.get(key)
            if setting is None:
                try:
                    json.dumps(value)
                except TypeError, ValueError:
                    skipped.append(key)
                    continue
                writes.append((key, value))
            elif not setting.exported or not is_valid(setting, value):
                skipped.append(key)
            else:
                writes.append((key, value))
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            for key, value in writes:
                self._write(key, value)
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")
        if skipped:
            log.info("settings import skipped %d key(s): %s", len(skipped), ", ".join(skipped))
        return skipped
