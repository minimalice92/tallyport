# SPDX-License-Identifier: Apache-2.0
"""Dialogs that take secrets: Plaid keys, backup passphrase, Restore. Masked fields;
each keystroke's value goes to note_typed_secret (lane B) before anything else."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import wx

from tallyport.ui.glossary import t
from tallyport.ui.secretforms import ENVIRONMENTS, PassphraseForm, PlaidKeysForm, RestoreForm
from tallyport.ui.services import SecretContext
from tallyport.ui.wxui.dialogs import show_message


def secret_field(parent: Any, s: SecretContext) -> wx.TextCtrl:  # pragma: no cover (display)
    field = wx.TextCtrl(parent, style=wx.TE_PASSWORD)
    keys = s.keys

    def on_text(event: wx.CommandEvent) -> None:
        if keys is not None and field.GetValue():
            keys.note_typed_secret(field.GetValue())
        event.Skip()

    field.Bind(wx.EVT_TEXT, on_text)
    return field


class _Form(wx.Dialog):  # pragma: no cover (needs a display)
    def __init__(self, parent: Any, title: str, intro: str) -> None:
        super().__init__(parent, title=title)
        self.gap = self.FromDIP(8)
        self.root = wx.BoxSizer(wx.VERTICAL)
        text = wx.StaticText(self, label=intro)
        text.Wrap(self.FromDIP(440))
        self.root.Add(text, 0, wx.ALL, self.gap)
        self.grid = wx.FlexGridSizer(cols=2, vgap=self.gap, hgap=self.gap)
        self.grid.AddGrowableCol(1, 1)

    def row(self, label: str, widget: Any) -> Any:
        self.grid.Add(wx.StaticText(self, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
        self.grid.Add(widget, 1, wx.EXPAND)
        return widget

    def finish(self, on_ok: Callable[[], bool]) -> None:
        self.root.Add(self.grid, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, self.gap)
        self.root.Add(
            self.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL, self.gap
        )
        self.FindWindow(wx.ID_OK).SetLabel(t("button.ok"))
        self.FindWindow(wx.ID_CANCEL).SetLabel(t("button.cancel"))

        def ok(event: wx.CommandEvent) -> None:
            if on_ok():
                event.Skip()

        self.Bind(wx.EVT_BUTTON, ok, id=wx.ID_OK)
        self.SetSizerAndFit(self.root)
        self.CentreOnParent()


class PlaidKeysDialog(_Form):  # pragma: no cover (needs a display)
    def __init__(self, parent: Any, s: SecretContext) -> None:
        super().__init__(parent, t("keys.title"), t("keys.intro"))
        self.s = s
        warn = wx.StaticText(self, label=t("keys.warning"))
        warn.Wrap(self.FromDIP(440))
        self.root.Add(warn, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, self.gap)
        self.client_id = self.row(t("keys.client_id"), secret_field(self, s))
        self.secret = self.row(t("keys.secret"), secret_field(self, s))
        self.env = self.row(
            t("keys.environment"),
            wx.Choice(self, choices=[t(f"keys.env.{e}") for e in ENVIRONMENTS]),
        )
        try:
            current = str(s.settings.get("plaid.environment")) if s.settings else "sandbox"
        except Exception:
            current = "sandbox"
        self.env.SetSelection(ENVIRONMENTS.index(current) if current in ENVIRONMENTS else 0)
        self.finish(self._save)

    def _save(self) -> bool:
        if self.s.keys is None:
            return True
        form = PlaidKeysForm(
            self.client_id.GetValue(), self.secret.GetValue(), ENVIRONMENTS[self.env.GetSelection()]
        )
        msg = form.save(self.s.keys, self.s.settings)
        if msg is not None:
            show_message(self, msg)
            return False
        return True


class PassphraseDialog(_Form):  # pragma: no cover (needs a display)
    def __init__(self, parent: Any, s: SecretContext) -> None:
        super().__init__(parent, t("passphrase.title"), t("passphrase.intro"))
        self.s = s
        n = s.keys.min_passphrase_length if s.keys else 12
        self.n = n
        self.p1 = self.row(t("passphrase.new", n=n), secret_field(self, s))
        self.p2 = self.row(t("passphrase.confirm"), secret_field(self, s))
        self.finish(self._save)

    def _save(self) -> bool:
        if self.s.keys is None:
            return True
        msg = PassphraseForm(self.p1.GetValue(), self.p2.GetValue(), self.n).save(self.s.keys)
        if msg is not None:
            show_message(self, msg)
            return False
        return True


class RestoreDialog(_Form):  # pragma: no cover (needs a display)
    def __init__(self, parent: Any, s: SecretContext, folder: str = "") -> None:
        super().__init__(parent, t("restore.title"), t("restore.intro"))
        self.s = s
        self.file = self.row(
            t("restore.file"),
            wx.FilePickerCtrl(
                self, path="", style=wx.FLP_OPEN | wx.FLP_USE_TEXTCTRL | wx.FLP_FILE_MUST_EXIST
            ),
        )
        if folder:
            self.file.SetInitialDirectory(folder)
        self.passphrase = self.row(t("restore.passphrase"), secret_field(self, s))
        self.finish(self._restore)
        self.restored = False

    def _restore(self) -> bool:
        form = RestoreForm(self.file.GetPath(), self.passphrase.GetValue())
        with wx.BusyCursor():
            out = form.restore(self.s.backup, self.s.keys)
        if out.confirm is not None:
            if not confirm_restore_anyway(self, out.confirm):
                return False
            with wx.BusyCursor():
                out = form.restore(self.s.backup, self.s.keys, drop_newer_connections=True)
        if out.message is not None:
            show_message(self, out.message)
            return False
        for warning in out.warnings:
            show_message(self, warning)
        self.restored = True
        return True


def confirm_restore_anyway(parent: Any, text: str) -> bool:  # pragma: no cover (display)
    """Cancel is the default: restoring drops connections added after the backup."""
    dlg = wx.MessageDialog(
        parent, text, t("restore.title"), wx.OK | wx.CANCEL | wx.CANCEL_DEFAULT | wx.ICON_WARNING
    )
    dlg.SetOKCancelLabels(t("restore.anyway"), t("button.cancel"))
    try:
        return bool(dlg.ShowModal() == wx.ID_OK)
    finally:
        dlg.Destroy()


def run_dialog(dlg: wx.Dialog) -> bool:  # pragma: no cover (needs a display)
    try:
        return bool(dlg.ShowModal() == wx.ID_OK)
    finally:
        dlg.Destroy()
