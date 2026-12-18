# SPDX-License-Identifier: Apache-2.0
"""The tray app's entry point: `<app-id>.exe [--quit] [--tab NAME]`.

Order matters in a windowed build (rule 19): scrubbed file logging and the crash
hook first, then the AppUserModelID, the single-instance check, the services, the
tray icon and the timer that drives the controller.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
from collections.abc import Sequence
from typing import Any

from tallyport.branding import identity
from tallyport.ui.traystate import Action

log = logging.getLogger(__name__)

# After Quit has closed the database, the process ends this long later even if a
# dialog's own event loop is still running. The installer waits 5 s for the tray to
# go (QuitTray in installer/setup.iss), so this stays well under that.
EXIT_FALLBACK_S = 2.0


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--quit", action="store_true")  # installer upgrades (AppMutex)
    p.add_argument("--tab", default=None)
    args, _ = p.parse_known_args(list(argv))
    return args


def WX(module: Any) -> Any:
    """wx with its untyped calls allowed."""
    return module


def split_action(action: str) -> tuple[str, str]:
    name, _, arg = action.partition(":")
    return name, arg


class TrayApp:  # pragma: no cover (needs a display; gui marker and hands-on checks)
    def __init__(
        self,
        wx_app: Any,
        services: Any,
        *,
        open_tab: str | None,
        exit_fallback_s: float | None = None,
    ) -> None:
        import wx

        from tallyport.ui import pages
        from tallyport.ui.controller import TrayController
        from tallyport.ui.platform import QuitSignal, WxPowerEvents
        from tallyport.ui.wxui.tray import TrayIcon
        from tallyport.ui.wxui.window import MainWindow

        self.wx = wx
        self.app = wx_app
        self.exit_fallback_s = exit_fallback_s
        self.quitting = False
        self.services = services
        self.tray = TrayIcon(self._menu, self.on_action)
        self.controller = TrayController(services, self.tray)
        self.controller.listeners.append(self)
        self.window = MainWindow(
            self.controller,
            pages.page_factories(),
            close_to_tray=self._close_to_tray,
            on_quit=self.quit,
            on_help=self.show_help,
        )
        self.power = WxPowerEvents(self.window)
        self.power.on_resume(self.controller.on_wake)
        self.quit_signal = QuitSignal(services.identity, create=True)
        pages.attach(self)
        self.timer = wx.Timer()
        self.timer.Bind(wx.EVT_TIMER, self._on_timer)
        self.controller.refresh_status()
        self._on_timer(None)
        if open_tab:
            self.open(open_tab)

    def _menu(self) -> Any:
        return self.controller.tray_model().menu

    def _close_to_tray(self) -> bool:
        try:
            return bool(self.services.settings.get("startup.close_to_tray"))
        except Exception:
            return True

    def _on_timer(self, _event: Any) -> None:
        if self.quit_signal.is_set():
            self.quit()
            return
        try:
            delay = self.controller.tick()
        except Exception:
            log.exception("tray tick failed")
            delay = 1000
        self.timer.StartOnce(delay)

    def open(self, tab: str = "general") -> None:
        self.window.show_tab(tab)

    def on_action(self, action: str) -> None:
        from tallyport.ui.pause import PauseChoice

        name, arg = split_action(action)
        c = self.controller
        if name == Action.SYNC_NOW:
            c.sync_now()
        elif name == Action.CANCEL:
            c.cancel_sync()
        elif name == Action.RELOGIN:
            c.relogin(arg)
        elif name == Action.OPEN:
            self.open("general")
        elif name == Action.TAB:
            self.open(arg)
        elif name == Action.HELP:
            self.show_help()
        elif name == Action.PAUSE:
            c.pause(PauseChoice(arg))
        elif name == Action.RESUME:
            c.resume()
        elif name == Action.EXIT:
            self.quit()

    def show_help(self) -> None:
        from tallyport.ui import pages

        pages.show_help(self)

    # --- controller.Listener -------------------------------------------------------------
    def status_changed(self) -> None:
        pass

    def progress_changed(self) -> None:
        pass

    def message(self, msg: Any) -> None:
        from tallyport.ui.wxui.dialogs import show_message

        parent = self.window if self.window.IsShown() else None
        show_message(parent, msg)

    def quit(self) -> None:
        """End the tray. A modal dialog (the first-run wizard, a message, Options
        dialogs) runs its own event loop, which ExitMainLoop alone does not end: the
        installer's --quit then left the process running and the upgrade stopped."""
        if self.quitting:
            return
        self.quitting = True
        self.shutdown()
        wx = self.wx
        for w in list(wx.GetTopLevelWindows()):
            try:
                if isinstance(w, wx.Dialog) and w.IsModal():
                    w.EndModal(wx.ID_CANCEL)
            except Exception:
                log.exception("could not close a dialog on quit")
        # A dialog's loop handles pending calls while it ends, so one ExitMainLoop (or
        # a CallAfter) can land there instead of the main loop: keep asking until the
        # main loop has ended.
        self.app.ExitMainLoop()
        self.exit_timer = wx.Timer()
        self.exit_timer.Bind(wx.EVT_TIMER, lambda _e: self.app.ExitMainLoop())
        self.exit_timer.Start(50)
        if self.exit_fallback_s is not None:
            t = threading.Timer(self.exit_fallback_s, _exit_now)
            t.daemon = True
            t.start()

    def shutdown(self) -> None:
        """Close the tray, the window and the database, keeping the process (restore
        needs the database closed, then a new TrayApp starts on the restored data)."""
        self.timer.Stop()
        if self.controller.ai is not None:
            self.controller.ai.stop()
        self.tray.RemoveIcon()
        self.tray.Destroy()
        self.window.Destroy()
        try:
            self.services.close()
        except Exception:
            log.exception("closing services failed")


def _exit_now() -> None:  # pragma: no cover (ends the process)
    log.warning("the tray did not end after Quit; ending the process")
    logging.shutdown()
    os._exit(0)


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover (whole process)
    from tallyport.ui import wiring
    from tallyport.ui.platform import QuitSignal, SingleInstance, set_app_user_model_id

    wiring.setup_logging()
    args = parse_args(sys.argv[1:] if argv is None else argv)
    ident = identity()
    if args.quit:
        QuitSignal(ident, create=False).set()
        return 0
    set_app_user_model_id(ident.app_user_model_id)
    import wx

    wx_app: Any = WX(wx).App(False)
    wx_app.SetAppDisplayName(ident.display_name)
    wx_app.SetExitOnFrameDelete(False)  # a tray app: Exit in the menu ends it
    instance = SingleInstance(ident)
    if instance.another_running():
        log.info("another tray is running; exiting")
        return 0
    from tallyport.ui import pages

    services = pages.start_services(ident)
    if services is None:
        return 1
    wx_app.tray_app = TrayApp(wx_app, services, open_tab=args.tab, exit_fallback_s=EXIT_FALLBACK_S)
    wx_app.MainLoop()
    del instance
    return 0
