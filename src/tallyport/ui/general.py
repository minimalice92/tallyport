# SPDX-License-Identifier: Apache-2.0
"""General tab: overall status, data as of, next sync, one line per bank and the
bank connections used out of the provider's limit (F14, F22, F32)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from tallyport.contracts.provider import Limits
from tallyport.ui import formatting
from tallyport.ui import pause as pause_mod
from tallyport.ui.data import BankRow, RunRow, StatusSnapshot
from tallyport.ui.glossary import t
from tallyport.ui.traystate import STALE_AFTER


@dataclass(frozen=True)
class BankLine:
    connection_id: str
    name: str
    health: str
    last_sync: str
    needs_relogin: bool


@dataclass(frozen=True)
class GeneralModel:
    headline: str
    data_as_of: str
    next_sync: str
    last_result: str
    banks: tuple[BankLine, ...]
    connections: str
    connections_warning: str


def bank_health(b: BankRow, now: dt.datetime) -> str:
    if b.health != "ok":
        return t(f"health.{b.health}") if b.health else t("health.error")
    if b.data_as_of is None or now - b.data_as_of > STALE_AFTER:
        age = (now - b.data_as_of).total_seconds() if b.data_as_of else None
        return t("health.stale", age=formatting.duration(age)) if age else t("health.error")
    if not b.history_complete:
        return t("health.history_loading")
    return t("health.ok")


def headline(status: StatusSnapshot, now: dt.datetime) -> str:
    banks = status.active_banks
    if not banks:
        return t("general.no_banks")
    attention = [b for b in banks if b.health != "ok"]
    if status.overall.health == "error":
        return t("general.headline_error")
    if attention:
        return t("general.headline_attention", count=len(attention))
    as_of = status.overall.data_as_of
    if as_of is None or now - as_of > STALE_AFTER:
        return t("general.headline_stale")
    return t("general.headline_ok")


def next_sync_text(next_run: dt.datetime | None, paused: str, now: dt.datetime) -> str:
    state = pause_mod.paused_until(paused, now)
    if state == pause_mod.FOREVER:
        return t("general.paused_forever")
    if isinstance(state, dt.datetime):
        return t("general.paused_until", when=formatting.when(state, now))
    if next_run is None:
        return t("general.next_unknown")
    return t("general.next_at", when=formatting.when(next_run, now))


def last_result_text(run: RunRow | None, now: dt.datetime) -> str:
    if run is None:
        return t("general.last_never")
    when = formatting.when(run.finished_at or run.started_at, now)
    return t(f"general.last_{run.result}", when=when) if run.result else ""


def connections_text(used: int, limits: Limits) -> tuple[str, str]:
    if limits.max_connections is None:
        return t("general.connections_unlimited", used=used), ""
    left = max(0, limits.max_connections - used)
    text = t("general.connections_used", used=used, limit=limits.max_connections)
    warn = ""
    if left == 0:
        warn = t("general.connections_none_left")
    elif left <= limits.warn_when_remaining:
        warn = t("general.connections_few_left", left=left)
    return text, warn


def general_model(
    status: StatusSnapshot,
    last_run: RunRow | None,
    next_run: dt.datetime | None,
    paused: str,
    limits: Limits,
    now: dt.datetime,
) -> GeneralModel:
    lines = tuple(
        BankLine(
            connection_id=b.connection_id,
            name=b.name,
            health=bank_health(b, now),
            last_sync=formatting.when(b.data_as_of, now),
            needs_relogin=b.health == "login_required",
        )
        for b in status.active_banks
    )
    used, warn = connections_text(status.overall.connections_used, limits)
    return GeneralModel(
        headline=headline(status, now),
        data_as_of=t("general.data_as_of", when=formatting.when(status.overall.data_as_of, now)),
        next_sync=next_sync_text(next_run, paused, now),
        last_result=last_result_text(last_run, now),
        banks=lines,
        connections=used,
        connections_warning=warn,
    )
