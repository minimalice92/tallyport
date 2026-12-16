# SPDX-License-Identifier: Apache-2.0
"""Recovery screen (F31): shown when the keys in Credential Manager are missing or
don't open the database. Restore from a backup with its passphrase (the backup holds
the connections, so nothing is linked again), or enter the Plaid keys again."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

import wx

from tallyport.ui.glossary import t
from tallyport.ui.services import SecretContext
from tallyport.ui.wxui.secrets import PlaidKeysDialog, RestoreDialog, run_dialog


class Outcome(StrEnum):
    RETRY = "retry"  # something changed: try opening again
    QUIT = "quit"


class RecoveryDialog(wx.Dialog):  # pragma: no cover (needs a display)
    def __init__(self, parent: Any, kit: SecretContext, folder: str = "") -> None:
        super().__init__(parent, title=t("recovery.title"))
        self.kit = kit
        self.folder = folder
        self.outcome = Outcome.QUIT
        gap = self.FromDIP(8)
        root = wx.BoxSizer(wx.VERTICAL)
        text = wx.StaticText(self, label=t("recovery.body"))
        text.Wrap(self.FromDIP(460))
        root.Add(text, 0, wx.ALL, gap)
        for key, handler in (
            ("recovery.restore", self._restore),
            ("recovery.keys", self._keys),
            ("recovery.retry", self._retry),
            ("recovery.quit", self._quit),
        ):
            b = wx.Button(self, label=t(key))
            b.Bind(wx.EVT_BUTTON, handler)
            root.Add(b, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, gap)
            if key == "recovery.restore":
                b.SetDefault()
                b.Enable(kit.backup is not None)
            if key == "recovery.keys":
                b.Enable(kit.keys is not None)
        self.SetEscapeId(wx.ID_CANCEL)
        self.Bind(wx.EVT_CLOSE, self._quit)
        self.SetSizerAndFit(root)
        self.CentreOnScreen()

    def _restore(self, _e: Any) -> None:
        if run_dialog(RestoreDialog(self, self.kit, self.folder)):
            self._retry(None)

    def _keys(self, _e: Any) -> None:
        if run_dialog(PlaidKeysDialog(self, self.kit)):
            self._retry(None)

    def _retry(self, _e: Any) -> None:
        self.outcome = Outcome.RETRY
        self.EndModal(wx.ID_OK)

    def _quit(self, _e: Any) -> None:
        self.outcome = Outcome.QUIT
        self.EndModal(wx.ID_CANCEL)


def ask(parent: Any, kit: SecretContext, folder: str = "") -> Outcome:  # pragma: no cover
    dlg = RecoveryDialog(parent, kit, folder)
    try:
        dlg.ShowModal()
        return dlg.outcome
    finally:
        dlg.Destroy()
