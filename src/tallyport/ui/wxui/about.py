# SPDX-License-Identifier: Apache-2.0
"""About box: the rendered About text and the third-party notices."""

from __future__ import annotations

from typing import Any

import wx

from tallyport.ui import about
from tallyport.ui.glossary import t
from tallyport.ui.services import Services
from tallyport.ui.wxui.help import _Html


class AboutDialog(wx.Dialog):  # pragma: no cover (needs a display)
    def __init__(self, parent: Any, s: Services) -> None:
        super().__init__(
            parent,
            title=t("about.title"),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        gap = self.FromDIP(8)
        root = wx.BoxSizer(wx.VERTICAL)
        book = wx.Notebook(self)
        page = _Html(book, size=self.FromDIP(wx.Size(520, 380)))
        page.SetPage(about.about_html(s.identity, s.versions, s.provider_name))
        book.AddPage(page, t("about.tab"))
        notices = wx.TextCtrl(
            book, value=about.notices_text(), style=wx.TE_MULTILINE | wx.TE_READONLY | wx.HSCROLL
        )
        book.AddPage(notices, t("about.notices"))
        root.Add(book, 1, wx.EXPAND | wx.ALL, gap)
        close = wx.Button(self, wx.ID_CLOSE, t("button.close"))
        close.Bind(wx.EVT_BUTTON, lambda _e: self.Destroy())
        self.SetEscapeId(wx.ID_CLOSE)
        root.Add(close, 0, wx.ALIGN_RIGHT | wx.LEFT | wx.RIGHT | wx.BOTTOM, gap)
        self.SetSizerAndFit(root)
        self.CentreOnScreen()
