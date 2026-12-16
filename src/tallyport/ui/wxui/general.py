# SPDX-License-Identifier: Apache-2.0
"""General tab widgets: status lines, the progress gauge, per-bank lines, Sync now."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from typing import Any

import wx

from tallyport.ui.controller import TrayController
from tallyport.ui.general import general_model
from tallyport.ui.glossary import t
from tallyport.ui.progresswatch import GAUGE_RANGE

log = logging.getLogger(__name__)


class GeneralPage(wx.Panel):  # pragma: no cover (needs a display)
    tab = "general"

    def __init__(self, parent: Any, controller: TrayController, changed: Callable[[], None]):
        super().__init__(parent)
        self.c = controller
        gap = self.FromDIP(6)
        self.headline = wx.StaticText(self)
        self.headline.SetFont(self.headline.GetFont().Bold())
        self.as_of = wx.StaticText(self)
        self.next_sync = wx.StaticText(self)
        self.last = wx.StaticText(self)
        self.gauge = wx.Gauge(self, range=GAUGE_RANGE)
        self.progress = wx.StaticText(self)
        self.banks = wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        for i, key in enumerate(
            ("general.col_bank", "general.col_health", "general.col_last_sync")
        ):
            self.banks.InsertColumn(i, t(key), width=self.FromDIP((200, 180, 150)[i]))
        self.connections = wx.StaticText(self)
        self.connections_warning = wx.StaticText(self)
        self.refresh_box = wx.CheckBox(self, label=t("general.refresh"))
        self.sync_btn = wx.Button(self, label=t("general.sync_now"))
        self.cancel_btn = wx.Button(self, label=t("general.cancel"))
        self.sync_btn.Bind(wx.EVT_BUTTON, self._on_sync)
        self.cancel_btn.Bind(wx.EVT_BUTTON, lambda _e: self.c.cancel_sync())
        root = wx.BoxSizer(wx.VERTICAL)
        for w in (self.headline, self.as_of, self.next_sync, self.last):
            root.Add(w, 0, wx.LEFT | wx.RIGHT | wx.TOP, gap)
        root.Add(self.gauge, 0, wx.EXPAND | wx.ALL, gap)
        root.Add(self.progress, 0, wx.LEFT | wx.RIGHT, gap)
        root.Add(self.banks, 1, wx.EXPAND | wx.ALL, gap)
        root.Add(self.connections, 0, wx.LEFT | wx.RIGHT, gap)
        root.Add(self.connections_warning, 0, wx.LEFT | wx.RIGHT, gap)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(self.refresh_box, 1, wx.ALIGN_CENTER_VERTICAL)
        row.Add(self.cancel_btn, 0, wx.RIGHT, gap)
        row.Add(self.sync_btn, 0)
        root.Add(row, 0, wx.EXPAND | wx.ALL, gap)
        self.SetSizer(root)
        self.refresh()

    def _on_sync(self, _e: wx.CommandEvent) -> None:
        refresh = self.refresh_box.GetValue() and self.c.refresh_allowed()
        if self.c.sync_now(refresh=refresh):
            self.refresh_box.SetValue(False)
        self.progress_changed()

    def refresh(self) -> None:
        now = dt.datetime.now(dt.UTC)
        next_run = None
        if self.c.s.scheduler is not None:
            try:
                next_run = self.c.s.scheduler.next_run()
            except Exception:
                log.exception("could not read the next run time")
        try:
            paused = str(self.c.s.settings.get("schedule.paused_until") or "")
        except Exception:
            paused = ""
        m = general_model(self.c.status, self.c.last_run, next_run, paused, self.c.s.limits, now)
        self.headline.SetLabel(m.headline)
        self.as_of.SetLabel(m.data_as_of)
        self.next_sync.SetLabel(m.next_sync)
        self.last.SetLabel(m.last_result)
        self.connections.SetLabel(m.connections)
        self.connections_warning.SetLabel(m.connections_warning)
        self.banks.DeleteAllItems()
        for i, b in enumerate(m.banks):
            self.banks.InsertItem(i, b.name)
            self.banks.SetItem(i, 1, b.health)
            self.banks.SetItem(i, 2, b.last_sync)
        self.progress_changed()
        self.Layout()

    def progress_changed(self) -> None:
        p = self.c.progress
        syncing = self.c.syncing
        self.sync_btn.Enable(not syncing)
        self.cancel_btn.Enable(syncing and not (p is not None and p.cancel_requested))
        self.refresh_box.Enable(not syncing and self.c.refresh_allowed())
        if p is None:
            self.gauge.SetValue(0)
            self.progress.SetLabel("")
            return
        self.gauge.SetValue(p.gauge)
        self.progress.SetLabel(p.label)
        lines = {b.connection_id: b for b in p.banks}
        for i, b in enumerate(self.c.status.active_banks):
            line = lines.get(b.connection_id)
            if line is not None and syncing:
                self.banks.SetItem(i, 1, f"{line.text} ({round(line.percent)}%)")

    def is_dirty(self) -> bool:
        return False

    def apply(self) -> bool:
        return True

    def revert(self) -> None:
        pass
