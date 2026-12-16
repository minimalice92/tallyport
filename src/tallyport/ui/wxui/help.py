# SPDX-License-Identifier: Apache-2.0
"""Help window: How to use and What's next from the user guide, and Export
diagnostics. Links open in the default browser."""

from __future__ import annotations

import webbrowser
from typing import Any

import wx
import wx.html

from tallyport.ui import helpdoc
from tallyport.ui.controller import TrayController
from tallyport.ui.glossary import t
from tallyport.ui.wxui.activity import export_diagnostics

WX: Any = wx
TOPICS = tuple(helpdoc.SECTIONS)


class _Html(wx.html.HtmlWindow):  # pragma: no cover (needs a display)
    def OnLinkClicked(self, link: Any) -> None:
        href = str(link.GetHref())
        if href.startswith(("https://", "http://")):
            webbrowser.open(href)


class HelpDialog(wx.Dialog):  # pragma: no cover (needs a display)
    def __init__(self, parent: Any, controller: TrayController, topic: str = TOPICS[0]):
        super().__init__(
            parent, title=t("help.title"), style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER
        )
        self.c = controller
        gap = self.FromDIP(8)
        root = wx.BoxSizer(wx.VERTICAL)
        top = wx.BoxSizer(wx.HORIZONTAL)
        self.topic = WX.Choice(self, choices=[t(f"help.{k}") for k in TOPICS])
        self.topic.SetSelection(TOPICS.index(topic) if topic in TOPICS else 0)
        self.topic.Bind(wx.EVT_CHOICE, lambda _e: self._show())
        top.Add(self.topic, 0, wx.RIGHT, gap)
        diag = wx.Button(self, label=t("activity.export"))
        diag.Bind(wx.EVT_BUTTON, lambda _e: export_diagnostics(self, self.c))
        top.Add(diag, 0, wx.RIGHT, gap)
        about_btn = wx.Button(self, label=t("help.about"))
        about_btn.Bind(wx.EVT_BUTTON, lambda _e: self._about())
        top.Add(about_btn)
        root.Add(top, 0, wx.ALL, gap)
        self.html = _Html(self, size=self.FromDIP(wx.Size(620, 460)))
        root.Add(self.html, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, gap)
        close = wx.Button(self, wx.ID_CLOSE, t("button.close"))
        close.Bind(wx.EVT_BUTTON, lambda _e: self.Destroy())
        self.SetEscapeId(wx.ID_CLOSE)
        root.Add(close, 0, wx.ALIGN_RIGHT | wx.ALL, gap)
        self.SetSizerAndFit(root)
        self._show()

    def _about(self) -> None:
        from tallyport.ui.wxui.about import AboutDialog

        AboutDialog(self, self.c.s).Show()

    def _show(self) -> None:
        self.html.SetPage(helpdoc.help_page(TOPICS[max(0, self.topic.GetSelection())]))
