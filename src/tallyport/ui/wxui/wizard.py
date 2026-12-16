# SPDX-License-Identifier: Apache-2.0
"""First-run wizard widgets (F29). The order and the choices live in ui/wizard.py;
secrets go through secretforms (note_typed_secret on every keystroke)."""

from __future__ import annotations

import itertools
import logging
from typing import Any

import wx
import wx.adv

from tallyport.ui import options
from tallyport.ui import wizard as model
from tallyport.ui.controller import TrayController
from tallyport.ui.errors import UserMessage
from tallyport.ui.glossary import t
from tallyport.ui.secretforms import ENVIRONMENTS, PassphraseForm, PlaidKeysForm
from tallyport.ui.uistate import UiState
from tallyport.ui.wxui.dialogs import show_message
from tallyport.ui.wxui.secrets import secret_field

log = logging.getLogger(__name__)
WX: Any = wx
WXA: Any = wx.adv


class _Page(wx.adv.WizardPageSimple):  # pragma: no cover (needs a display)
    def __init__(self, wiz: Any, title: str, intro: str) -> None:
        super().__init__(wiz)
        self.gap = self.FromDIP(8)
        self.root = wx.BoxSizer(wx.VERTICAL)
        heading = wx.StaticText(self, label=title)
        heading.SetFont(heading.GetFont().Scaled(1.4).Bold())
        self.root.Add(heading, 0, wx.BOTTOM, self.gap)
        text = wx.StaticText(self, label=intro)
        text.Wrap(self.FromDIP(440))
        self.root.Add(text, 0, wx.BOTTOM, self.gap)
        self.SetSizer(self.root)

    def field(self, label: str, widget: Any) -> Any:
        self.root.Add(wx.StaticText(self, label=label), 0, wx.TOP, self.gap)
        self.root.Add(widget, 0, wx.EXPAND)
        return widget

    def leave(self) -> UserMessage | None:
        """Check and keep this page's input; a message keeps the user on the page."""
        return None


class FirstRunWizard:  # pragma: no cover (needs a display)
    def __init__(self, parent: Any, controller: TrayController, state: UiState) -> None:
        self.c = controller
        self.state = state
        s = controller.s
        self.choices = model.Choices(backup_folder=str(model.default_backup_folder()))
        try:
            self.choices.times = list(s.settings.get("schedule.times"))
        except Exception:
            log.exception("could not read sync times")
        self.wiz = WXA.Wizard(parent, title=t("wizard.title"))
        pages: list[_Page] = []
        for step in model.steps(s.keys, s.settings):
            pages.append(getattr(self, f"_page_{step.value}")())
        for a, b in itertools.pairwise(pages):
            a.SetNext(b)
            b.SetPrev(a)
        self.pages = pages
        self.wiz.GetPageAreaSizer().Add(pages[0])
        self.wiz.Bind(WXA.EVT_WIZARD_PAGE_CHANGING, self._changing)

    def _changing(self, event: Any) -> None:
        if not event.GetDirection():
            return  # going back never checks
        msg = event.GetPage().leave()
        if msg is not None:
            show_message(self.wiz, msg)
            event.Veto()

    # --- pages ---------------------------------------------------------------------------
    def _page_welcome(self) -> _Page:
        return _Page(self.wiz, t("wizard.welcome.title"), t("wizard.welcome.body"))

    def _page_plaid_keys(self) -> _Page:
        s = self.c.s
        page = _Page(self.wiz, t("keys.title"), t("keys.intro") + "\n\n" + t("keys.warning"))
        cid = page.field(t("keys.client_id"), secret_field(page, s))
        sec = page.field(t("keys.secret"), secret_field(page, s))
        env = page.field(
            t("keys.environment"),
            WX.Choice(page, choices=[t(f"keys.env.{e}") for e in ENVIRONMENTS]),
        )
        env.SetSelection(0)

        def leave() -> UserMessage | None:
            if s.keys is None:
                return None
            form = PlaidKeysForm(cid.GetValue(), sec.GetValue(), ENVIRONMENTS[env.GetSelection()])
            return form.save(s.keys, s.settings)

        page.leave = leave  # type: ignore[method-assign]
        return page

    def _page_passphrase(self) -> _Page:
        s = self.c.s
        n = s.keys.min_passphrase_length if s.keys else 12
        page = _Page(self.wiz, t("passphrase.title"), t("passphrase.intro"))
        p1 = page.field(t("passphrase.new", n=n), secret_field(page, s))
        p2 = page.field(t("passphrase.confirm"), secret_field(page, s))

        def leave() -> UserMessage | None:
            if s.keys is None:
                return None
            return PassphraseForm(p1.GetValue(), p2.GetValue(), n).save(s.keys)

        page.leave = leave  # type: ignore[method-assign]
        return page

    def _page_backup(self) -> _Page:
        page = _Page(self.wiz, t("wizard.backup.title"), t("wizard.backup.body"))
        folder = page.field(
            t("setting.backup.folder"),
            wx.DirPickerCtrl(page, path=self.choices.backup_folder, style=wx.DIRP_USE_TEXTCTRL),
        )
        values = options.CHOICES["backup.schedule"]
        sched = page.field(
            t("setting.backup.schedule"),
            WX.Choice(page, choices=[options.choice_label("backup.schedule", v) for v in values]),
        )
        sched.SetSelection(values.index(self.choices.backup_schedule))

        def leave() -> UserMessage | None:
            self.choices.backup_folder = folder.GetPath()
            self.choices.backup_schedule = values[max(0, sched.GetSelection())]
            if not self.choices.backup_folder.strip():
                return UserMessage(t("backup.no_folder"), "", is_error=False)
            return None

        page.leave = leave  # type: ignore[method-assign]
        return page

    def _page_schedule(self) -> _Page:
        page = _Page(self.wiz, t("wizard.schedule.title"), t("wizard.schedule.body"))
        times = page.field(
            t("setting.schedule.times"),
            wx.TextCtrl(page, value=options.format_times(self.choices.times)),
        )

        def leave() -> UserMessage | None:
            parsed = options.parse_times(times.GetValue())
            if parsed is None:
                return UserMessage(t("options.bad_times"), "", is_error=False)
            self.choices.times = parsed
            return None

        page.leave = leave  # type: ignore[method-assign]
        return page

    def _page_finish(self) -> _Page:
        page = _Page(self.wiz, t("wizard.finish.title"), t("wizard.finish.body"))
        add = wx.CheckBox(page, label=t("wizard.finish.add_bank"))
        add.SetValue(True)
        page.root.Add(add, 0, wx.TOP, page.gap)

        def leave() -> UserMessage | None:
            self.choices.add_bank = add.GetValue()
            return None

        page.leave = leave  # type: ignore[method-assign]
        return page

    # --- run -----------------------------------------------------------------------------
    def run(self) -> bool:
        """True if finished and the user wants to add a bank now."""
        try:
            if not self.wiz.RunWizard(self.pages[0]):
                return False
        finally:
            self.wiz.Destroy()
        s = self.c.s
        effects = model.finish(s.settings, self.state, self.choices)
        for problem in options.apply_effects(
            effects, s.settings, scheduler=s.scheduler, worker_path=s.worker_path, startup=s.startup
        ):
            show_message(None, UserMessage(problem, "", "OPTIONS_APPLY"))
        return self.choices.add_bank
