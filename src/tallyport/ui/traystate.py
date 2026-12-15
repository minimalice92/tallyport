# SPDX-License-Identifier: Apache-2.0
"""The tray icon's state, tooltip and menu, from status and progress (F13, F22, F32).

Plain data, no wx: the wx tray turns `TrayModel` into an icon and a menu.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from tallyport.ui import formatting
from tallyport.ui.data import RunRow, StatusSnapshot
from tallyport.ui.glossary import t
from tallyport.ui.progresswatch import ProgressView

STALE_AFTER: Final = dt.timedelta(hours=24)  # F22
ERROR_HEALTH: Final = frozenset({"error"})
ACTION_HEALTH: Final = frozenset({"login_required", "needs_action", "disconnected"})
FAILED_RUNS: Final = frozenset({"failed", "partial"})


class IconState(StrEnum):
    """Keys of branding.ICON_TRAY."""

    OK = "ok"
    SYNCING = "syncing"
    WARNING = "warning"
    ERROR = "error"


class Action(StrEnum):
    SYNC_NOW = "sync_now"
    SYNCING = "syncing"  # the disabled "Syncing… 42%" line
    CANCEL = "cancel"
    RELOGIN = "relogin"  # + ":" + item_id
    OPEN = "open"
    TAB = "tab"  # + ":" + tab name
    HELP = "help"
    PAUSE = "pause"  # + ":" + PauseChoice
    RESUME = "resume"
    EXIT = "exit"


@dataclass(frozen=True)
class MenuEntry:
    action: str  # "" for a separator
    label: str = ""
    enabled: bool = True
    children: tuple[MenuEntry, ...] = ()

    @property
    def separator(self) -> bool:
        return not self.action and not self.children


SEPARATOR = MenuEntry("")


@dataclass(frozen=True)
class TrayInput:
    status: StatusSnapshot
    progress: ProgressView | None
    syncing: bool
    paused: bool
    last_run: RunRow | None
    now: dt.datetime
    recovery: bool = False  # keys unreadable: the recovery screen is needed (F31)


@dataclass(frozen=True)
class TrayModel:
    icon: IconState
    tooltip: str
    menu: tuple[MenuEntry, ...]


def is_stale(s: TrayInput) -> bool:
    as_of = s.status.overall.data_as_of
    return bool(s.status.active_banks) and (as_of is None or s.now - as_of > STALE_AFTER)


def icon_state(s: TrayInput) -> IconState:
    if s.recovery:
        return IconState.ERROR
    if s.syncing:
        return IconState.SYNCING
    if s.status.overall.health in ERROR_HEALTH or (
        s.last_run is not None and s.last_run.result == "failed"
    ):
        return IconState.ERROR
    if s.status.overall.needs_action or any(
        b.health in ACTION_HEALTH for b in s.status.active_banks
    ):
        return IconState.WARNING
    if is_stale(s):
        return IconState.WARNING
    return IconState.OK


def _attention(s: TrayInput) -> list[str]:
    return [b.name for b in s.status.active_banks if b.health in ACTION_HEALTH or b.needs_action]


def tooltip(s: TrayInput, icon: IconState) -> str:
    as_of = formatting.when(s.status.overall.data_as_of, s.now)
    if icon is IconState.SYNCING:
        p = s.progress
        pct = formatting.percent(p.percent) if p else 0
        if p and p.tooltip_detail:
            text = t("tray.tooltip.syncing_plain", percent=pct) + " · " + p.tooltip_detail
        else:
            text = t("tray.tooltip.syncing_plain", percent=pct)
    elif s.recovery:
        text = t("tray.tooltip.recovery")
    elif icon is IconState.ERROR:
        text = t("tray.tooltip.error", when=as_of)
    elif icon is IconState.WARNING:
        names = _attention(s)
        if len(names) == 1:
            text = t("tray.tooltip.warning", bank=names[0])
        elif names:
            text = t("tray.tooltip.warning_many", count=len(names))
        else:
            age = s.now - (s.status.overall.data_as_of or s.now)
            text = t("tray.tooltip.stale", age=formatting.duration(age.total_seconds()))
    elif s.paused:
        text = t("tray.tooltip.paused", when=as_of)
    elif not s.status.active_banks:
        text = t("tray.tooltip.ok_no_data")
    else:
        text = t("tray.tooltip.ok", when=as_of)
    return formatting.trim(text)


def menu(s: TrayInput) -> tuple[MenuEntry, ...]:
    items: list[MenuEntry] = [MenuEntry(Action.SYNC_NOW, t("menu.sync_now"), not s.syncing)]
    if s.syncing:
        pct = formatting.percent(s.progress.percent) if s.progress else 0
        items.append(MenuEntry(Action.SYNCING, t("menu.syncing", percent=pct), False))
        cancelled = bool(s.progress and s.progress.cancel_requested)
        items.append(MenuEntry(Action.CANCEL, t("menu.cancel_sync"), not cancelled))
    relogins = [
        MenuEntry(f"{Action.RELOGIN}:{b.connection_id}", t("menu.relogin", bank=b.name))
        for b in s.status.active_banks
        if b.health == "login_required"
    ]
    if relogins:
        items += [SEPARATOR, *relogins]
    items += [
        SEPARATOR,
        MenuEntry(Action.OPEN, t("menu.open")),
        MenuEntry(f"{Action.TAB}:connections", t("menu.connections")),
        MenuEntry(f"{Action.TAB}:activity", t("menu.activity")),
        MenuEntry(f"{Action.TAB}:options", t("menu.options")),
        MenuEntry(Action.HELP, t("menu.help")),
        SEPARATOR,
    ]
    if s.paused:
        items.append(MenuEntry(Action.RESUME, t("menu.resume")))
    else:
        items.append(
            MenuEntry(
                Action.PAUSE,
                t("menu.pause"),
                children=(
                    MenuEntry(f"{Action.PAUSE}:hour", t("menu.pause_hour")),
                    MenuEntry(f"{Action.PAUSE}:tomorrow", t("menu.pause_tomorrow")),
                    MenuEntry(f"{Action.PAUSE}:forever", t("menu.pause_forever")),
                ),
            )
        )
    items.append(MenuEntry(Action.EXIT, t("menu.exit")))
    return tuple(items)


def model(s: TrayInput) -> TrayModel:
    icon = icon_state(s)
    return TrayModel(icon, tooltip(s, icon), menu(s))
