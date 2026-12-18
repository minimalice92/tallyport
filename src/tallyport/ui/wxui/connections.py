# SPDX-License-Identifier: Apache-2.0
"""Connections tab widgets and the assign-accounts dialog (F1, F2, F12, F25)."""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable
from typing import Any

import wx
import wx.dataview as dv

from tallyport.contracts.worker import Command, Trigger
from tallyport.ui import connections as model
from tallyport.ui.connections import AccountNode, AssignModel, BankAction, BankNode, LinkFlow
from tallyport.ui.controller import TrayController
from tallyport.ui.errors import UserMessage
from tallyport.ui.glossary import t
from tallyport.ui.wxui.dialogs import confirm, show_message

log = logging.getLogger(__name__)
WX: Any = wx


class AssignDialog(wx.Dialog):  # pragma: no cover (needs a display)
    """Include, name and group for each account of one bank connection."""

    def __init__(self, parent: Any, m: AssignModel) -> None:
        super().__init__(
            parent,
            title=t("assign.title", bank=m.bank),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        self.m = m
        gap = self.FromDIP(8)
        root = wx.BoxSizer(wx.VERTICAL)
        intro = wx.StaticText(self, label=t("assign.intro"))
        intro.Wrap(self.FromDIP(520))
        root.Add(intro, 0, wx.ALL, gap)
        root.Add(wx.StaticText(self, label=t("assign.connection_name")), 0, wx.LEFT | wx.RIGHT, gap)
        self.conn_name = wx.TextCtrl(self, value=m.connection_name)
        root.Add(self.conn_name, 0, wx.EXPAND | wx.ALL, gap)
        grid = wx.FlexGridSizer(cols=4, vgap=gap // 2, hgap=gap)
        grid.AddGrowableCol(2, 1)
        grid.AddGrowableCol(3, 1)
        for key in ("assign.col_include", "assign.col_account", "assign.col_nickname"):
            grid.Add(wx.StaticText(self, label=t(key)))
        grid.Add(wx.StaticText(self, label=t("assign.col_group")))
        self.widgets: list[tuple[wx.CheckBox, wx.TextCtrl, wx.ComboBox]] = []
        for r in m.rows:
            inc = wx.CheckBox(self)
            inc.SetValue(r.included)
            label = r.plaid_name + (f" ••{r.mask}" if r.mask else "")
            nick = wx.TextCtrl(self, value=r.nickname)
            grp = wx.ComboBox(self, value=r.group, choices=m.groups)
            inc.SetName(label)  # screen readers read the account with its tick box
            grid.Add(inc, 0, wx.ALIGN_CENTER_VERTICAL)
            grid.Add(wx.StaticText(self, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
            grid.Add(nick, 1, wx.EXPAND)
            grid.Add(grp, 1, wx.EXPAND)
            self.widgets.append((inc, nick, grp))
        root.Add(grid, 1, wx.EXPAND | wx.ALL, gap)
        root.Add(self.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL, gap)
        self.FindWindow(wx.ID_OK).SetLabel(t("button.ok"))
        self.FindWindow(wx.ID_CANCEL).SetLabel(t("button.cancel"))
        self.Bind(wx.EVT_BUTTON, self._on_ok, id=wx.ID_OK)
        self.SetSizerAndFit(root)
        self.CentreOnParent()

    def _collect(self) -> None:
        self.m.connection_name = self.conn_name.GetValue()
        for row, (inc, nick, grp) in zip(self.m.rows, self.widgets, strict=True):
            row.included = inc.GetValue()
            row.nickname = nick.GetValue()
            row.group = grp.GetValue()

    def _on_ok(self, event: wx.CommandEvent) -> None:
        self._collect()
        problems = self.m.validate()
        if problems:
            show_message(self, UserMessage(problems[0], "", is_error=False))
            return
        event.Skip()


def ask_text(parent: Any, prompt: str, value: str = "") -> str | None:  # pragma: no cover
    dlg = wx.TextEntryDialog(parent, prompt, t("error.title"), value)
    try:
        return str(dlg.GetValue()) if dlg.ShowModal() == wx.ID_OK else None
    finally:
        dlg.Destroy()


def ask_group(parent: Any, groups: list[str], current: str) -> str | None:  # pragma: no cover
    dlg = wx.Dialog(parent, title=t("error.title"))
    box = wx.ComboBox(dlg, value=current, choices=groups)
    s = wx.BoxSizer(wx.VERTICAL)
    gap = dlg.FromDIP(8)
    s.Add(wx.StaticText(dlg, label=t("connections.group_prompt")), 0, wx.ALL, gap)
    s.Add(box, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, gap)
    s.Add(dlg.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL, gap)
    dlg.SetSizerAndFit(s)
    try:
        return str(box.GetValue()) if dlg.ShowModal() == wx.ID_OK else None
    finally:
        dlg.Destroy()


def ask_disconnect(parent: Any, bank: str) -> bool | None:  # pragma: no cover
    """None: cancelled; else whether to keep the data."""
    dlg = wx.RichMessageDialog(
        parent,
        model.disconnect_confirmation(bank),
        t("error.title"),
        wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
    )
    dlg.SetYesNoLabels(t("connections.disconnect"), t("button.cancel"))
    dlg.ShowCheckBox(t("connections.keep_data"), True)
    try:
        if dlg.ShowModal() != wx.ID_YES:
            return None
        return bool(dlg.IsCheckBoxChecked())
    finally:
        dlg.Destroy()


class MatchDialog(wx.Dialog):  # pragma: no cover (needs a display)
    """Confirm which new account carries on each old account's history (F38). OK only:
    the new connection already exists, so the replacement is always applied."""

    def __init__(self, parent: Any, m: model.ReplaceModel) -> None:
        super().__init__(parent, title=t("replace.title"), style=wx.CAPTION | wx.RESIZE_BORDER)
        self.m = m
        gap = self.FromDIP(8)
        root = wx.BoxSizer(wx.VERTICAL)
        intro = wx.StaticText(self, label=t("replace.intro"))
        intro.Wrap(self.FromDIP(480))
        root.Add(intro, 0, wx.ALL, gap)
        grid = wx.FlexGridSizer(cols=2, vgap=gap, hgap=gap)
        grid.AddGrowableCol(1, 1)
        grid.Add(wx.StaticText(self, label=t("replace.col_old")))
        grid.Add(wx.StaticText(self, label=t("replace.col_new")))
        self.choices: list[Any] = []
        for row in m.rows:
            grid.Add(wx.StaticText(self, label=row.old_label), 0, wx.ALIGN_CENTER_VERTICAL)
            choice = WX.Choice(self, choices=m.choice_labels())
            choice.SetSelection(m.selection(row))
            choice.SetName(row.old_label)
            grid.Add(choice, 1, wx.EXPAND)
            self.choices.append(choice)
        root.Add(grid, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, gap)
        ok = wx.Button(self, wx.ID_OK, t("button.ok"))
        ok.SetDefault()
        ok.Bind(wx.EVT_BUTTON, self._on_ok)
        root.Add(ok, 0, wx.ALIGN_RIGHT | wx.ALL, gap)
        self.SetEscapeId(wx.ID_NONE)
        self.SetSizerAndFit(root)
        self.CentreOnParent()

    def _on_ok(self, _e: wx.CommandEvent) -> None:
        for i, choice in enumerate(self.choices):
            self.m.choose(i, choice.GetSelection())
        problems = self.m.problems()
        if problems:
            show_message(self, UserMessage(problems[0], "", is_error=False))
            return
        self.EndModal(wx.ID_OK)


class ConnectionsPage(wx.Panel):  # pragma: no cover (needs a display)
    tab = "connections"

    def __init__(self, parent: Any, controller: TrayController, changed: Callable[[], None]):
        super().__init__(parent)
        self.c = controller
        self.nodes: list[BankNode] = []
        self.link = LinkFlow(
            self._start,
            self._sync,
            self.open_assign,
            controller.hold_syncs,
            controller.release_syncs,
        )
        self.replacing = model.ReplaceFlow(controller, self.open_matches)
        self._before_link: dict[str, list[Any]] = {}
        controller.on_job_done.append(self._job_done)
        gap = self.FromDIP(6)
        self.tree = dv.TreeListCtrl(self, style=dv.TL_SINGLE)
        self.tree.AppendColumn(t("connections.col_name"), width=self.FromDIP(300))
        self.tree.AppendColumn(t("connections.col_detail"), width=self.FromDIP(240))
        self.tree.Bind(dv.EVT_TREELIST_SELECTION_CHANGED, lambda _e: self._update_buttons())
        self.tree.Bind(dv.EVT_TREELIST_ITEM_CONTEXT_MENU, self._on_context_menu)
        self.empty = wx.StaticText(self, label=t("connections.empty"))
        self.buttons: dict[str, wx.Button] = {}
        self.handlers: dict[str, Callable[[Any], None]] = {}
        grid = wx.GridSizer(cols=4, vgap=gap, hgap=gap)
        for key, handler in (
            ("add", self._on_add),
            ("relogin", self._on_relogin),
            ("accounts", self._on_accounts),
            ("rename", self._on_rename),
            ("group", self._on_group),
            ("rename_group", self._on_rename_group),
            ("include", self._on_include),
            ("replace", self._on_replace),
            ("purge", self._on_purge),
            ("disconnect", self._on_disconnect),
        ):
            b = wx.Button(self, label=t(f"connections.{key}"))
            b.Bind(wx.EVT_BUTTON, handler)
            self.buttons[key] = b
            self.handlers[key] = handler
            grid.Add(b, 0, wx.EXPAND)
        root = wx.BoxSizer(wx.VERTICAL)
        root.Add(self.empty, 0, wx.ALL, gap)
        root.Add(self.tree, 1, wx.EXPAND | wx.ALL, gap)
        root.Add(grid, 0, wx.EXPAND | wx.ALL, gap)
        self.SetSizer(root)
        self.refresh()

    # --- data ---------------------------------------------------------------------------
    def refresh(self) -> None:
        try:
            accounts = self.c.s.data.accounts()
        except Exception:
            log.exception("could not read accounts")
            accounts = []
        busy = self.c.syncing or self.c.s.worker.running()
        self.nodes = model.tree(self.c.status, accounts, worker_busy=busy)
        self.tree.DeleteAllItems()
        root = self.tree.GetRootItem()
        for node in self.nodes:
            item = self.tree.AppendItem(root, node.label, data=node)
            self.tree.SetItemText(item, 1, node.health)
            for acc in node.accounts:
                child = self.tree.AppendItem(item, acc.label, data=acc)
                self.tree.SetItemText(child, 1, acc.detail)
            self.tree.Expand(item)
        self.empty.Show(not self.nodes)
        self._update_buttons()
        self.Layout()

    def _on_context_menu(self, event: Any) -> None:
        """Right-click a bank or an account: the buttons that apply to it, as a menu."""
        item = event.GetItem()
        if item.IsOk():
            self.tree.Select(item)
        self._update_buttons()
        menu = wx.Menu()
        for key in model.CONTEXT_ACTIONS:
            button = self.buttons[key]
            if button.IsEnabled():
                entry = menu.Append(wx.ID_ANY, button.GetLabel())
                self.Bind(wx.EVT_MENU, self.handlers[key], entry)
        if menu.GetMenuItemCount():
            self.PopupMenu(menu)
        menu.Destroy()

    def _selected(self) -> tuple[BankNode | None, AccountNode | None]:
        item = self.tree.GetSelection()
        if not item.IsOk():
            return None, None
        data = self.tree.GetItemData(item)
        if isinstance(data, AccountNode):
            bank = next(
                (n for n in self.nodes if n.bank.connection_id == data.account.connection_id),
                None,
            )
            return bank, data
        return (data if isinstance(data, BankNode) else None), None

    def _update_buttons(self) -> None:
        bank, acc = self._selected()
        acts = bank.actions if bank else frozenset()
        busy = self.c.syncing or self.c.s.worker.running()
        self.buttons["add"].Enable(not busy)
        self.buttons["relogin"].Enable(BankAction.RELOGIN in acts)
        self.buttons["accounts"].Enable(BankAction.ACCOUNTS in acts)
        self.buttons["rename"].Enable(bank is not None)
        self.buttons["group"].Enable(bank is not None)
        self.buttons["rename_group"].Enable(acc is not None and bool(acc.account.group))
        self.buttons["include"].Enable(acc is not None)
        if acc is not None:
            key = "connections.exclude" if acc.account.included else "connections.include"
            self.buttons["include"].SetLabel(t(key))
        self.buttons["purge"].Enable(acc is not None and model.can_purge(acc.account) and not busy)
        self.buttons["replace"].Enable(BankAction.REPLACE in acts and not busy)
        self.buttons["disconnect"].Enable(BankAction.DISCONNECT in acts)

    # --- worker-backed actions -----------------------------------------------------------
    def _start(self, args: list[str], on_done: Callable[[object], None]) -> bool:
        return self.c.run_command(args, on_done)

    def _sync(self, trigger: Trigger) -> bool:
        return self.c.sync_now(trigger=trigger)

    def _job_done(self, result: Any) -> None:
        if self.IsShownOnScreen():
            self.refresh()

    def start_add(self) -> None:
        """Add a bank, as the button does (the wizard's last step)."""
        self._on_add(None)

    def _on_add(self, _e: Any) -> None:
        if self.c.busy():
            return
        b = model.budget(self.c.status, self.c.s.limits)
        if b.exhausted:
            show_message(self, UserMessage(t("connections.budget_none"), "", is_error=False))
            return
        if confirm(self, model.add_bank_confirmation(b)) and self.link.begin():
            show_message(self, UserMessage(t("connections.waiting_link"), "", is_error=False))

    def _on_replace(self, _e: wx.CommandEvent) -> None:
        bank, _ = self._selected()
        if bank is None or self.c.busy():
            return
        b = model.budget(self.c.status, self.c.s.limits)
        if b.exhausted:
            show_message(self, UserMessage(t("connections.budget_none"), "", is_error=False))
            return
        text = model.add_bank_confirmation(b, replacing=bank.bank.name)
        if confirm(self, text) and self.replacing.begin(bank.bank.connection_id):
            show_message(self, UserMessage(t("connections.waiting_link"), "", is_error=False))

    def open_matches(self, m: model.ReplaceModel) -> None:
        dlg = MatchDialog(self.GetTopLevelParent(), m)
        try:
            dlg.ShowModal()
        finally:
            dlg.Destroy()
        self.replacing.apply(m, self._replaced)

    def _replaced(self, result: Any) -> None:
        if result.ok:
            self.c.sync_now(trigger=Trigger.LINK)

    def _on_relogin(self, _e: wx.CommandEvent) -> None:
        bank, _ = self._selected()
        if bank is not None:
            self.c.relogin(bank.bank.connection_id)

    def _on_accounts(self, _e: wx.CommandEvent) -> None:
        bank, _ = self._selected()
        if bank is None or self.c.busy():
            return
        item_id = bank.bank.connection_id

        try:  # update-accounts may de-select some at the bank: compare afterwards
            self._before_link[item_id] = self.c.s.data.accounts(item_id)
        except Exception:
            log.exception("could not read accounts")
        self.link.begin(Command.UPDATE_ACCOUNTS, ["--item", item_id])

    def _on_disconnect(self, _e: wx.CommandEvent) -> None:
        bank, _ = self._selected()
        if bank is None or self.c.busy():
            return
        keep = ask_disconnect(self, bank.bank.name)
        if keep is not None:
            self.c.run_command(model.remove_args(bank.bank.connection_id, keep_data=keep))

    # --- user-data edits (apply at once) -----------------------------------------------------
    def _write(self, fn: Callable[[], None]) -> None:
        try:
            fn()
        except KeyError, ValueError:
            log.exception("user data edit refused")
        self.c.refresh_status()
        self.refresh()

    def _on_rename(self, _e: wx.CommandEvent) -> None:
        bank, acc = self._selected()
        if acc is not None:
            name = ask_text(self, t("connections.rename_account_prompt"), acc.account.nickname)
            if name and name.strip():
                key = acc.account.account_key
                self._write(lambda: self.c.s.user_data.set_account_fields(key, nickname=name))
        elif bank is not None:
            current = bank.bank.name if bank.bank.name != bank.bank.bank else ""
            name = ask_text(self, t("connections.rename_prompt"), current)
            if name is not None:
                cid = bank.bank.connection_id
                self._write(
                    lambda: self.c.s.user_data.set_connection_nickname(cid, name.strip() or None)
                )

    def _on_group(self, _e: wx.CommandEvent) -> None:
        bank, acc = self._selected()
        if bank is None:
            return
        targets = [acc.account] if acc else [a.account for a in bank.accounts]
        current = targets[0].group or "" if targets else ""
        group = ask_group(self, self.c.s.data.groups(), current)
        if group and group.strip():
            keys = [a.account_key for a in targets]
            self._write(lambda: model.set_group(self.c.s.user_data, keys, group))

    def _on_rename_group(self, _e: wx.CommandEvent) -> None:
        _, acc = self._selected()
        if acc is None or not acc.account.group:
            return
        old = acc.account.group
        new = ask_text(self, t("connections.rename_group_prompt", group=old), old)
        if new:
            self._write(lambda: self._rename_group(old, new))

    def _rename_group(self, old: str, new: str) -> None:
        model.rename_group(self.c.s.user_data, old, new)

    def _toggle(self, account: Any) -> None:
        model.toggle_included(self.c.s.user_data, account)

    def _on_include(self, _e: wx.CommandEvent) -> None:
        _, acc = self._selected()
        if acc is not None:
            account = acc.account
            self._write(lambda: self._toggle(account))
            if account.included:  # just excluded: its history can go too
                self.offer_purge([dataclasses.replace(account, included=False)])

    def _on_purge(self, _e: wx.CommandEvent) -> None:
        _, acc = self._selected()
        if acc is not None and model.can_purge(acc.account):
            self.offer_purge([acc.account])

    def offer_purge(self, accounts: list[Any]) -> None:
        """One confirm per account, No by default: deleting history is permanent. The
        confirmed ones run one after another (one worker command at a time)."""
        keys = [
            a.account_key
            for a in accounts
            if confirm(self, model.purge_confirmation(a), default_no=True)
        ]
        self._purge_next(keys)

    def _purge_next(self, keys: list[str]) -> None:
        if not keys:
            return
        key, rest = keys[0], keys[1:]

        def done(result: Any) -> None:
            if result.ok:
                show_message(self, UserMessage(t("worker.account_purged"), "", is_error=False))
                self._purge_next(rest)

        self.c.run_command(model.purge_args(key), done)

    def open_assign(self, item_id: str) -> None:
        before = self._before_link.pop(item_id, None)
        self._assign(item_id)
        if before is None:
            return  # a new link: nothing stored yet, nothing to delete
        try:
            after = self.c.s.data.accounts(item_id)
        except Exception:
            log.exception("could not read accounts")
            return
        excluded = model.newly_excluded(before, after)
        if excluded:
            self.offer_purge(excluded)

    def _assign(self, item_id: str) -> None:
        bank = self.c.status.bank(item_id)
        if bank is None:
            self.c.refresh_status()
            bank = self.c.status.bank(item_id)
        if bank is None:
            return
        top = self.GetTopLevelParent()
        if hasattr(top, "show_tab"):
            top.show_tab(self.tab)
        m = AssignModel.build(bank, self.c.s.data.accounts(item_id), self.c.s.data.groups())
        dlg = AssignDialog(top, m)
        try:
            if dlg.ShowModal() == wx.ID_OK:
                self._write(lambda: m.save(self.c.s.user_data))
        finally:
            dlg.Destroy()

    # --- Page --------------------------------------------------------------------------------
    def is_dirty(self) -> bool:
        return False

    def apply(self) -> bool:
        return True

    def revert(self) -> None:
        pass
