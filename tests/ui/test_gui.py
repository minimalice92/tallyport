# SPDX-License-Identifier: Apache-2.0
"""Opt-in smoke tests with real wx windows (GUI_TESTS=1 on a Windows desktop).

They build the tray and the window against the fixture database and fake services,
exercise each tab and dialog without user input, and close everything. They never
touch the real AppData, Credential Manager, Task Scheduler or startup entries.
"""

from __future__ import annotations

from typing import Any

import pytest

from tallyport.ui.services import Services

pytestmark = pytest.mark.gui


@pytest.fixture
def wx_app() -> Any:
    wx = pytest.importorskip("wx")
    app = wx.App(False)
    yield app
    for w in wx.GetTopLevelWindows():
        w.Destroy()
    app.Destroy()


def pump(wx_app: Any, ms: int = 300) -> None:
    import wx

    wx.CallLater(ms, wx_app.ExitMainLoop)
    wx_app.MainLoop()


def test_tray_and_window(wx_app: Any, services: Services) -> None:
    from tallyport.ui.app import TrayApp

    app = TrayApp(wx_app, services, open_tab="general")
    pump(wx_app)
    assert app.window.IsShown()
    for tab in ("general", "connections", "activity", "options"):
        app.open(tab)
        pump(wx_app, 100)
    menu = app.tray.CreatePopupMenu()
    assert menu.GetMenuItemCount() > 5
    app.controller.sync_now()
    pump(wx_app, 300)
    app.quit()


def test_assign_dialog(wx_app: Any, services: Services) -> None:
    from tallyport.ui.connections import AssignModel
    from tallyport.ui.wxui.connections import AssignDialog

    bank = services.data.status().bank("item_tartan")
    assert bank is not None
    m = AssignModel.build(bank, services.data.accounts("item_tartan"), services.data.groups())
    dlg = AssignDialog(None, m)
    dlg.Show()
    pump(wx_app, 200)
    dlg._collect()
    assert m.validate() == []
    dlg.Destroy()
