# SPDX-License-Identifier: Apache-2.0
"""Activity tab (F9, F33): the sync log newest first, filterable by bank and result,
plus notices (new or changed recurring charges, closed accounts, replace results,
new data fields from Plaid). Copy details gives the error code and request ID only."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from tallyport.ui import formatting
from tallyport.ui.data import NoticeRow, RunItemRow, RunRow, StatusSnapshot, TrayData
from tallyport.ui.errors import UserMessage, bank_error
from tallyport.ui.glossary import t, t_or

ALL = ""
PROBLEM_RESULTS = frozenset({"failed", "partial", "needs_user"})


class ResultFilter(StrEnum):
    ALL = "all"
    PROBLEMS = "problems"
    NOTICES = "notices"


@dataclass(frozen=True)
class ActivityRow:
    when: dt.datetime | None
    when_text: str
    bank: str
    connection_id: str | None
    text: str
    result: str  # RunResult value, or "notice"
    error_code: str | None = None
    request_id: str | None = None

    @property
    def problem(self) -> bool:
        return self.result in PROBLEM_RESULTS

    def message(self) -> UserMessage | None:
        if not self.error_code:
            return None
        return bank_error(self.error_code, self.bank, self.request_id)

    @property
    def details(self) -> str:
        msg = self.message()
        return msg.details if msg else ""


def trigger_text(trigger: str) -> str:
    return t_or(f"trigger.{trigger}", "trigger.other")


def run_rows(
    run: RunRow, items: Sequence[RunItemRow], names: dict[str, str], now: dt.datetime
) -> list[ActivityRow]:
    when = run.finished_at or run.started_at
    when_text = formatting.when(when, now)
    how = trigger_text(run.trigger)
    if not items:
        return [
            ActivityRow(
                when,
                when_text,
                "",
                None,
                t_or(f"activity.run_{run.result}", "activity.run_other", trigger=how),
                run.result,
            )
        ]
    rows = []
    for i in items:
        bank = names.get(i.connection_id, i.connection_id)
        if i.error_code:
            text = bank_error(i.error_code, bank).text
        else:
            text = t_or(
                f"activity.bank_{i.result}",
                "activity.run_other",
                trigger=how,
                added=i.added,
                modified=i.modified,
                removed=i.removed,
            )
        rows.append(
            ActivityRow(
                when, when_text, bank, i.connection_id, text, i.result, i.error_code, i.request_id
            )
        )
    return rows


def notice_row(n: NoticeRow, names: dict[str, str], now: dt.datetime) -> ActivityRow:
    bank = names.get(n.connection_id or "", "")
    text = t_or(n.message_key, f"notice.{n.kind}", **({"bank": bank} | n.args))
    return ActivityRow(
        n.created_at, formatting.when(n.created_at, now), bank, n.connection_id, text, "notice"
    )


def bank_names(status: StatusSnapshot) -> dict[str, str]:
    return {b.connection_id: b.name for b in status.banks}


def load_rows(data: TrayData, status: StatusSnapshot, now: dt.datetime) -> list[ActivityRow]:
    names = bank_names(status)
    runs = data.runs(200)
    items: dict[int, list[RunItemRow]] = {}
    for i in data.run_items([r.run_id for r in runs]):
        items.setdefault(i.run_id, []).append(i)
    rows: list[ActivityRow] = []
    for r in runs:
        rows += run_rows(r, items.get(r.run_id, []), names, now)
    rows += [notice_row(n, names, now) for n in data.notices(200)]
    drift = data.drift_first_seen()
    if drift is not None:
        rows.append(
            ActivityRow(
                drift, formatting.when(drift, now), "", None, t("notice.schema_drift"), "notice"
            )
        )
    epoch = dt.datetime.min.replace(tzinfo=dt.UTC)
    rows.sort(key=lambda r: r.when or epoch, reverse=True)
    return rows


def filter_rows(
    rows: Sequence[ActivityRow], connection_id: str = ALL, result: ResultFilter = ResultFilter.ALL
) -> list[ActivityRow]:
    out = []
    for r in rows:
        if connection_id and r.connection_id != connection_id:
            continue
        if result is ResultFilter.PROBLEMS and not r.problem:
            continue
        if result is ResultFilter.NOTICES and r.result != "notice":
            continue
        out.append(r)
    return out


def bank_choices(status: StatusSnapshot) -> list[tuple[str, str]]:
    """(connection_id, label) for the bank filter; the first means all banks."""
    return [(ALL, t("activity.all_banks"))] + [(b.connection_id, b.name) for b in status.banks]


def result_choices() -> list[tuple[ResultFilter, str]]:
    return [(f, t(f"activity.filter_{f.value}")) for f in ResultFilter]
