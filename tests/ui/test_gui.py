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
    from tallyport.ui.pages import ui_state_file
    from tallyport.ui.uistate import UiState

    ui_state_file(services).save(UiState(wizard_done=True))  # no modal wizard here
    app = TrayApp(wx_app, services, open_tab="general")
    pump(wx_app)
    assert app.window.IsShown()
    for tab in ("general", "connections", "activity", "options"):
        app.open(tab)
        pump(wx_app, 100)
    menu = app.tray.CreatePopupMenu()
    assert menu.GetMenuItemCount() > 5
    from tallyport.ui.connections import CONTEXT_ACTIONS

    page = app.window.page("connections")
    assert set(page.buttons) == {"add", *CONTEXT_ACTIONS}  # right-click offers every action
    assert set(page.handlers) == set(page.buttons)
    assert app.window.help.GetLabel()  # Help (and About) from the window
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


def test_quit_ends_the_loop_with_the_wizard_open(wx_app: Any, services: Services) -> None:
    """The installer's --quit while the first-run wizard (a modal dialog) is open: the
    main loop must still end."""
    import wx

    from tallyport.ui.app import TrayApp
    from tallyport.ui.pages import ui_state_file
    from tallyport.ui.uistate import UiState

    ui_state_file(services).save(UiState(wizard_done=False))  # the wizard opens
    app = TrayApp(wx_app, services, open_tab=None)
    seen: dict[str, bool] = {}

    def quit_inside_wizard() -> None:
        seen["modal"] = any(
            isinstance(w, wx.Dialog) and w.IsModal() for w in wx.GetTopLevelWindows()
        )
        app.quit()

    def watchdog() -> None:  # a failing test must not hang the run
        seen["hung"] = True
        for w in wx.GetTopLevelWindows():
            if isinstance(w, wx.Dialog) and w.IsModal():
                w.EndModal(wx.ID_CANCEL)
        wx_app.ExitMainLoop()

    wx.CallLater(800, quit_inside_wizard)
    dog = wx.CallLater(8000, watchdog)
    wx_app.MainLoop()
    dog.Stop()
    assert seen.get("modal"), "the wizard was not open when Quit came"
    assert not seen.get("hung"), "the main loop did not end after Quit"


def test_help_recovery_and_wizard(wx_app: Any, services: Services) -> None:
    from tallyport.ui.controller import TrayController
    from tallyport.ui.uistate import UiState
    from tallyport.ui.wxui.help import HelpDialog
    from tallyport.ui.wxui.recovery import RecoveryDialog
    from tallyport.ui.wxui.wizard import FirstRunWizard

    class Tray:
        def show(self, tray: Any) -> None:
            pass

    c = TrayController(services, Tray())
    help_dlg = HelpDialog(None, c, "whats_next")
    help_dlg.Show()
    pump(wx_app, 200)
    help_dlg.Destroy()
    rec = RecoveryDialog(None, services)
    rec.Show()
    pump(wx_app, 200)
    rec.Destroy()
    wiz = FirstRunWizard(None, c, UiState())  # built, not run (RunWizard is modal)
    assert len(wiz.pages) >= 4
    wiz.wiz.Destroy()


def test_match_and_about(wx_app: Any, services: Services) -> None:
    from tallyport.contracts.worker import AccountMatch
    from tallyport.ui.connections import ReplaceModel
    from tallyport.ui.wxui.about import AboutDialog
    from tallyport.ui.wxui.connections import MatchDialog

    old = services.data.accounts("item_tartan")
    m = ReplaceModel.build(
        "item_tartan", "item_new", old, [AccountMatch(old[0].account_key, "n1", "A", "1", 80)]
    )
    dlg = MatchDialog(None, m)
    dlg.Show()
    pump(wx_app, 200)
    assert len(dlg.choices) == len(old)
    dlg.Destroy()
    box = AboutDialog(None, services)
    box.Show()
    pump(wx_app, 200)
    box.Destroy()


def test_export_dialog(wx_app: Any, services: Services, fixture_conn: Any) -> None:
    import dataclasses

    from tallyport.export import CsvExporter
    from tallyport.reader import SqlReader
    from tallyport.ui.csvexport import Exporter
    from tallyport.ui.wxui.export import ExportDialog

    class Reader(SqlReader):
        def close(self) -> None:
            pass

    s = dataclasses.replace(services, csv=Exporter(lambda: Reader(fixture_conn), CsvExporter))
    dlg = ExportDialog(None, s)
    dlg.Show()
    pump(wx_app, 200)
    assert dlg.choices and dlg._request().view == "v_transactions"
    dlg.Destroy()


def test_update_line(wx_app: Any, services: Services) -> None:
    import datetime as dt

    from tallyport.contracts.services import ReleaseInfo
    from tallyport.ui.controller import TrayController
    from tallyport.ui.wxui.general import GeneralPage

    class Tray:
        def show(self, tray: Any) -> None:
            pass

    frame = __import__("wx").Frame(None)
    c = TrayController(services, Tray())
    c.release = ReleaseInfo("9.9.9", "https://github.com/x", dt.datetime.now(dt.UTC), None, "")
    page = GeneralPage(frame, c, lambda: None)
    pump(wx_app, 100)
    assert "9.9.9" in page.update_text.GetLabel()
    frame.Destroy()


def test_ai_dialogs(wx_app: Any) -> None:
    from tallyport.branding import Identity
    from tallyport.ui.aiaccess import AiHost
    from tallyport.ui.wxui.ai import ConnectionDialog, SetupDialog

    from .conftest import MemorySettings
    from .test_aiaccess import FakeChild, FakeTokens

    h = AiHost(MemorySettings(), FakeChild, FakeTokens())
    h.apply()
    d = ConnectionDialog(None, h)
    d.Show()
    pump(wx_app, 100)
    assert d.token.GetValue() != "t1"  # masked until revealed
    d._reveal(None)
    assert d.token.GetValue() == "t1"
    d.Destroy()
    setup = SetupDialog(None, h, Identity("uitest", "Test App"))
    setup.Show()
    pump(wx_app, 100)
    setup.Destroy()
