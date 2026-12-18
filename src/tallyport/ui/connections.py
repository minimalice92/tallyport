# SPDX-License-Identifier: Apache-2.0
"""Connections tab (F1, F2, F12, F25): banks and their accounts, adding a bank with the
connection-budget warning, re-login, add or remove accounts, rename, change group,
include or exclude, and disconnect.

Plaid work goes to the worker (rule 5); the tray writes only nicknames, groups and
inclusion through UserDataStore. Adding a bank is never retried automatically: one
click, one Link session, at most one new bank connection (rule 3).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from tallyport.contracts.provider import Limits
from tallyport.contracts.storage import UserDataStore
from tallyport.contracts.worker import AccountMatch, Command, ExitCode, Trigger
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


def mask_label(name: str, mask: str | None) -> str:
    return f"{name} ••{mask}" if mask else name


def account_label(a: AccountRow) -> str:
    return mask_label(a.nickname, a.mask)


def account_detail(a: AccountRow) -> str:
    parts = [a.group or t("connections.no_group")]
    if a.closed:
        parts.append(t("connections.closed"))
    parts.append(t("connections.included") if a.included else t("connections.excluded"))
    return " · ".join(parts)


# The right-click menu on a bank or account: every button but Add a bank, in order.
CONTEXT_ACTIONS: Final = (
    "relogin",
    "accounts",
    "rename",
    "group",
    "rename_group",
    "include",
    "replace",
    "purge",
    "disconnect",
)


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


# --- deleting an excluded account's history (purge-account) ------------------------------
def purge_args(account_key: str) -> list[str]:
    return [Command.PURGE_ACCOUNT.value, "--account-key", account_key]


def can_purge(account: AccountRow) -> bool:
    """Only an excluded account's history can be deleted (the worker refuses others)."""
    return not account.included


def purge_confirmation(account: AccountRow) -> str:
    return t("connections.purge_confirm", account=account_label(account))


def newly_excluded(before: Sequence[AccountRow], after: Sequence[AccountRow]) -> list[AccountRow]:
    """Accounts excluded by the last step (update-accounts de-selected them at the bank,
    or the user excluded them in the dialog): the ones to offer a purge for."""
    was_included = {a.account_key for a in before if a.included}
    return [a for a in after if not a.included and a.account_key in was_included]


# --- the add-a-bank flow ------------------------------------------------------------------
class LinkFlow:
    """Link (worker `link` or `update-accounts`), then the assign-accounts dialog, then
    the first sync (F12).

    The link records the connection's accounts but syncs no transactions. The dialog
    opens from v_accounts straight away, with every sync held (the tray's own and,
    through the sync mutex, scheduled ones), so an account excluded there is never
    written. OK or Cancel, the sync starts after it closes."""

    def __init__(
        self,
        start: Callable[[list[str], Callable[[object], None]], bool],
        sync: Callable[[Trigger], bool],
        open_assign: Callable[[str], None],
        hold: Callable[[], object] = lambda: None,
        release: Callable[[], None] = lambda: None,
    ) -> None:
        self._start = start
        self._sync = sync
        self._open_assign = open_assign
        self._hold = hold
        self._release = release

    def begin(self, command: Command = Command.LINK, extra: Sequence[str] = ()) -> bool:
        return self._start([command.value, *extra], self._linked)

    def _linked(self, result: object) -> None:
        code = getattr(result, "exit_code", None)
        status = getattr(result, "status", None)
        item_id = getattr(status, "item_id", None) if status is not None else None
        if code != ExitCode.OK or not item_id:
            return
        self.after_link(item_id)

    def after_link(self, item_id: str) -> None:
        self._hold()
        try:
            self._open_assign(item_id)
        except Exception:
            log.exception("assign-accounts dialog failed")
        finally:
            self._release()
        log.info("accounts chosen; starting the first sync of the bank connection")
        self._sync(Trigger.LINK)


# --- Replace a connection (F38) --------------------------------------------------------------
def replace_args(old_item: str) -> list[str]:
    return [Command.REPLACE.value, "--old-item", old_item]


def replace_apply_args(old_item: str, new_item: str, matches_file: Path) -> list[str]:
    return [
        Command.REPLACE_APPLY.value,
        "--old-item",
        old_item,
        "--new-item",
        new_item,
        "--matches-file",
        str(matches_file),
    ]


@dataclass
class MatchRow:
    old_account_key: str
    old_label: str
    new_account_id: str | None  # None: no match (history stays on the old connection)
    score: int = 0


@dataclass
class ReplaceModel:
    """The match-confirm dialog: each old account keeps its history by taking over a
    new account (its account_key moves), or is left on the archived old connection."""

    old_item: str
    new_item: str
    rows: list[MatchRow]
    choices: list[tuple[str, str]]  # (new_account_id, label) offered in every row

    @classmethod
    def build(
        cls,
        old_item: str,
        new_item: str,
        old_accounts: Sequence[AccountRow],
        matches: Sequence[AccountMatch],
    ) -> ReplaceModel:
        by_key = {m.old_account_key: m for m in matches}
        choices: dict[str, str] = {}
        for m in matches:
            if m.new_account_id and m.new_account_id not in choices:
                choices[m.new_account_id] = mask_label(m.new_name or "", m.new_mask)
        rows = []
        for a in old_accounts:
            found = by_key.get(a.account_key)
            rows.append(
                MatchRow(
                    a.account_key,
                    account_label(a),
                    found.new_account_id if found else None,
                    found.score if found else 0,
                )
            )
        return cls(old_item, new_item, rows, list(choices.items()))

    def choice_labels(self) -> list[str]:
        return [t("replace.no_match"), *(label for _id, label in self.choices)]

    def selection(self, row: MatchRow) -> int:
        ids = [cid for cid, _l in self.choices]
        return ids.index(row.new_account_id) + 1 if row.new_account_id in ids else 0

    def choose(self, index: int, selection: int) -> None:
        self.rows[index].new_account_id = (
            self.choices[selection - 1][0] if 0 < selection <= len(self.choices) else None
        )

    def problems(self) -> list[str]:
        taken: dict[str, str] = {}
        out = []
        for r in self.rows:
            if r.new_account_id is None:
                continue
            if r.new_account_id in taken:
                out.append(
                    t("replace.taken_twice", account=r.old_label, other=taken[r.new_account_id])
                )
            taken[r.new_account_id] = r.old_label
        return out

    def matches(self) -> list[AccountMatch]:
        return [AccountMatch(r.old_account_key, r.new_account_id, score=r.score) for r in self.rows]

    def write(self, path: Path) -> Path:
        """The matches file for replace-apply: names and IDs only, deleted after use."""
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"matches": [asdict(m) for m in self.matches()]}
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path


class ReplaceFlow:
    """Replace a connection: link again at the same bank (worker `replace`, which uses
    one connection and exchanges the token at once), confirm the account matches, then
    `replace-apply`. The new connection exists after phase 1, so the dialog has no
    Cancel: leaving every row on "no match" keeps all history on the old one."""

    def __init__(
        self,
        controller: Any,
        open_matches: Callable[[ReplaceModel], None],
    ) -> None:
        self.c = controller
        self._open = open_matches
        self.old_accounts: list[AccountRow] = []

    def begin(self, old_item: str) -> bool:
        try:
            self.old_accounts = self.c.s.data.accounts(old_item)
        except Exception:
            log.exception("could not read the old accounts")
            self.old_accounts = []
        return bool(self.c.run_command(replace_args(old_item), lambda r: self._linked(old_item, r)))

    def _linked(self, old_item: str, result: Any) -> None:
        status = getattr(result, "status", None)
        new_item = getattr(status, "item_id", None) if status is not None else None
        if getattr(result, "exit_code", None) != ExitCode.OK or not new_item:
            return
        matches = list(getattr(status, "account_matches", []) or [])
        self._open(ReplaceModel.build(old_item, new_item, self.old_accounts, matches))

    def apply(self, m: ReplaceModel, on_done: Callable[[Any], None] | None = None) -> bool:
        path = m.write(self.c.s.worker.new_file("matches"))
        args = replace_apply_args(m.old_item, m.new_item, path)
        return bool(self.c.run_command(args, on_done, extra_files=[path]))
