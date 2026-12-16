# SPDX-License-Identifier: Apache-2.0
"""Connections tab (F1, F2, F12, F25): banks and their accounts, adding a bank with the
connection-budget warning, re-login, add or remove accounts, rename, change group,
include or exclude, and disconnect.

Plaid work goes to the worker (rule 5); the tray writes only nicknames, groups and
inclusion through UserDataStore. Adding a bank is never retried automatically: one
click, one Link session, at most one new bank connection (rule 3).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum

from tallyport.contracts.provider import Limits
from tallyport.contracts.storage import UserDataStore
from tallyport.contracts.worker import Command, ExitCode, Trigger
from tallyport.ui.data import AccountRow, BankRow, StatusSnapshot
from tallyport.ui.glossary import t
from tallyport.ui.services import GroupEditor

log = logging.getLogger(__name__)

MAX_NAME = 60


class BankAction(StrEnum):
    RELOGIN = "relogin"
    ACCOUNTS = "update_accounts"
    RENAME = "rename"
    REPLACE = "replace"
    DISCONNECT = "disconnect"


@dataclass(frozen=True)
class AccountNode:
    account: AccountRow
    label: str  # "Everyday checking ••0000"
    detail: str  # "Personal · included" / "excluded" / "closed"


@dataclass(frozen=True)
class BankNode:
    bank: BankRow
    label: str
    health: str
    accounts: tuple[AccountNode, ...]
    actions: frozenset[BankAction]


def account_label(a: AccountRow) -> str:
    mask = f" ••{a.mask}" if a.mask else ""
    return f"{a.nickname}{mask}"


def account_detail(a: AccountRow) -> str:
    parts = [a.group or t("connections.no_group")]
    if a.closed:
        parts.append(t("connections.closed"))
    parts.append(t("connections.included") if a.included else t("connections.excluded"))
    return " · ".join(parts)


def bank_actions(b: BankRow, *, worker_busy: bool) -> frozenset[BankAction]:
    if worker_busy or not b.active:
        return frozenset({BankAction.RENAME}) if b.active else frozenset()
    acts = {BankAction.RENAME, BankAction.DISCONNECT, BankAction.REPLACE}
    if b.health != "disconnected":
        acts |= {BankAction.RELOGIN, BankAction.ACCOUNTS}
    return frozenset(acts)


def tree(
    status: StatusSnapshot, accounts: Sequence[AccountRow], *, worker_busy: bool = False
) -> list[BankNode]:
    by_bank: dict[str, list[AccountRow]] = {}
    for a in accounts:
        by_bank.setdefault(a.connection_id, []).append(a)
    nodes = []
    for b in status.active_banks:
        label = b.name if b.name == b.bank else f"{b.name} ({b.bank})"
        nodes.append(
            BankNode(
                bank=b,
                label=label,
                health=t(f"health.{b.health}") if b.health else "",
                accounts=tuple(
                    AccountNode(a, account_label(a), account_detail(a))
                    for a in by_bank.get(b.connection_id, [])
                ),
                actions=bank_actions(b, worker_busy=worker_busy),
            )
        )
    return nodes


# --- adding a bank: the connection budget (rule 3, plan: Item budget) ---------------------
@dataclass(frozen=True)
class Budget:
    used: int
    limit: int | None
    warn_when_remaining: int

    @property
    def left(self) -> int | None:
        return None if self.limit is None else max(0, self.limit - self.used)

    @property
    def exhausted(self) -> bool:
        return self.left == 0


def budget(status: StatusSnapshot, limits: Limits) -> Budget:
    return Budget(
        status.overall.connections_used, limits.max_connections, limits.warn_when_remaining
    )


def add_bank_confirmation(b: Budget, *, replacing: str | None = None) -> str:
    """The confirm text before every new link: says it uses a connection for good."""
    head = (
        t("connections.replace_confirm", bank=replacing)
        if replacing
        else t("connections.add_confirm")
    )
    if b.left is None:
        return head
    lines = [head, t("connections.budget", used=b.used, limit=b.limit, left=b.left)]
    if b.left <= b.warn_when_remaining:
        lines.append(t("connections.budget_low"))
    lines.append(t("connections.phone_step"))
    return "\n\n".join(lines)


def disconnect_confirmation(bank: str) -> str:
    return t("connections.disconnect_confirm", bank=bank)


def remove_args(item_id: str, *, keep_data: bool) -> list[str]:
    args = [Command.REMOVE.value, "--item", item_id]
    if keep_data:
        args.append("--keep-data")
    return args


# --- assign accounts after linking (F12) and editing later --------------------------------
@dataclass
class AssignRow:
    account_key: str
    plaid_name: str
    mask: str | None
    nickname: str
    group: str
    included: bool
    original: AccountRow | None = None


@dataclass
class AssignModel:
    """The assign-accounts dialog: include, nickname and group per account, plus the
    connection's own name. `changes()` lists only what the user changed."""

    item_id: str
    bank: str
    connection_name: str
    rows: list[AssignRow]
    groups: list[str]
    _original_name: str = field(default="", repr=False)

    @classmethod
    def build(
        cls, bank: BankRow, accounts: Sequence[AccountRow], groups: Sequence[str]
    ) -> AssignModel:
        rows = [
            AssignRow(
                a.account_key,
                a.plaid_name,
                a.mask,
                a.nickname,
                a.group or (groups[0] if groups else ""),
                a.included,
                a,
            )
            for a in accounts
            if not a.closed
        ]
        name = bank.name if bank.name != bank.bank else ""
        return cls(bank.connection_id, bank.bank, name, rows, list(groups), name)

    def validate(self) -> list[str]:
        """Glossary-rendered problems; empty when OK may close the dialog."""
        problems = []
        for r in self.rows:
            if not r.nickname.strip():
                problems.append(t("assign.need_nickname", account=r.plaid_name))
            if not r.group.strip():
                problems.append(t("assign.need_group", account=r.plaid_name))
            if len(r.nickname) > MAX_NAME or len(r.group) > MAX_NAME:
                problems.append(t("assign.too_long", limit=MAX_NAME))
        if len(self.connection_name) > MAX_NAME:
            problems.append(t("assign.too_long", limit=MAX_NAME))
        if self.rows and not any(r.included for r in self.rows):
            problems.append(t("assign.none_included"))
        return problems

    def changes(self) -> list[tuple[str, dict[str, object]]]:
        out: list[tuple[str, dict[str, object]]] = []
        for r in self.rows:
            o = r.original
            kw: dict[str, object] = {}
            if o is None or r.nickname.strip() != o.nickname:
                kw["nickname"] = r.nickname.strip()
            if o is None or r.group.strip() != (o.group or ""):
                kw["group"] = r.group.strip()
            if o is None or r.included != o.included:
                kw["included"] = r.included
            if kw:
                out.append((r.account_key, kw))
        return out

    def name_changed(self) -> bool:
        return self.connection_name.strip() != self._original_name

    def save(self, store: UserDataStore) -> None:
        if self.name_changed():
            store.set_connection_nickname(self.item_id, self.connection_name.strip() or None)
        for key, kw in self.changes():
            store.set_account_fields(
                key,
                nickname=kw.get("nickname"),  # type: ignore[arg-type]
                group=kw.get("group"),  # type: ignore[arg-type]
                included=kw.get("included"),  # type: ignore[arg-type]
            )


def set_group(store: UserDataStore, account_keys: Sequence[str], group: str) -> None:
    name = group.strip()
    if not name:
        raise ValueError("empty group")  # glossary: ok (not shown)
    for key in account_keys:
        store.set_account_fields(key, group=name)


def rename_group(store: object, old: str, new: str) -> bool:
    """Renames a group for every account in it, when the store supports it (lane A)."""
    if not isinstance(store, GroupEditor) or not new.strip() or new.strip() == old:
        return False
    store.rename_group(old, new.strip())
    return True


def toggle_included(store: UserDataStore, account: AccountRow) -> AccountRow:
    store.set_account_fields(account.account_key, included=not account.included)
    return replace(account, included=not account.included)


# --- the add-a-bank flow ------------------------------------------------------------------
class LinkFlow:
    """Link (worker `link`), then the first sync, then the assign-accounts dialog.

    Accounts exist in the database only once the worker has fetched them, so the
    dialog opens after the first sync of the new bank connection (trigger `link`)."""

    def __init__(
        self,
        start: Callable[[list[str], Callable[[object], None]], bool],
        sync: Callable[[Trigger], bool],
        open_assign: Callable[[str], None],
    ) -> None:
        self._start = start
        self._sync = sync
        self._open_assign = open_assign
        self.pending_item: str | None = None

    def begin(self, command: Command = Command.LINK, extra: Sequence[str] = ()) -> bool:
        return self._start([command.value, *extra], self._linked)

    def _linked(self, result: object) -> None:
        code = getattr(result, "exit_code", None)
        status = getattr(result, "status", None)
        item_id = getattr(status, "item_id", None) if status is not None else None
        if code != ExitCode.OK or not item_id:
            return
        self.pending_item = item_id
        log.info("new bank connection linked; starting its first sync")
        if not self._sync(Trigger.LINK):
            self._open_assign(item_id)
            self.pending_item = None

    def sync_finished(self) -> None:
        """Called when a sync ends; opens the dialog for a bank linked just before."""
        if self.pending_item is not None:
            item, self.pending_item = self.pending_item, None
            self._open_assign(item)
