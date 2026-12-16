# SPDX-License-Identifier: Apache-2.0
"""What deserves a notification (F33, User experience): a bank connection that
needs the user (always), sync errors, new or changed recurring charges, a consent
that expires within 14 and again within 3 days, and an optional weekly summary
with a count only. Never a successful sync. Each thing is told once."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from tallyport.contracts.platform import NotificationKind, Notifier
from tallyport.contracts.settings import SettingsStore
from tallyport.ui.data import BankRow, NoticeRow, StatusSnapshot
from tallyport.ui.uistate import UiState, UiStateFile

if TYPE_CHECKING:
    from tallyport.ui.controller import TrayController

log = logging.getLogger(__name__)

NEEDS_YOU = frozenset({"login_required", "needs_action"})
RECURRING_NOTICES = frozenset({"notice.recurring_new", "notice.recurring_changed"})
CONSENT_DAYS = (14, 3)
SUMMARY_EVERY = dt.timedelta(days=7)
SETTING = {
    NotificationKind.ERROR: "notify.errors",
    NotificationKind.RECURRING: "notify.recurring",
    NotificationKind.WEEKLY_SUMMARY: "notify.weekly_summary",
}


@dataclass(frozen=True)
class Toast:
    kind: NotificationKind
    title_key: str
    body_key: str
    args: dict[str, str]
    action: str  # a traystate Action string for the click


def enabled(settings: SettingsStore, kind: NotificationKind) -> bool:
    if kind is NotificationKind.NEEDS_ACTION:
        return True  # can't be turned off
    try:
        return bool(settings.get(SETTING[kind]))
    except Exception:
        return False


def _bank_toast(b: BankRow) -> Toast | None:
    if b.health in NEEDS_YOU:
        return Toast(
            NotificationKind.NEEDS_ACTION,
            "notify.needs_action.title",
            "notify.needs_action.body",
            {"bank": b.name},
            f"relogin:{b.connection_id}" if b.health == "login_required" else "tab:connections",
        )
    if b.health == "error":
        return Toast(
            NotificationKind.ERROR,
            "notify.error.title",
            "notify.error.body",
            {"bank": b.name},
            "tab:activity",
        )
    return None


def _consent_toast(b: BankRow, now: dt.datetime, state: UiState) -> Toast | None:
    if b.consent_expires_at is None or not b.active:
        return None
    left = b.consent_expires_at - now
    for days in sorted(CONSENT_DAYS):
        if dt.timedelta(0) <= left <= dt.timedelta(days=days):
            if state.consent_told.get(b.connection_id, 999) <= days:
                return None
            state.consent_told[b.connection_id] = days
            return Toast(
                NotificationKind.NEEDS_ACTION,
                "notify.consent.title",
                "notify.consent.body",
                {"bank": b.name, "days": str(max(1, left.days))},
                f"relogin:{b.connection_id}",
            )
    if left > dt.timedelta(days=max(CONSENT_DAYS)):
        state.consent_told.pop(b.connection_id, None)  # renewed: tell again next time
    return None


def decide(
    state: UiState,
    status: StatusSnapshot,
    notices: list[NoticeRow],
    settings: SettingsStore,
    now: dt.datetime,
    new_transactions_since: Callable[[dt.datetime], int],
    max_notice_id: int,
) -> list[Toast]:
    """Toasts to show now; updates `state` (the caller saves it). The first call only
    takes stock, so an upgrade or first start doesn't toast old news."""
    out: list[Toast] = []
    if not state.seeded:
        state.seeded = True
        state.last_notice_id = max_notice_id
        state.health = {b.connection_id: b.health for b in status.banks}
        state.last_summary = now.astimezone(dt.UTC).isoformat()
        return out
    for b in status.banks:
        before = state.health.get(b.connection_id, "ok")
        state.health[b.connection_id] = b.health
        if b.health != before:
            toast = _bank_toast(b)
            if toast is not None and enabled(settings, toast.kind):
                out.append(toast)
        consent = _consent_toast(b, now, state)
        if consent is not None:
            out.append(consent)
    for n in notices:
        state.last_notice_id = max(state.last_notice_id, n.notice_id)
        if n.message_key in RECURRING_NOTICES and enabled(settings, NotificationKind.RECURRING):
            out.append(
                Toast(
                    NotificationKind.RECURRING,
                    "notify.recurring.title",
                    n.message_key,
                    dict(n.args),
                    "tab:activity",
                )
            )
    out.extend(_summary(state, settings, now, new_transactions_since))
    return out


def _summary(
    state: UiState,
    settings: SettingsStore,
    now: dt.datetime,
    count_since: Callable[[dt.datetime], int],
) -> list[Toast]:
    try:
        last = dt.datetime.fromisoformat(state.last_summary)
    except ValueError:
        last = None
    if last is None:
        state.last_summary = now.astimezone(dt.UTC).isoformat()
        return []
    if now - last < SUMMARY_EVERY:
        return []
    state.last_summary = now.astimezone(dt.UTC).isoformat()
    if not enabled(settings, NotificationKind.WEEKLY_SUMMARY):
        return []
    count = count_since(last)
    return [
        Toast(
            NotificationKind.WEEKLY_SUMMARY,
            "notify.summary.title",
            "notify.summary.body",
            {"count": str(count)},
            "open",
        )
    ]


class NotificationCenter:
    """Controller listener: on each status refresh, decides and shows toasts. Never
    during recovery (the data can't be read then); errors are logged, never raised."""

    def __init__(
        self,
        controller: TrayController,
        notifier: Notifier,
        state_file: UiStateFile,
        on_click: Callable[[str], None],
    ) -> None:
        self.c = controller
        self.notifier = notifier
        self.file = state_file
        self.state = state_file.load()
        self.on_click = on_click

    def status_changed(self) -> None:
        if self.c.recovery:  # called after each successful status read
            return
        data = self.c.s.data
        try:
            notices = data.notices(after_id=self.state.last_notice_id)
            toasts = decide(
                self.state,
                self.c.status,
                notices,
                self.c.s.settings,
                self.c.now(),
                data.new_transactions_since,
                data.max_notice_id(),
            )
        except Exception:
            log.exception("could not decide notifications")
            return
        self.file.save(self.state)
        for toast in toasts:
            try:
                self.notifier.notify(
                    toast.kind,
                    toast.title_key,
                    toast.body_key,
                    toast.args,
                    on_click=self._clicker(toast.action),
                )
            except Exception:
                log.exception("notification failed")

    def _clicker(self, action: str) -> Callable[[], None]:
        return lambda: self.on_click(action)

    def progress_changed(self) -> None:
        pass

    def message(self, msg: object) -> None:
        pass
