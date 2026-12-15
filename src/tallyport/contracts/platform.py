# SPDX-License-Identifier: Apache-2.0
"""Platform seams (rule 14): Credential Manager, Task Scheduler, mutexes,
notifications and power events are called only through these interfaces.

Implementations: secrets (lane B, `tallyport.secrets.wincred`), scheduler and
mutex (lane D, `tallyport.platform.windows`), notifier, tray and power events
(lane E, `tallyport.ui.platform`). Each has an in-memory fake in
`tallyport.testing.fakes` for other lanes.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

# A Windows credential blob holds at most 2560 bytes.
CREDENTIAL_MAX_BYTES = 2560


class SecretUnavailable(Exception):
    """A credential exists but can't be read (e.g. DPAPI after an admin password
    reset). Leads to the recovery screen (F31). A credential that was never written is
    not this error: `get` returns None, and the caller asks for it (e.g. the wizard's
    Plaid keys page).
    The message never contains the value."""


@runtime_checkable
class SecretStore(Protocol):
    """Targets come from branding.Identity (cred_* names); values never logged.

    There is no listing: Credential Manager can't be listed by prefix reliably, so
    backups enumerate items.item_id and read each Identity.cred_item(id) by name.
    """

    def get(self, target: str) -> str | None:
        """None if absent; SecretUnavailable if present but unreadable."""
        ...

    def set(self, target: str, value: str) -> None: ...
    def delete(self, target: str) -> bool: ...


@dataclass(frozen=True)
class Schedule:
    times: Sequence[dt.time]  # local time; default 00:00, 06:00, 12:00, 18:00 (D5)
    at_logon: bool = True
    on_wake: bool = True


@runtime_checkable
class Scheduler(Protocol):
    """Per-user Task Scheduler task named branding.Identity.task_name."""

    def register(self, schedule: Schedule, worker_path: str) -> None: ...
    def unregister(self) -> bool: ...
    def is_registered(self) -> bool: ...
    def next_run(self) -> dt.datetime | None: ...


@runtime_checkable
class NamedMutex(Protocol):
    def acquire(self, timeout_s: float = 0.0) -> bool: ...
    def release(self) -> None: ...
    def is_held_elsewhere(self) -> bool: ...


class NotificationKind(StrEnum):
    """Per-kind choices in Options (F33). NEEDS_ACTION can't be turned off."""

    NEEDS_ACTION = "needs_action"
    ERROR = "error"
    RECURRING = "recurring"
    WEEKLY_SUMMARY = "weekly_summary"


@runtime_checkable
class Notifier(Protocol):
    """Toasts with the app's AppUserModelID, falling back to tray balloons."""

    def notify(
        self,
        kind: NotificationKind,
        title_key: str,
        body_key: str,
        args: dict[str, str],
        on_click: Callable[[], None] | None = None,
    ) -> None: ...


@runtime_checkable
class PowerEvents(Protocol):
    def on_resume(self, callback: Callable[[], None]) -> None: ...
