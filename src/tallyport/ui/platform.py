# SPDX-License-Identifier: Apache-2.0
"""The tray's platform seams (rule 14): power events, the AppUserModelID, the
single-instance mutex and the icon files.

`contracts.platform.PowerEvents` is implemented here on wx's `EVT_POWER_RESUME`
(WM_POWERBROADCAST, PBT_APMRESUMEAUTOMATIC). Code that needs a display is marked
for coverage and tested by hand (tests/ui, `gui` marker).
"""

from __future__ import annotations

import contextlib
import logging
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tallyport import branding

log = logging.getLogger(__name__)


def assets_dir() -> Path:
    """assets/icons beside the packed executable's files, or in the source tree."""
    base = getattr(sys, "_MEIPASS", None)
    root = Path(base) if base else Path(__file__).resolve().parents[3]
    return root / branding.ASSETS_ICONS


def icon_path(name: str) -> Path:
    return assets_dir() / name


def tray_icon_path(state: str) -> Path:
    return icon_path(branding.ICON_TRAY[state])


def app_icon_path() -> Path:
    return icon_path(branding.ICON_APP)


def start_menu_shortcut(identity: branding.Identity, appdata: str | None = None) -> Path:
    """The Start menu shortcut the installer creates (lane H) and toasts need: it
    carries the AppUserModelID. Named after the display name, the one place users
    see it."""
    import os

    roaming = Path.home() / "AppData" / "Roaming"  # glossary: ok (a path)
    base = appdata or os.environ.get("APPDATA") or str(roaming)
    programs = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"  # glossary: ok
    return programs / f"{identity.display_name}.lnk"


def set_app_user_model_id(app_id: str) -> bool:  # pragma: no cover (real Win32)
    """Tie this process's windows and toasts to the Start menu shortcut's ID."""
    if sys.platform != "win32":
        return False
    import ctypes

    try:
        fn = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        return int(fn(ctypes.c_wchar_p(app_id))) == 0
    except AttributeError, OSError:
        log.exception("could not set the AppUserModelID")
        return False


class WxPowerEvents:  # pragma: no cover (needs a display; gui marker)
    """PowerEvents on a wx window: calls every callback after resume from sleep."""

    def __init__(self, window: Any) -> None:
        import wx

        self._callbacks: list[Callable[[], None]] = []
        window.Bind(wx.EVT_POWER_RESUME, self._on_resume)

    def on_resume(self, callback: Callable[[], None]) -> None:
        self._callbacks.append(callback)

    def _on_resume(self, event: Any) -> None:
        event.Skip()
        for cb in list(self._callbacks):
            try:
                cb()
            except Exception:
                log.exception("resume handler failed")


class SingleInstance:  # pragma: no cover (needs wx and a session)
    """One tray per user (wx.SingleInstanceChecker) plus the named mutex Inno Setup's
    AppMutex looks for (`Identity.mutex_app`), so upgrades can close the tray."""

    def __init__(self, identity: branding.Identity) -> None:
        import wx

        self._checker = wx.SingleInstanceChecker(f"{identity.mutex_app}-{wx.GetUserId()}")
        self._mutex: Any = None
        if sys.platform == "win32" and not self._checker.IsAnotherRunning():
            try:
                import win32event  # type: ignore[import-untyped]

                self._mutex = win32event.CreateMutex(None, False, identity.mutex_app)
            except Exception:
                log.exception("could not create the app mutex")

    def another_running(self) -> bool:
        return bool(self._checker.IsAnotherRunning())


def quit_event_name(identity: branding.Identity) -> str:
    """`<app> --quit` sets this event; the running tray exits (installer upgrades)."""
    return f"Local\\{identity.app_id}-quit"  # glossary: ok


class QuitSignal:  # pragma: no cover (real Win32)
    """A named event: the tray owns it and checks it each tick; `--quit` sets it."""

    def __init__(self, identity: branding.Identity, *, create: bool) -> None:
        self._handle: Any = None
        if sys.platform != "win32":
            return
        import win32event

        name = quit_event_name(identity)
        try:
            if create:
                self._handle = win32event.CreateEvent(None, True, False, name)
            else:
                self._handle = win32event.OpenEvent(win32event.EVENT_MODIFY_STATE, False, name)
        except Exception:
            self._handle = None

    def set(self) -> bool:
        if self._handle is None:
            return False
        import win32event

        win32event.SetEvent(self._handle)
        return True

    def is_set(self) -> bool:
        if self._handle is None:
            return False
        import win32event

        return bool(win32event.WaitForSingleObject(self._handle, 0) == win32event.WAIT_OBJECT_0)


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"  # glossary: ok (registry path)


def tray_command() -> str:
    """What the startup entry runs: the packed tray, quoted."""
    return f'"{sys.executable}"'


class RunKeyStartup:  # pragma: no cover (real registry; hands-on check)
    """Start with Windows (F15) as a per-user Run value named after the app ID, the
    same value the installer's "start automatically" option writes (lane H)."""

    def __init__(self, identity: branding.Identity, command: str | None = None) -> None:
        self.name = identity.app_id
        self.command = command or tray_command()

    def enabled(self) -> bool:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                winreg.QueryValueEx(key, self.name)
                return True
        except OSError:
            return False

    def set(self, enabled: bool) -> None:
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            if enabled:
                winreg.SetValueEx(key, self.name, 0, winreg.REG_SZ, self.command)
            else:
                with contextlib.suppress(FileNotFoundError):
                    winreg.DeleteValue(key, self.name)
