# SPDX-License-Identifier: Apache-2.0
"""`contracts.platform.Notifier` on wx.adv.NotificationMessage: Windows toasts under
the app's AppUserModelID when the installer's Start-menu shortcut exists, else tray
balloons from the tray icon. No extra package (wx and pywin32 only)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import wx
import wx.adv

from tallyport.branding import Identity
from tallyport.contracts.platform import NotificationKind
from tallyport.ui.glossary import t
from tallyport.ui.platform import start_menu_shortcut

log = logging.getLogger(__name__)
WXA: Any = wx.adv
KEEP = 8  # recent messages kept alive so their click events still arrive


class WxNotifier:  # pragma: no cover (needs a display and a session; hands-on check)
    def __init__(self, identity: Identity, tray_icon: Any) -> None:
        self.toasts = False
        shortcut = start_menu_shortcut(identity)
        # MSWUseToasts would create a shortcut itself if none exists; only the
        # installer makes one, so without it fall back to balloons.
        if shortcut.exists():
            try:
                self.toasts = bool(
                    WXA.NotificationMessage.MSWUseToasts(str(shortcut), identity.app_user_model_id)
                )
            except Exception:
                log.exception("toasts unavailable; using tray balloons")
        if not self.toasts:
            WXA.NotificationMessage.UseTaskBarIcon(tray_icon)
        self._recent: list[Any] = []

    def notify(
        self,
        kind: NotificationKind,
        title_key: str,
        body_key: str,
        args: dict[str, str],
        on_click: Callable[[], None] | None = None,
    ) -> None:
        flags = wx.ICON_WARNING if kind is NotificationKind.NEEDS_ACTION else wx.ICON_INFORMATION
        if kind is NotificationKind.ERROR:
            flags = wx.ICON_ERROR
        msg = WXA.NotificationMessage(t(title_key, **args), t(body_key, **args), None, flags)
        if on_click is not None:
            msg.Bind(WXA.EVT_NOTIFICATION_MESSAGE_CLICK, lambda _e: on_click())
        msg.Show(WXA.NotificationMessage.Timeout_Auto)
        self._recent = [*self._recent[-(KEEP - 1) :], msg]
        log.info("notified: %s", kind.value)
