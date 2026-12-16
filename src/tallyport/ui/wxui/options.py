# SPDX-License-Identifier: Apache-2.0
"""Options tab widgets: one box per group, a one-line explanation under each option,
Restore defaults per group, Export and Import settings, and the backup and advanced
buttons."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import wx

from tallyport.contracts.settings import Group, Setting
from tallyport.contracts.worker import Command
from tallyport.ui import options as model
from tallyport.ui.controller import TrayController
from tallyport.ui.errors import UserMessage
from tallyport.ui.glossary import t
from tallyport.ui.options import OptionsModel
from tallyport.ui.secretforms import backup_error
from tallyport.ui.wxui.dialogs import confirm, show_message
from tallyport.ui.wxui.secrets import PassphraseDialog, PlaidKeysDialog, run_dialog

log = logging.getLogger(__name__)
WX: Any = wx
FOLDERS = frozenset({"backup.folder", "export.folder"})


class OptionsPage(wx.ScrolledWindow):  # pragma: no cover (needs a display)
    tab = "options"

    def __init__(self, parent: Any, controller: TrayController, changed: Callable[[], None]):
        super().__init__(parent)
        self.c = controller
        self.changed = changed
        self.m = OptionsModel(controller.s.settings)
        self.controls: dict[str, tuple[Setting, Any]] = {}
        self._loading = False
        gap = self.FromDIP(6)
        root = wx.BoxSizer(wx.VERTICAL)
        for group in model.GROUPS:
            box = wx.StaticBoxSizer(wx.VERTICAL, self, model.group_title(group))
            parent_box = box.GetStaticBox()
            if group is Group.NOTIFICATIONS:
                always = wx.CheckBox(parent_box, label=t("options.needs_action"))
                always.SetValue(True)
                always.Disable()
                box.Add(always, 0, wx.ALL, gap)
                self._help(box, parent_box, t("options.needs_action.help"))
            for s in model.visible_settings(group):
                self._add(box, parent_box, s)
            row = wx.BoxSizer(wx.HORIZONTAL)
            for label, handler in self._group_buttons(group):
                b = wx.Button(parent_box, label=label)
                b.Bind(wx.EVT_BUTTON, handler)
                row.Add(b, 0, wx.RIGHT, gap)
            restore = wx.Button(parent_box, label=t("options.restore_defaults"))
            restore.Bind(wx.EVT_BUTTON, self._restorer(group))
            row.AddStretchSpacer()
            row.Add(restore)
            box.Add(row, 0, wx.EXPAND | wx.ALL, gap)
            root.Add(box, 0, wx.EXPAND | wx.ALL, gap)
        bottom = wx.BoxSizer(wx.HORIZONTAL)
        for key, handler in (("options.export", self._export), ("options.import", self._import)):
            b = wx.Button(self, label=t(key))
            b.Bind(wx.EVT_BUTTON, handler)
            bottom.Add(b, 0, wx.RIGHT, gap)
        root.Add(bottom, 0, wx.ALL, gap)
        self.SetSizer(root)
        self.SetScrollRate(0, self.FromDIP(20))
        self.refresh()

    # --- building -------------------------------------------------------------------------
    def _help(self, box: Any, parent: Any, text: str) -> None:
        h = wx.StaticText(parent, label=text)
        h.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))
        h.Wrap(self.FromDIP(520))
        box.Add(h, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, self.FromDIP(6))

    def _add(self, box: Any, parent: Any, s: Setting) -> None:
        gap = self.FromDIP(6)
        if s.type is bool:
            ctrl: Any = wx.CheckBox(parent, label=model.label(s))
            ctrl.Bind(wx.EVT_CHECKBOX, lambda _e: self._changed(s.key))
            box.Add(ctrl, 0, wx.LEFT | wx.RIGHT | wx.TOP, gap)
        elif s.type is dict:
            ctrl = wx.StaticText(parent, label=model.label(s) + ": " + t("options.no_preview"))
            box.Add(ctrl, 0, wx.LEFT | wx.RIGHT | wx.TOP, gap)
        else:
            row = wx.BoxSizer(wx.HORIZONTAL)
            row.Add(
                wx.StaticText(parent, label=model.label(s)),
                0,
                wx.ALIGN_CENTER_VERTICAL | wx.RIGHT,
                gap,
            )
            if s.key in model.CHOICES:
                ctrl = WX.Choice(
                    parent, choices=[model.choice_label(s.key, v) for v in model.CHOICES[s.key]]
                )
                ctrl.Bind(wx.EVT_CHOICE, lambda _e: self._changed(s.key))
            elif s.type is int:
                lo, hi = model.RANGES.get(s.key, (0, 1_000_000))
                ctrl = WX.SpinCtrl(parent, min=lo, max=hi)
                ctrl.Bind(wx.EVT_SPINCTRL, lambda _e: self._changed(s.key))
                ctrl.Bind(wx.EVT_TEXT, lambda _e: self._changed(s.key))
            else:
                ctrl = wx.TextCtrl(parent)
                ctrl.Bind(wx.EVT_TEXT, lambda _e: self._changed(s.key))
            row.Add(ctrl, 1, wx.EXPAND)
            if s.key in FOLDERS:
                browse = wx.Button(parent, label=t("options.browse"))
                browse.Bind(wx.EVT_BUTTON, self._browser(ctrl))
                row.Add(browse, 0, wx.LEFT, gap)
            box.Add(row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, gap)
        self.controls[s.key] = (s, ctrl)
        self._help(box, parent, model.help_text(s))

    def _group_buttons(self, group: Group) -> list[tuple[str, Callable[[Any], None]]]:
        if group is Group.BACKUP:
            return [
                (t("backup.now"), self._backup_now),
                (t("backup.restore"), self._restore_backup),
                (t("backup.change_passphrase"), self._passphrase),
            ]
        if group is Group.EXPORT and self.c.s.csv is not None:
            return [(t("export.button"), self._export_csv)]
        if group is Group.AI:
            return [
                (t("ai.details"), self._ai_details),
                (t("ai.setup"), self._ai_setup),
            ]
        if group is Group.ADVANCED:
            return [
                (t("advanced.open_data"), self._open_data),
                (t("advanced.rotate_key"), self._rotate_key),
                (t("advanced.plaid_keys"), self._plaid_keys),
                (t("advanced.import"), self._import_upstream),
            ]
        return []

    # --- values ---------------------------------------------------------------------------
    def _read(self, s: Setting, ctrl: Any) -> Any:
        if s.type is bool:
            return bool(ctrl.GetValue())
        if s.key in model.CHOICES:
            return model.CHOICES[s.key][max(0, ctrl.GetSelection())]
        if s.type is int:
            return int(ctrl.GetValue())
        if s.key == "schedule.times":
            return model.parse_times(ctrl.GetValue()) or []
        if s.type is list:
            return [x.strip() for x in ctrl.GetValue().split(",") if x.strip()]
        if s.type is dict:
            return self.m.value(s.key)
        return str(ctrl.GetValue())

    def _show(self, s: Setting, ctrl: Any, value: Any) -> None:
        if s.type is bool:
            ctrl.SetValue(bool(value))
        elif s.key in model.CHOICES:
            choices = model.CHOICES[s.key]
            ctrl.SetSelection(choices.index(value) if value in choices else 0)
        elif s.type is int:
            ctrl.SetValue(int(value))
        elif s.key == "schedule.times":
            ctrl.ChangeValue(model.format_times(value))
        elif s.type is list:
            ctrl.ChangeValue(", ".join(value))
        elif s.type is str:
            ctrl.ChangeValue(str(value))

    def _changed(self, key: str) -> None:
        if self._loading:
            return
        s, ctrl = self.controls[key]
        value = self._read(s, ctrl)
        if (
            key == "ai.allow_other_devices"
            and value
            and not confirm(self, t("ai.other_devices_warning", cli=self.c.s.identity.exe_cli))
        ):
            ctrl.SetValue(False)
            return
        self.m.set(key, value)
        self.changed()

    def refresh(self) -> None:
        self._loading = True
        try:
            for s, ctrl in self.controls.values():
                self._show(s, ctrl, self.m.value(s.key))
        finally:
            self._loading = False

    def _restorer(self, group: Group) -> Callable[[Any], None]:
        return lambda _e: self._restore(group)

    def _browser(self, ctrl: Any) -> Callable[[Any], None]:
        return lambda _e: self._browse(ctrl)

    def _plaid_keys(self, _e: Any) -> None:
        run_dialog(PlaidKeysDialog(self, self.c.s))

    def _restore(self, group: Group) -> None:
        self.m.restore_defaults(group)
        self.refresh()
        self.changed()

    def _browse(self, ctrl: Any) -> None:
        dlg = wx.DirDialog(self, defaultPath=ctrl.GetValue() or str(Path.home()))
        try:
            if dlg.ShowModal() == wx.ID_OK:
                ctrl.SetValue(dlg.GetPath())
        finally:
            dlg.Destroy()

    # --- Page -----------------------------------------------------------------------------
    def is_dirty(self) -> bool:
        return self.m.dirty

    def apply(self) -> bool:
        result = self.m.apply()
        if not result.ok:
            show_message(self, UserMessage(result.problems[0], "", is_error=False))
            return False
        self._effects(result.effects)
        return True

    def _effects(self, effects: set[model.Effect]) -> None:
        s = self.c.s
        problems = model.apply_effects(
            effects, s.settings, scheduler=s.scheduler, worker_path=s.worker_path, startup=s.startup
        )
        for p in problems:
            show_message(self, UserMessage(p, "", "OPTIONS_APPLY"))
        self.c.refresh_status()

    def revert(self) -> None:
        self.m.revert()
        self.refresh()

    # --- export / import ----------------------------------------------------------------------
    def _export(self, _e: Any) -> None:
        dlg = wx.FileDialog(
            self, t("options.export"), wildcard="*.json", style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT
        )
        try:
            if dlg.ShowModal() != wx.ID_OK:
                return
            path = Path(dlg.GetPath())
        finally:
            dlg.Destroy()
        model.export_settings(self.c.s.settings, path)
        show_message(self, UserMessage(t("options.exported", path=str(path)), "", is_error=False))

    def _import(self, _e: Any) -> None:
        dlg = wx.FileDialog(
            self, t("options.import"), wildcard="*.json", style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST
        )
        try:
            if dlg.ShowModal() != wx.ID_OK:
                return
            path = Path(dlg.GetPath())
        finally:
            dlg.Destroy()
        try:
            skipped, effects = model.import_settings(self.c.s.settings, path)
        except model.ImportError_:
            show_message(self, UserMessage(t("options.import_failed"), "", is_error=False))
            return
        self.m.revert()
        self.refresh()
        self._effects(effects)
        text = (
            t("options.imported_skipped", keys=", ".join(skipped))
            if skipped
            else t("options.imported")
        )
        show_message(self, UserMessage(text, "", is_error=False))

    # --- backup and advanced --------------------------------------------------------------------
    def _backup_now(self, _e: Any) -> None:
        s = self.c.s
        if s.backup is None:
            show_message(self, UserMessage(t("backup.unavailable"), "", is_error=False))
            return
        folder = str(s.settings.get("backup.folder") or "")
        if not folder:
            show_message(self, UserMessage(t("backup.no_folder"), "", is_error=False))
            return
        try:
            with wx.BusyCursor():
                info = s.backup.back_up(Path(folder))
        except Exception as ex:
            log.error("backup failed: %s", type(ex).__name__)
            show_message(self, backup_error(ex, "backup.failed", "BACKUP"))
            return
        show_message(self, UserMessage(t("backup.done", path=str(info.path)), "", is_error=False))

    def _restore_backup(self, _e: Any) -> None:
        if self.c.busy():
            show_message(self, UserMessage(t("backup.restore.busy"), "", is_error=False))
            return
        if self.c.on_restore is not None and confirm(self, t("restore.restart")):
            self.c.on_restore()  # closes the data, restores, starts again

    def _ai_details(self, _e: Any) -> None:
        from tallyport.ui.wxui.ai import ConnectionDialog

        if self.c.ai is None or self.c.ai.url() is None:
            show_message(self, UserMessage(t("ai.http_off"), "", is_error=False))
            return
        run_dialog(ConnectionDialog(self, self.c.ai))

    def _ai_setup(self, _e: Any) -> None:
        from tallyport.ui.wxui.ai import SetupDialog

        run_dialog(SetupDialog(self, self.c.ai, self.c.s.identity))

    def _export_csv(self, _e: Any) -> None:
        from tallyport.ui.wxui.export import ExportDialog

        run_dialog(ExportDialog(self, self.c.s))

    def _passphrase(self, _e: Any) -> None:
        run_dialog(PassphraseDialog(self, self.c.s))

    def _open_data(self, _e: Any) -> None:
        folder = self.c.s.log_dir.parent
        if folder.is_dir():
            os.startfile(folder)  # noqa: S606 (Explorer on the app's own folder)

    def _rotate_key(self, _e: Any) -> None:
        if not self.c.busy() and confirm(self, t("advanced.rotate_key_confirm")):
            self.c.run_command([Command.ROTATE_KEY.value], self._command_done)

    def _command_done(self, result: Any) -> None:
        if result.ok and result.message_key:
            show_message(self, UserMessage(t(result.message_key), "", is_error=False))

    def _import_upstream(self, _e: Any) -> None:
        if self.c.busy():
            return
        ini = self._pick(t("advanced.import_ini"), "*.ini")
        db = self._pick(t("advanced.import_db"), "*.*") if ini else None
        if not ini or not db:
            return
        args = model.import_args(ini, db, secure_delete=confirm(self, t("advanced.import_delete")))

        def done(result: Any) -> None:
            msg = model.import_message(result, ini, db)
            if msg is not None:
                show_message(self, msg)

        self.c.run_command(args, done, quiet=True)

    def _pick(self, title: str, wildcard: str) -> str | None:
        dlg = wx.FileDialog(
            self, title, wildcard=wildcard, style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST
        )
        try:
            return str(dlg.GetPath()) if dlg.ShowModal() == wx.ID_OK else None
        finally:
            dlg.Destroy()
