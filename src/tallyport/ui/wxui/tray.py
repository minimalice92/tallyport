# SPDX-License-Identifier: Apache-2.0
"""The tray icon: four states with their own glyphs (F13), the tooltip and the menu."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx
import wx.adv

from tallyport.ui.platform import tray_icon_path
from tallyport.ui.traystate import IconState, MenuEntry, TrayModel

WX: Any = wx  # a few wx calls lack type hints


class TrayIcon(wx.adv.TaskBarIcon):  # pragma: no cover (needs a display)
    """Double-click opens the window; right-click opens the menu (Windows conventions)."""

    def __init__(
        self,
        menu_source: Callable[[], tuple[MenuEntry, ...]],
        on_action: Callable[[str], None],
    ) -> None:
        super().__init__()
        self._menu_source = menu_source
        self._on_action = on_action
        self._icons: dict[str, wx.Icon] = {}
        self._ids: dict[int, str] = {}
        self.Bind(wx.adv.EVT_TASKBAR_LEFT_DCLICK, lambda _e: on_action("open"))

    def icon(self, state: IconState) -> wx.Icon:
        if state.value not in self._icons:
            self._icons[state.value] = wx.Icon(str(tray_icon_path(state.value)), wx.BITMAP_TYPE_ICO)
        return self._icons[state.value]

    def show(self, tray: TrayModel) -> None:
        self.SetIcon(self.icon(tray.icon), tray.tooltip)

    def _add(self, menu: wx.Menu, entry: MenuEntry) -> None:
        if entry.separator:
            menu.AppendSeparator()
            return
        if entry.children:
            sub = wx.Menu()
            for child in entry.children:
                self._add(sub, child)
            menu.AppendSubMenu(sub, entry.label)
            return
        wid = WX.NewIdRef()
        self._ids[int(wid)] = entry.action
        item = menu.Append(wid, entry.label)
        item.Enable(entry.enabled)
        self.Bind(wx.EVT_MENU, self._on_menu, id=wid)

    def CreatePopupMenu(self) -> Any:
        self._ids.clear()
        menu = wx.Menu()
        for entry in self._menu_source():
            self._add(menu, entry)
        return menu

    def _on_menu(self, event: wx.CommandEvent) -> None:
        action = self._ids.get(event.GetId())
        if action:
            wx.CallAfter(self._on_action, action)
