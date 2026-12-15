# SPDX-License-Identifier: Apache-2.0
"""What the tray reads from the database.

Bank and account data come from the public views (`v_status`, `v_accounts`). The
Activity tab's sync log and notices come from the operational tables that hold
them (`sync_runs`, `sync_run_items`, `notices`), and group names from the user table
`account_groups`; the tray reads them and never writes Plaid data (rule 5).
Every query here is read-only.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Protocol

from tallyport.ui.formatting import parse_utc

log = logging.getLogger(__name__)


class Conn(Protocol):
    def execute(self, sql: str, parameters: Any = ..., /) -> Any: ...


@dataclass(frozen=True)
class BankRow:
    connection_id: str
    bank: str  # Plaid's institution name
    name: str  # the user's name for the connection, else the bank's name
    health: str
    error_code: str | None
    data_as_of: dt.datetime | None
    consent_expires_at: dt.datetime | None
    history_complete: bool
    needs_action: bool

    @property
    def active(self) -> bool:
        return self.health not in ("archived", "removed")


@dataclass(frozen=True)
class Overall:
    health: str = "ok"
    data_as_of: dt.datetime | None = None
    needs_action: bool = False
    connections_used: int = 0
    history_complete: bool = True


@dataclass(frozen=True)
class StatusSnapshot:
    overall: Overall = field(default_factory=Overall)
    banks: tuple[BankRow, ...] = ()

    @property
    def active_banks(self) -> list[BankRow]:
        return [b for b in self.banks if b.active]

    def bank(self, connection_id: str) -> BankRow | None:
        return next((b for b in self.banks if b.connection_id == connection_id), None)


@dataclass(frozen=True)
class AccountRow:
    account_key: str
    nickname: str
    plaid_name: str
    group: str | None
    connection_id: str
    bank: str
    type: str
    subtype: str | None
    mask: str | None
    included: bool
    closed: bool


@dataclass(frozen=True)
class RunRow:
    run_id: int
    trigger: str
    started_at: dt.datetime | None
    finished_at: dt.datetime | None
    result: str
    error_summary: str | None
    refresh: bool


@dataclass(frozen=True)
class RunItemRow:
    run_id: int
    connection_id: str
    result: str
    added: int
    modified: int
    removed: int
    error_code: str | None
    request_id: str | None


@dataclass(frozen=True)
class NoticeRow:
    notice_id: int
    created_at: dt.datetime | None
    kind: str
    connection_id: str | None
    account_key: str | None
    message_key: str
    args: dict[str, str]
    read: bool


# SQL text, not user-visible (rule 22's check reads any spaced string as words).
Q_STATUS: Final = (
    "SELECT scope, connection_id, bank, connection_name, health, error_code,"  # glossary: ok
    " data_as_of, consent_expires_at, history_complete, needs_action,"
    " connections_used FROM v_status ORDER BY scope, connection_name"
)
Q_ACCOUNTS: Final = (
    "SELECT account_key, account_nickname, plaid_name, account_group,"  # glossary: ok
    " connection_id, bank, type, subtype, mask, included, closed_at FROM v_accounts"
)
Q_ACCOUNTS_ORDER: Final = " ORDER BY bank, account_nickname"  # glossary: ok
Q_ACCOUNTS_ONE: Final = " WHERE connection_id = ?"  # glossary: ok
Q_GROUPS: Final = "SELECT name FROM account_groups ORDER BY sort_order"  # glossary: ok
Q_RUNS: Final = (
    "SELECT run_id, trigger, started_at, finished_at, result, error_summary,"  # glossary: ok
    " refresh FROM sync_runs WHERE trigger NOT IN ('fixture', 'migration')"
    " ORDER BY run_id DESC LIMIT ?"
)
Q_RUN_ITEMS: Final = (
    "SELECT run_id, item_id, result, added, modified, removed, error_code,"  # glossary: ok
    " request_id FROM sync_run_items WHERE run_id IN ({marks}) ORDER BY run_id DESC, item_id"
)
Q_NOTICES: Final = (
    "SELECT notice_id, created_at, kind, item_id, account_key, message_key,"  # glossary: ok
    " args_json, read_at FROM notices WHERE notice_id > ? ORDER BY notice_id DESC LIMIT ?"
)
Q_MAX_NOTICE: Final = "SELECT COALESCE(MAX(notice_id), 0) FROM notices"  # glossary: ok
Q_ADDED_SINCE: Final = (
    "SELECT COALESCE(SUM(i.added), 0) FROM sync_run_items i"  # glossary: ok
    " JOIN sync_runs r ON r.run_id = i.run_id WHERE r.started_at >= ?"
)
Q_DRIFT: Final = "SELECT MIN(first_seen_at) FROM schema_drift"  # glossary: ok
Q_EVER_LINKED: Final = "SELECT COUNT(DISTINCT connection_id) FROM v_status"  # glossary: ok


def _b(v: Any) -> bool:
    return bool(v) and v != "0"


class TrayData:
    """Read-only queries for the tray and the window, over any DB-API connection."""

    def __init__(self, conn: Conn) -> None:
        self.conn = conn

    def _rows(self, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        return [tuple(r) for r in self.conn.execute(sql, tuple(params)).fetchall()]

    def status(self) -> StatusSnapshot:
        rows = self._rows(Q_STATUS)
        overall = Overall()
        banks: list[BankRow] = []
        for scope, cid, bank, name, health, code, as_of, consent, hist, needs, used in rows:
            if scope == "overall":
                overall = Overall(
                    health=str(health or "ok"),
                    data_as_of=parse_utc(as_of),
                    needs_action=_b(needs),
                    connections_used=int(used or 0),
                    history_complete=_b(hist),
                )
            else:
                banks.append(
                    BankRow(
                        connection_id=str(cid),
                        bank=str(bank or ""),
                        name=str(name or bank or ""),
                        health=str(health or "ok"),
                        error_code=code,
                        data_as_of=parse_utc(as_of),
                        consent_expires_at=parse_utc(consent),
                        history_complete=_b(hist),
                        needs_action=_b(needs),
                    )
                )
        return StatusSnapshot(overall, tuple(banks))

    def connections_ever_linked(self) -> int:
        """Every connection in this database, archived and removed ones included: each
        used a slot for good (rule 3). v_status counts only Production ones."""
        return int(self._rows(Q_EVER_LINKED)[0][0] or 0)

    def accounts(self, connection_id: str | None = None) -> list[AccountRow]:
        sql = Q_ACCOUNTS
        params: tuple[Any, ...] = ()
        if connection_id is not None:
            sql += Q_ACCOUNTS_ONE
            params = (connection_id,)
        sql += Q_ACCOUNTS_ORDER
        return [
            AccountRow(
                account_key=str(r[0]),
                nickname=str(r[1] or r[2] or ""),
                plaid_name=str(r[2] or ""),
                group=r[3],
                connection_id=str(r[4]),
                bank=str(r[5] or ""),
                type=str(r[6] or "other"),
                subtype=r[7],
                mask=r[8],
                included=_b(r[9]),
                closed=r[10] is not None,
            )
            for r in self._rows(sql, params)
        ]

    def groups(self) -> list[str]:
        return [str(r[0]) for r in self._rows(Q_GROUPS)]

    def runs(self, limit: int = 200) -> list[RunRow]:
        return [
            RunRow(
                run_id=int(r[0]),
                trigger=str(r[1]),
                started_at=parse_utc(r[2]),
                finished_at=parse_utc(r[3]),
                result=str(r[4]),
                error_summary=r[5],
                refresh=_b(r[6]),
            )
            for r in self._rows(
                Q_RUNS,
                (limit,),
            )
        ]

    def last_run(self) -> RunRow | None:
        runs = self.runs(1)
        return runs[0] if runs else None

    def run_items(self, run_ids: Sequence[int]) -> list[RunItemRow]:
        if not run_ids:
            return []
        marks = ",".join("?" * len(run_ids))
        return [
            RunItemRow(
                run_id=int(r[0]),
                connection_id=str(r[1]),
                result=str(r[2]),
                added=int(r[3] or 0),
                modified=int(r[4] or 0),
                removed=int(r[5] or 0),
                error_code=r[6],
                request_id=r[7],
            )
            for r in self._rows(
                Q_RUN_ITEMS.format(marks=marks),
                run_ids,
            )
        ]

    def notices(self, limit: int = 200, after_id: int = 0) -> list[NoticeRow]:
        out = []
        for r in self._rows(
            Q_NOTICES,
            (after_id, limit),
        ):
            try:
                raw = json.loads(r[6]) if r[6] else {}
                args = {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
            except ValueError:
                args = {}
            out.append(
                NoticeRow(
                    notice_id=int(r[0]),
                    created_at=parse_utc(r[1]),
                    kind=str(r[2]),
                    connection_id=r[3],
                    account_key=r[4],
                    message_key=str(r[5]),
                    args=args,
                    read=r[7] is not None,
                )
            )
        return out

    def max_notice_id(self) -> int:
        return int(self._rows(Q_MAX_NOTICE)[0][0])

    def new_transactions_since(self, since: dt.datetime) -> int:
        """Count only (weekly summary): never amounts."""
        stamp = since.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return int(
            self._rows(
                Q_ADDED_SINCE,
                (stamp,),
            )[0][0]
        )

    def drift_first_seen(self) -> dt.datetime | None:
        """When Plaid first sent a field the app doesn't know (Activity: "Plaid added new
        data fields"); the field names stay in diagnostics, never values."""
        return parse_utc(self._rows(Q_DRIFT)[0][0])
