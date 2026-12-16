# SPDX-License-Identifier: Apache-2.0
"""AI access dialogs: connection details (URL and masked token, reveal, copy,
regenerate) and Set up an AI app (copies the text each app needs)."""

from __future__ import annotations

from typing import Any

import wx

from tallyport.ui import aiaccess
from tallyport.ui.aiaccess import Client
from tallyport.ui.errors import UserMessage
from tallyport.ui.glossary import t
from tallyport.ui.wxui.dialogs import confirm, copy_to_clipboard, show_message


class ConnectionDialog(wx.Dialog):  # pragma: no cover (needs a display)
    def __init__(self, parent: Any, ai: aiaccess.AiHost) -> None:
        super().__init__(parent, title=t("ai.details_title"))
        self.ai = ai
        self.revealed = False
        gap = self.FromDIP(8)
        root = wx.BoxSizer(wx.VERTICAL)
        grid = wx.FlexGridSizer(cols=2, vgap=gap, hgap=gap)
        grid.AddGrowableCol(1, 1)
        grid.Add(wx.StaticText(self, label=t("ai.url")), 0, wx.ALIGN_CENTER_VERTICAL)
        self.url = wx.TextCtrl(self, style=wx.TE_READONLY, size=self.FromDIP(wx.Size(320, -1)))
        grid.Add(self.url, 1, wx.EXPAND)
        grid.Add(wx.StaticText(self, label=t("ai.token")), 0, wx.ALIGN_CENTER_VERTICAL)
        self.token = wx.TextCtrl(self, style=wx.TE_READONLY)
        grid.Add(self.token, 1, wx.EXPAND)
        root.Add(grid, 0, wx.EXPAND | wx.ALL, gap)
        row = wx.BoxSizer(wx.HORIZONTAL)
        for key, handler in (
            ("ai.reveal", self._reveal),
            ("ai.copy", self._copy),
            ("ai.rotate", self._rotate),
        ):
            b = wx.Button(self, label=t(key))
            b.Bind(wx.EVT_BUTTON, handler)
            row.Add(b, 0, wx.RIGHT, gap)
        root.Add(row, 0, wx.LEFT | wx.RIGHT, gap)
        close = wx.Button(self, wx.ID_CLOSE, t("button.close"))
        close.Bind(wx.EVT_BUTTON, lambda _e: self.EndModal(wx.ID_CLOSE))
        self.SetEscapeId(wx.ID_CLOSE)
        root.Add(close, 0, wx.ALIGN_RIGHT | wx.ALL, gap)
        self.SetSizerAndFit(root)
        self._show()
        self.CentreOnParent()

    def _show(self) -> None:
        url = self.ai.url()
        self.url.SetValue(url or t("ai.not_running"))
        if url is None:
            self.token.SetValue("")
        else:
            self.token.SetValue(self.ai.token() if self.revealed else aiaccess.MASK)

    def _reveal(self, _e: Any) -> None:
        self.revealed = not self.revealed
        self._show()

    def _copy(self, _e: Any) -> None:
        if self.ai.url() is not None:
            copy_to_clipboard(aiaccess.url_and_token(self.ai.url(), self.ai.token()))

    def _rotate(self, _e: Any) -> None:
        if self.ai.url() is not None and confirm(self, t("ai.rotate_confirm")):
            self.ai.rotate_token()
            self._show()


class SetupDialog(wx.Dialog):  # pragma: no cover (needs a display)
    def __init__(self, parent: Any, ai: aiaccess.AiHost | None, identity: Any) -> None:
        super().__init__(parent, title=t("ai.setup_title"))
        self.ai = ai
        self.identity = identity
        gap = self.FromDIP(8)
        root = wx.BoxSizer(wx.VERTICAL)
        for client in Client:
            box = wx.StaticBoxSizer(wx.VERTICAL, self, t(f"ai.client.{client.value}"))
            parent_box = box.GetStaticBox()
            text = wx.StaticText(parent_box, label=t(f"ai.client.{client.value}.steps"))
            text.Wrap(self.FromDIP(460))
            box.Add(text, 0, wx.ALL, gap)
            b = wx.Button(parent_box, label=t("ai.copy_setup"))
            b.Bind(wx.EVT_BUTTON, self._copier(client))
            box.Add(b, 0, wx.LEFT | wx.BOTTOM, gap)
            root.Add(box, 0, wx.EXPAND | wx.ALL, gap)
        close = wx.Button(self, wx.ID_CLOSE, t("button.close"))
        close.Bind(wx.EVT_BUTTON, lambda _e: self.EndModal(wx.ID_CLOSE))
        self.SetEscapeId(wx.ID_CLOSE)
        root.Add(close, 0, wx.ALIGN_RIGHT | wx.ALL, gap)
        self.SetSizerAndFit(root)
        self.CentreOnParent()

    def _copier(self, client: Client) -> Any:
        return lambda _e: self._copy(client)

    def _copy(self, client: Client) -> None:
        url = self.ai.url() if self.ai else None
        if client is Client.OPEN_WEBUI and url is None:
            show_message(self, UserMessage(t("ai.http_off"), "", is_error=False))
            return
        token = self.ai.token() if self.ai and url else ""
        copy_to_clipboard(aiaccess.snippet(client, self.identity, url, token))
        show_message(self, UserMessage(t("ai.copied"), "", is_error=False))
