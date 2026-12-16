# SPDX-License-Identifier: Apache-2.0
"""Reads progress.json for the tray and the General tab (plan: How progress reaches
the screen).

A file rather than a pipe, so a tray that starts mid-run, or restarts after a
crash, picks the run up at once. The shown percent never moves backwards within a
run and reads 100 only once the worker says the run is done.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from tallyport.contracts.worker import BankProgress, Progress, ProgressState, parse_progress
from tallyport.ui import formatting
from tallyport.ui.glossary import t, t_or

GAUGE_RANGE = 1000  # wx.Gauge range, for smooth movement


@dataclass(frozen=True)
class BankLine:
    connection_id: str
    text: str
    percent: float
    state: str


@dataclass(frozen=True)
class ProgressView:
    run_id: int
    percent: float  # shown percent: monotonic within the run
    state: str
    label: str  # "42% · new transactions and balances · about 20 seconds left"
    tooltip_detail: str  # "Example Bank: transactions" or ""
    banks: tuple[BankLine, ...]
    cancel_requested: bool

    @property
    def gauge(self) -> int:
        return round(self.percent * GAUGE_RANGE / 100)

    @property
    def finished(self) -> bool:
        return self.state in (ProgressState.DONE, ProgressState.CANCELLED, ProgressState.FAILED)


def step_text(step: str | None, retry_in_s: int | None = None) -> str:
    if step and step.startswith("waiting."):
        return t_or(step, "waiting.retry", seconds=retry_in_s if retry_in_s is not None else "…")
    return t_or(step, "step.other")


def bank_line(b: BankProgress) -> BankLine:
    if b.state == ProgressState.WAITING:
        seconds = b.retry_in_s if b.retry_in_s is not None else "…"
        text = t("progress.bank_waiting", bank=b.bank, seconds=seconds)
    elif b.state == ProgressState.DONE:
        text = t("progress.bank_done", bank=b.bank)
    elif b.state == ProgressState.FAILED:
        text = t("progress.bank_failed", bank=b.bank)
    elif b.state == ProgressState.CANCELLED:
        text = t("progress.bank_cancelled", bank=b.bank)
    elif b.step:
        text = t("progress.bank_step", bank=b.bank, step=step_text(b.step, b.retry_in_s))
    else:
        text = b.bank
    return BankLine(b.connection_id, text, max(0.0, min(100.0, b.percent)), b.state)


class ProgressWatcher:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._run_id: int | None = None
        self._shown = 0.0
        self._bank_shown: dict[str, float] = {}

    def read(self) -> ProgressView | None:
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return None
        p = parse_progress(text)
        return None if p is None else self.view(p)

    def view(self, p: Progress) -> ProgressView:
        if p.run_id != self._run_id:
            self._run_id, self._shown, self._bank_shown = p.run_id, 0.0, {}
        cap = 100.0 if p.state == ProgressState.DONE else 99.0
        self._shown = max(self._shown, min(cap, max(0.0, p.percent)))
        lines = []
        for b in p.banks:
            line = bank_line(b)
            shown = max(self._bank_shown.get(b.connection_id, 0.0), line.percent)
            self._bank_shown[b.connection_id] = shown
            lines.append(BankLine(line.connection_id, line.text, shown, line.state))
        whole = formatting.percent(self._shown)
        phase = t_or(f"phase.{p.phase}", "phase.fresh")
        if p.state == ProgressState.DONE:
            phase = t("phase.done")
        if p.seconds_remaining and p.state not in (ProgressState.DONE,):
            label = t(
                "general.progress_left",
                percent=whole,
                phase=phase,
                left=formatting.duration(p.seconds_remaining),
            )
        else:
            label = t("general.progress", percent=whole, phase=phase)
        detail = ""
        if p.bank and p.step:
            current = next((b for b in p.banks if b.bank == p.bank), None)
            retry = current.retry_in_s if current else None
            detail = t("progress.bank_step", bank=p.bank, step=step_text(p.step, retry))
        return ProgressView(
            run_id=p.run_id,
            percent=self._shown,
            state=p.state,
            label=label,
            tooltip_detail=detail,
            banks=tuple(lines),
            cancel_requested=p.cancel_requested,
        )
