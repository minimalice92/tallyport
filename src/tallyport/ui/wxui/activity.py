# SPDX-License-Identifier: Apache-2.0
"""Activity tab widgets: the sync log and notices, filters, Copy details, Export
diagnostics."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import wx

from tallyport.ui import activity as model
from tallyport.ui import diagnostics
from tallyport.ui.activity import ActivityRow, ResultFilter
from tallyport.ui.controller import TrayController
from tallyport.ui.errors import UserMessage
from tallyport.ui.glossary import t
from tallyport.ui.wxui.dialogs import copy_to_clipboard, show_message

log = logging.getLogger(__name__)
WX: Any = wx  # Choice and ListCtrl calls lack type hints


def export_diagnostics(parent: Any, c: TrayController) -> None:  # pragma: no cover (display)
    start = str(Path.home() / "Documents")  # glossary: ok (folder name)
    dlg = wx.DirDialog(parent, t("activity.export"), start)
    try:
        if dlg.ShowModal() != wx.ID_OK:
            return
        folder = Path(dlg.GetPath())
    finally:
        dlg.Destroy()
    s = c.s
    try:
        path = diagnostics.export(
            folder,
            conn=s.data.conn,
            log_dir=s.log_dir,
            versions=s.versions,
            scrubber=s.scrubber,
        )
    except OSError:
        log.exception("could not write diagnostics")
        show_message(parent, UserMessage(t("diagnostics.failed"), "", "DIAGNOSTICS_WRITE"))
        return
    show_message(parent, UserMessage(t("diagnostics.done", path=str(path)), "", is_error=False))


class ActivityPage(wx.Panel):  # pragma: no cover (needs a display)
    tab = "activity"

    def __init__(self, parent: Any, controller: TrayController, changed: Callable[[], None]):
        super().__init__(parent)
        self.c = controller
        self.rows: list[ActivityRow] = []
        self.shown: list[ActivityRow] = []
        gap = self.FromDIP(6)
        self.bank: Any = WX.Choice(self)  # some calls lack type hints
        self.result_box: Any = WX.Choice(self)
        self._results = model.result_choices()
        self.result_box.SetItems([label for _, label in self._results])
        self.result_box.SetSelection(0)
        self._banks: list[tuple[str, str]] = []
        self.bank.Bind(wx.EVT_CHOICE, lambda _e: self._fill())
        self.result_box.Bind(wx.EVT_CHOICE, lambda _e: self._fill())
        self.list: Any = WX.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        for i, (key, width) in enumerate(
            (("activity.col_when", 150), ("activity.col_bank", 140), ("activity.col_what", 360))
        ):
            self.list.InsertColumn(i, t(key), width=self.FromDIP(width))
        self.list.Bind(wx.EVT_LIST_ITEM_SELECTED, lambda _e: self._update_buttons())
        self.list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self._on_activate)
        self.copy = wx.Button(self, label=t("activity.copy"))
        self.copy.Bind(wx.EVT_BUTTON, self._on_copy)
        self.export = wx.Button(self, label=t("activity.export"))
        self.export.Bind(wx.EVT_BUTTON, lambda _e: export_diagnostics(self, self.c))
        filters = wx.BoxSizer(wx.HORIZONTAL)
        filters.Add(
            wx.StaticText(self, label=t("activity.bank_filter")), 0, wx.ALIGN_CENTER_VERTICAL
        )
        filters.Add(self.bank, 1, wx.LEFT | wx.RIGHT, gap)
        filters.Add(
            wx.StaticText(self, label=t("activity.result_filter")), 0, wx.ALIGN_CENTER_VERTICAL
        )
        filters.Add(self.result_box, 1, wx.LEFT, gap)
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        buttons.Add(self.copy, 0, wx.RIGHT, gap)
        buttons.AddStretchSpacer()
        buttons.Add(self.export, 0)
        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(filters, 0, wx.EXPAND | wx.ALL, gap)
        root.Add(self.list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, gap)
        root.Add(buttons, 0, wx.EXPAND | wx.ALL, gap)
        self.SetSizer(root)
        self.refresh()

    def refresh(self) -> None:
        now = dt.datetime.now(dt.UTC)
        try:
            self.rows = model.load_rows(self.c.s.data, self.c.status, now)
        except Exception:
            log.exception("could not read the sync log")
            self.rows = []
        keep = (
            self._banks[self.bank.GetSelection()][0]
            if self._banks and self.bank.GetSelection() >= 0
            else ""
        )
        self._banks = model.bank_choices(self.c.status)
        self.bank.SetItems([label for _, label in self._banks])
        ids = [cid for cid, _ in self._banks]
        self.bank.SetSelection(ids.index(keep) if keep in ids else 0)
        self._fill()

    def _fill(self) -> None:
        cid = self._banks[max(0, self.bank.GetSelection())][0] if self._banks else ""
        res = self._results[max(0, self.result_box.GetSelection())][0]
        self.shown = model.filter_rows(self.rows, cid, ResultFilter(res))
        self.list.DeleteAllItems()
        for i, r in enumerate(self.shown):
            self.list.InsertItem(i, r.when_text)
            self.list.SetItem(i, 1, r.bank)
            self.list.SetItem(i, 2, r.text)
        self._update_buttons()

    def _current(self) -> ActivityRow | None:
        i = self.list.GetFirstSelected()
        return self.shown[i] if 0 <= i < len(self.shown) else None

    def _update_buttons(self) -> None:
        row = self._current()
        self.copy.Enable(row is not None and bool(row.details))

    def _on_copy(self, _e: wx.CommandEvent) -> None:
        row = self._current()
        if row is not None:
            copy_to_clipboard(row.details)

    def _on_activate(self, _e: wx.ListEvent) -> None:
        row = self._current()
        msg = row.message() if row else None
        if msg is not None:
            show_message(self, msg)

    def is_dirty(self) -> bool:
        return False

    def apply(self) -> bool:
        return True

    def revert(self) -> None:
        pass
