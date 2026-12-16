# SPDX-License-Identifier: Apache-2.0
"""Export to CSV dialog (F10): view, optional From and To dates, destination file."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import wx
import wx.adv

from tallyport.ui import csvexport as model
from tallyport.ui.errors import UserMessage
from tallyport.ui.glossary import t
from tallyport.ui.services import Services
from tallyport.ui.wxui.dialogs import show_message

WX: Any = wx
WXA: Any = wx.adv


def _to_wx(d: dt.date) -> Any:
    return WX.DateTime.FromDMY(d.day, d.month - 1, d.year)


def _from_wx(value: Any) -> dt.date | None:
    if not value.IsValid():
        return None
    return dt.date(value.GetYear(), value.GetMonth() + 1, value.GetDay())


class ExportDialog(wx.Dialog):  # pragma: no cover (needs a display)
    def __init__(self, parent: Any, s: Services) -> None:
        super().__init__(parent, title=t("export.title"))
        self.s = s
        assert s.csv is not None
        self.csv = s.csv
        try:
            views = self.csv.views()
        except Exception:
            views = []
        self.choices = model.view_choices(views)
        start, end = model.default_range(s.settings, dt.date.today())
        gap = self.FromDIP(8)
        root = wx.BoxSizer(wx.VERTICAL)
        intro = wx.StaticText(self, label=t("export.intro"))
        intro.Wrap(self.FromDIP(440))
        root.Add(intro, 0, wx.ALL, gap)
        grid = wx.FlexGridSizer(cols=2, vgap=gap, hgap=gap)
        grid.AddGrowableCol(1, 1)
        grid.Add(wx.StaticText(self, label=t("export.view")), 0, wx.ALIGN_CENTER_VERTICAL)
        self.view = WX.Choice(self, choices=[label for _v, label in self.choices])
        self.view.SetSelection(0 if self.choices else -1)
        grid.Add(self.view, 1, wx.EXPAND)
        style = WXA.DP_DROPDOWN | WXA.DP_SHOWCENTURY | WXA.DP_ALLOWNONE
        grid.Add(wx.StaticText(self, label=t("export.from")), 0, wx.ALIGN_CENTER_VERTICAL)
        self.start = WXA.DatePickerCtrl(self, dt=_to_wx(start), style=style)
        grid.Add(self.start, 1, wx.EXPAND)
        grid.Add(wx.StaticText(self, label=t("export.to")), 0, wx.ALIGN_CENTER_VERTICAL)
        self.end = WXA.DatePickerCtrl(self, dt=_to_wx(end), style=style)
        grid.Add(self.end, 1, wx.EXPAND)
        grid.Add(wx.StaticText(self, label=t("export.file")), 0, wx.ALIGN_CENTER_VERTICAL)
        self.dest = wx.FilePickerCtrl(
            self,
            path=str(model.default_folder(s.settings) / "export.csv"),  # glossary: ok
            wildcard="*.csv",
            style=wx.FLP_SAVE | wx.FLP_OVERWRITE_PROMPT | wx.FLP_USE_TEXTCTRL,
        )
        grid.Add(self.dest, 1, wx.EXPAND)
        root.Add(grid, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, gap)
        hint = wx.StaticText(self, label=t("export.range_hint"))
        hint.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))
        root.Add(hint, 0, wx.ALL, gap)
        buttons = self.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        self.FindWindow(wx.ID_OK).SetLabel(t("export.run"))
        self.FindWindow(wx.ID_CANCEL).SetLabel(t("button.cancel"))
        root.Add(buttons, 0, wx.EXPAND | wx.ALL, gap)
        self.Bind(wx.EVT_BUTTON, self._run, id=wx.ID_OK)
        self.view.Bind(wx.EVT_CHOICE, lambda _e: self._suggest())
        self.SetSizerAndFit(root)
        self._suggest()
        self.CentreOnParent()

    def _request(self) -> model.ExportRequest:
        view = self.choices[max(0, self.view.GetSelection())][0] if self.choices else ""
        return model.ExportRequest(
            view,
            _from_wx(self.start.GetValue()),
            _from_wx(self.end.GetValue()),
            Path(self.dest.GetPath()),
        )

    def _suggest(self) -> None:
        req = self._request()
        if req.view:
            folder = Path(self.dest.GetPath()).parent
            self.dest.SetPath(str(folder / model.suggested_name(req.view, req.start, req.end)))

    def _run(self, _e: Any) -> None:
        req = self._request()
        if not req.view:
            show_message(self, UserMessage(t("export.no_data"), "", is_error=False))
            return
        with wx.BusyCursor():
            msg = self.csv.run(req)
        show_message(self, msg)
        if not msg.is_error and not req.problems():
            self.EndModal(wx.ID_OK)
