# SPDX-License-Identifier: Apache-2.0
"""Small shared dialogs: the actionable message box with Copy details."""

from __future__ import annotations

from typing import Any

import wx

from tallyport.ui.errors import UserMessage
from tallyport.ui.glossary import t


def copy_to_clipboard(text: str) -> bool:  # pragma: no cover (needs a display)
    if not text or not wx.TheClipboard.Open():
        return False
    try:
        wx.TheClipboard.SetData(wx.TextDataObject(text))
        return True
    finally:
        wx.TheClipboard.Close()


class MessageDialog(wx.Dialog):  # pragma: no cover (needs a display)
    """What happened, what to do, and Copy details (error code and request ID only)."""

    def __init__(self, parent: Any, msg: UserMessage) -> None:
        super().__init__(parent, title=t("error.title"))
        self.msg = msg
        icon = wx.ART_ERROR if msg.is_error else wx.ART_INFORMATION
        bmp = wx.StaticBitmap(self, bitmap=wx.ArtProvider.GetBitmapBundle(icon, wx.ART_MESSAGE_BOX))
        text = wx.StaticText(self, label=msg.body)
        text.Wrap(self.FromDIP(420))
        top = wx.BoxSizer(wx.HORIZONTAL)
        top.Add(bmp, 0, wx.ALL, self.FromDIP(12))
        top.Add(text, 1, wx.ALL | wx.EXPAND, self.FromDIP(12))
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        if msg.details:
            copy = wx.Button(self, label=t("button.copy_details"))
            copy.Bind(wx.EVT_BUTTON, lambda _e: copy_to_clipboard(msg.details))
            buttons.Add(copy, 0, wx.RIGHT, self.FromDIP(8))
        ok = wx.Button(self, wx.ID_OK, t("button.ok"))
        ok.SetDefault()
        buttons.Add(ok)
        self.SetEscapeId(wx.ID_OK)
        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(top, 1, wx.EXPAND)
        root.Add(buttons, 0, wx.ALIGN_RIGHT | wx.ALL, self.FromDIP(12))
        self.SetSizerAndFit(root)
        self.CentreOnParent()


def show_message(parent: Any, msg: UserMessage) -> None:  # pragma: no cover (display)
    dlg = MessageDialog(parent, msg)
    try:
        dlg.ShowModal()
    finally:
        dlg.Destroy()


def confirm(parent: Any, text: str, *, default_no: bool = True) -> bool:  # pragma: no cover
    style = wx.YES_NO | wx.ICON_QUESTION | (wx.NO_DEFAULT if default_no else wx.YES_DEFAULT)
    dlg = wx.MessageDialog(parent, text, t("error.title"), style)
    dlg.SetYesNoLabels(t("button.yes"), t("button.no"))
    try:
        return bool(dlg.ShowModal() == wx.ID_YES)
    finally:
        dlg.Destroy()
