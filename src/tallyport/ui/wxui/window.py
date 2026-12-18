# SPDX-License-Identifier: Apache-2.0
"""The one Properties-style window (F14): General, Connections, Activity and Options
tabs with OK, Cancel and Apply. Apply is greyed out until something changes; Esc
closes; closing keeps the tray running when "close to tray" is on (F15)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

import wx

from tallyport.ui.controller import TrayController
from tallyport.ui.errors import UserMessage
from tallyport.ui.glossary import t
from tallyport.ui.platform import app_icon_path

WX: Any = wx  # AppProgressIndicator is missing from the stubs

TABS = ("general", "connections", "activity", "options")


class Page(Protocol):
    """A tab. Pages that only act at once (General, Activity) are never dirty."""

    tab: str

    def refresh(self) -> None: ...
    def is_dirty(self) -> bool: ...
    def apply(self) -> bool: ...
    def revert(self) -> None: ...


PageFactory = Callable[[Any, TrayController, Callable[[], None]], Any]


class MainWindow(wx.Frame):  # pragma: no cover (needs a display)
    def __init__(
        self,
        controller: TrayController,
        pages: list[PageFactory],
        *,
        close_to_tray: Callable[[], bool],
        on_quit: Callable[[], None],
        on_help: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(None, title=t("window.title"))
        self._on_help = on_help
        self.controller = controller
        self._close_to_tray = close_to_tray
        self._on_quit = on_quit
        self.SetIcon(wx.Icon(str(app_icon_path()), wx.BITMAP_TYPE_ICO))
        panel = wx.Panel(self)
        self.book = wx.Notebook(panel)
        self.pages: list[Any] = []
        for factory in pages:
            page = factory(self.book, controller, self.update_buttons)
            self.book.AddPage(page, t(f"tab.{page.tab}"))
            self.pages.append(page)
        self.ok = wx.Button(panel, wx.ID_OK, t("button.ok"))
        self.cancel = wx.Button(panel, wx.ID_CANCEL, t("button.cancel"))
        self.apply = wx.Button(panel, wx.ID_APPLY, t("button.apply"))
        self.ok.Bind(wx.EVT_BUTTON, self._on_ok)
        self.cancel.Bind(wx.EVT_BUTTON, self._on_cancel)
        self.apply.Bind(wx.EVT_BUTTON, self._on_apply)
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        if on_help is not None:  # Help (and About from there) without the tray menu
            self.help = wx.Button(panel, wx.ID_HELP, t("button.help"))
            self.help.Bind(wx.EVT_BUTTON, lambda _e: self._show_help())
            buttons.Add(self.help, 0)
        buttons.AddStretchSpacer()
        for b in (self.ok, self.cancel, self.apply):
            buttons.Add(b, 0, wx.LEFT, self.FromDIP(6))
        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(self.book, 1, wx.EXPAND | wx.ALL, self.FromDIP(8))
        root.Add(buttons, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, self.FromDIP(8))
        panel.SetSizer(root)
        self.SetMinClientSize(self.FromDIP(wx.Size(620, 520)))
        self.Fit()
        self.ok.SetDefault()
        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_key)
        self.taskbar: Any = None
        try:
            self.taskbar = WX.AppProgressIndicator(self)
        except AttributeError, RuntimeError:
            self.taskbar = None
        controller.listeners.append(self)
        self.update_buttons()

    # --- tabs and buttons ----------------------------------------------------------------
    def page(self, tab: str) -> Any:
        return next((p for p in self.pages if p.tab == tab), None)

    def show_tab(self, tab: str) -> None:
        for i, page in enumerate(self.pages):
            if page.tab == tab:
                self.book.SetSelection(i)
        self.refresh_pages()
        if self.IsIconized():
            self.Iconize(False)
        self.Show()
        self.Raise()

    def refresh_pages(self) -> None:
        for page in self.pages:
            page.refresh()

    def update_buttons(self) -> None:
        self.apply.Enable(any(p.is_dirty() for p in self.pages))

    def _apply_all(self) -> bool:
        ok = all([p.apply() for p in self.pages if p.is_dirty()])
        self.update_buttons()
        return ok

    def _on_apply(self, _e: wx.CommandEvent) -> None:
        self._apply_all()

    def _on_ok(self, _e: wx.CommandEvent) -> None:
        if self._apply_all():
            self._hide_or_quit()

    def _on_cancel(self, _e: wx.CommandEvent) -> None:
        for p in self.pages:
            p.revert()
        self.update_buttons()
        self._hide_or_quit()

    def _show_help(self) -> None:
        if self._on_help is not None:
            self._on_help()

    def _on_key(self, event: wx.KeyEvent) -> None:
        if event.GetKeyCode() == wx.WXK_ESCAPE:
            self._on_cancel(wx.CommandEvent())
        elif event.GetKeyCode() == wx.WXK_F1:
            self._show_help()
        else:
            event.Skip()

    def _on_close(self, event: wx.CloseEvent) -> None:
        for p in self.pages:
            p.revert()
        if event.CanVeto() and self._close_to_tray():
            event.Veto()
            self.Hide()
            return
        self._on_quit()

    def _hide_or_quit(self) -> None:
        if self._close_to_tray():
            self.Hide()
        else:
            self._on_quit()

    # --- controller.Listener -------------------------------------------------------------
    def status_changed(self) -> None:
        if self.IsShown():
            self.refresh_pages()

    def progress_changed(self) -> None:
        for page in self.pages:
            fn = getattr(page, "progress_changed", None)
            if fn is not None:
                fn()
        if self.taskbar is not None:
            p = self.controller.progress
            if self.controller.syncing and p is not None:
                self.taskbar.SetRange(1000)
                self.taskbar.SetValue(p.gauge)
            else:
                self.taskbar.Reset()

    def message(self, msg: UserMessage) -> None:
        pass  # the app shows messages, so they appear even with the window closed
