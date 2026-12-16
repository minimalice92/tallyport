# SPDX-License-Identifier: Apache-2.0
"""progress.json: the engine's ProgressSink events turned into a steady, honest bar
(plan: Sync performance and progress; F32; rule 20).

- **Weights.** Each planned step has an expected duration: the bank's learned
  average for that step if it has one, else the engine's estimate from the plan,
  else a default. Percent = finished expected time (plus the elapsed part of running
  steps, capped below their estimate) / total expected time.
- **Unknown page counts.** While a step reports `has_more`, its estimate grows to at
  least one more page (learned page time, else the average so far). When the total
  grows, only the remaining share of the bar is rescaled from where it stands, so
  the bar never moves backwards.
- **Honest ends.** The bar stops at 99% until `finish(DONE)`, which the worker calls
  after the final commit and the status write.
- **Format.** Only the keys in contracts.worker.PROGRESS_KEYS: run id, percent,
  phase, bank nickname, step key, seconds remaining, cancel flag, state, time and the
  per-bank lines. Never amounts, balances, account numbers or transactions.
- **Writes.** Temp file and rename, at most 4 times a second; a ticker thread keeps
  the bar moving through long steps. State changes are written at once.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from tallyport.contracts.products import Phase
from tallyport.contracts.services import CancelToken
from tallyport.contracts.worker import BankProgress, Progress, ProgressState
from tallyport.worker.files import write_atomic
from tallyport.worker.timings import StepTimings, default_ms

log = logging.getLogger(__name__)

MIN_INTERVAL_S: Final = 0.25  # up to 4 writes a second
RUNNING_STEP_CAP: Final = 0.95  # a running step counts at most this share of its estimate
MAX_BEFORE_DONE: Final = 99.0
STEP_KEY_PREFIX: Final = "step."
PHASE_PLAN: Final = "plan"
PHASE_COMMIT: Final = "commit"
# Phase of each step when the product registry doesn't say (plan: Fresh data first).
DETAIL_STEPS: Final = frozenset(
    {"liabilities", "holdings", "investments", "investment_transactions", "recurring"}
)

Writer = Callable[[Path, str], bool]


def _default_writer(path: Path, text: str) -> bool:
    return write_atomic(path, text)


def _final_writer(path: Path, text: str) -> bool:
    return write_atomic(path, text, attempts=20, retry_delay_s=0.025)


@dataclass
class _Step:
    item_id: str
    step: str
    expected_ms: float
    started_at: float | None = None
    finished: bool = False
    pages_done: int = 0
    has_more: bool = False

    def done_ms(self, now: float) -> float:
        if self.finished:
            return self.expected_ms
        if self.started_at is None:
            return 0.0
        elapsed = (now - self.started_at) * 1000.0
        return min(elapsed, RUNNING_STEP_CAP * self.expected_ms)


@dataclass
class _Bank:
    item_id: str
    name: str
    step: str | None = None
    waiting: str | None = None
    retry_in_s: int | None = None  # meaningful only while `waiting` is set
    shown: float = 0.0
    state: str = ProgressState.RUNNING


def step_key(step: str) -> str:
    return step if step.startswith(STEP_KEY_PREFIX) else STEP_KEY_PREFIX + step


class ProgressFile:
    """`contracts.services.ProgressSink` that writes progress.json. Thread-safe."""

    def __init__(
        self,
        path: Path,
        run_id: int,
        *,
        bank_names: Mapping[str, str] | None = None,
        timings: StepTimings | None = None,
        cancel: CancelToken | None = None,
        step_phases: Mapping[str, str] | None = None,
        max_parallel: int = 4,
        clock: Callable[[], float] = time.monotonic,
        writer: Writer = _default_writer,
        final_writer: Writer = _final_writer,
        min_interval_s: float = MIN_INTERVAL_S,
    ) -> None:
        self.path = path
        self.run_id = run_id
        self._names = dict(bank_names or {})
        self._timings = timings or StepTimings()
        self._cancel = cancel
        self._phases = dict(step_phases or {})
        self._max_parallel = max(1, max_parallel)
        self._clock = clock
        self._writer = writer
        self._final_writer = final_writer
        self._min_interval = min_interval_s
        self._lock = threading.RLock()
        self._steps: dict[tuple[str, str], _Step] = {}
        self._banks: dict[str, _Bank] = {}
        self._current: str | None = None  # item_id of the most recent event
        self._started_any = False
        self._committed = False
        self._state: str = ProgressState.RUNNING
        self._finished = False
        self._shown = 0.0  # percent shown so far: never decreases
        self._anchor_total = 0.0
        self._anchor_p = 0.0
        self._anchor_f = 0.0
        self._last_write = float("-inf")
        self._last_key: object = None
        self._ticker: threading.Thread | None = None
        self._stop = threading.Event()
        self.writes = 0

    # --- ProgressSink ------------------------------------------------------------------
    def plan(self, steps: Sequence[tuple[str, str, int]]) -> None:
        with self._lock:
            for item_id, step, engine_ms in steps:
                learned = self._timings.get(item_id, step)
                if learned is not None and learned.samples > 0:
                    expected = float(learned.ewma_ms)
                elif engine_ms > 0:
                    expected = float(engine_ms)
                else:
                    expected = float(default_ms(step))
                self._steps[(item_id, step)] = _Step(item_id, step, max(1.0, expected))
                self._bank(item_id)
            self._write()

    def step_started(self, item_id: str, step: str) -> None:
        with self._lock:
            st = self._step(item_id, step)
            if st.started_at is None:
                st.started_at = self._clock()
            st.finished = False
            bank = self._bank(item_id)
            bank.step, bank.waiting = step_key(step), None
            self._current = item_id
            self._started_any = True
            self._write()

    def step_progress(self, item_id: str, step: str, pages_done: int, has_more: bool) -> None:
        with self._lock:
            st = self._step(item_id, step)
            now = self._clock()
            if st.started_at is None:
                st.started_at = now
            st.pages_done, st.has_more = pages_done, has_more
            if has_more and pages_done > 0:
                elapsed = (now - st.started_at) * 1000.0
                page = self._timings.page_ms(item_id, step) or elapsed / pages_done
                # At least one more page than done so far.
                st.expected_ms = max(st.expected_ms, elapsed + max(1.0, page))
            self._bank(item_id).waiting = None
            self._current = item_id
            self._write()

    def step_finished(self, item_id: str, step: str, duration_ms: int) -> None:
        with self._lock:
            st = self._step(item_id, step)
            st.finished = True
            self._timings.record(item_id, step, duration_ms, pages=st.pages_done)
            bank = self._bank(item_id)
            bank.waiting = None
            if all(s.finished for s in self._steps.values() if s.item_id == item_id):
                bank.step = None
            self._write()

    def waiting(self, item_id: str, reason_key: str, retry_in_s: int) -> None:
        with self._lock:
            bank = self._bank(item_id)
            bank.waiting, bank.retry_in_s = reason_key, max(0, int(retry_in_s))
            self._current = item_id
            self._write(force=True)

    def committed(self) -> None:
        with self._lock:
            self._committed = True
            self._write(force=True)

    # --- Worker side -------------------------------------------------------------------
    @property
    def timings(self) -> StepTimings:
        return self._timings

    def start(self, *, ticker: bool = True) -> None:
        """Write the first frame (0%, phase plan) and start the ticker."""
        with self._lock:
            self._write(force=True)
        if ticker and self._ticker is None:
            self._ticker = threading.Thread(target=self._tick_loop, name="progress", daemon=True)
            self._ticker.start()

    def tick(self) -> None:
        """Rewrite if anything moved since the last write (elapsed time always does)."""
        with self._lock:
            if not self._finished:
                self._write()

    def _tick_loop(self) -> None:
        while not self._stop.wait(self._min_interval):
            try:
                self.tick()
            except Exception:  # the bar must never take the run down
                log.exception("progress tick failed")

    def finish(self, state: str, bank_states: Mapping[str, str] | None = None) -> None:
        """Final frame. DONE shows 100%, and only here (after the final commit and the
        status write). CANCELLED and FAILED keep the bar where it stands."""
        self._stop.set()
        if self._ticker is not None and self._ticker is not threading.current_thread():
            self._ticker.join(timeout=2)
        with self._lock:
            self._state = state
            for item_id, bstate in (bank_states or {}).items():
                self._bank(item_id).state = bstate
            for bank in self._banks.values():
                if state == ProgressState.DONE and bank.state == ProgressState.RUNNING:
                    bank.state = ProgressState.DONE
                bank.step, bank.waiting = None, None
            self._finished = True
            self._write(force=True, final=True)

    def snapshot(self) -> Progress:
        with self._lock:
            return self._frame(self._clock())

    # --- internals ---------------------------------------------------------------------
    def _bank(self, item_id: str) -> _Bank:
        bank = self._banks.get(item_id)
        if bank is None:
            bank = _Bank(item_id, self._names.get(item_id) or item_id)
            self._banks[item_id] = bank
        return bank

    def _step(self, item_id: str, step: str) -> _Step:
        st = self._steps.get((item_id, step))
        if st is None:  # not in the plan: add it with its estimate (bar rescales)
            st = _Step(item_id, step, float(self._timings.expected_ms(item_id, step)))
            self._steps[(item_id, step)] = st
            self._bank(item_id)
        return st

    def _phase_of(self, step: str) -> str:
        phase = self._phases.get(step)
        if phase is not None:
            return phase
        return Phase.DETAIL.value if step in DETAIL_STEPS else Phase.FRESH.value

    def _fraction(self, now: float, steps: Sequence[_Step]) -> tuple[float, float]:
        total = sum(s.expected_ms for s in steps)
        if total <= 0:
            return 0.0, 0.0
        return sum(s.done_ms(now) for s in steps) / total, total

    def _overall_percent(self, now: float) -> float:
        f, total = self._fraction(now, list(self._steps.values()))
        if total != self._anchor_total:
            # The estimate changed: rescale only the remaining share from here on.
            self._anchor_total, self._anchor_p, self._anchor_f = total, self._shown / 100.0, f
        if self._anchor_f >= 1.0:
            mapped = 1.0
        else:
            mapped = self._anchor_p + (f - self._anchor_f) * (1.0 - self._anchor_p) / (
                1.0 - self._anchor_f
            )
        self._shown = max(self._shown, min(MAX_BEFORE_DONE, mapped * 100.0))
        return self._shown

    def _seconds_remaining(self, now: float) -> int | None:
        if not self._steps:
            return None
        per_bank: dict[str, float] = {}
        for s in self._steps.values():
            per_bank[s.item_id] = per_bank.get(s.item_id, 0.0) + max(
                0.0, s.expected_ms - s.done_ms(now)
            )
        total = sum(per_bank.values())
        est_ms = max(max(per_bank.values()), total / self._max_parallel)
        return round(est_ms / 1000.0)

    def _frame(self, now: float) -> Progress:
        done = self._finished and self._state == ProgressState.DONE
        percent = 100.0 if done else self._overall_percent(now)
        running = [s for s in self._steps.values() if s.started_at is not None and not s.finished]
        if self._committed:
            phase = PHASE_COMMIT
        elif not self._started_any:
            phase = PHASE_PLAN
        elif any(self._phase_of(s.step) == Phase.DETAIL for s in running):
            phase = Phase.DETAIL.value
        else:
            phase = Phase.FRESH.value
        current = self._banks.get(self._current) if self._current else None
        state = self._state
        if not self._finished and current is not None and current.waiting:
            state = ProgressState.WAITING
        banks = []
        for b in self._banks.values():
            steps = [s for s in self._steps.values() if s.item_id == b.item_id]
            f, _ = self._fraction(now, steps)
            if b.state == ProgressState.DONE:
                b.shown = 100.0
            else:
                b.shown = max(b.shown, min(MAX_BEFORE_DONE, f * 100.0))
            bstate = b.state
            if not self._finished and b.waiting:
                bstate = ProgressState.WAITING
            banks.append(
                BankProgress(
                    connection_id=b.item_id,
                    bank=b.name,
                    step=b.waiting or b.step,
                    retry_in_s=b.retry_in_s if b.waiting and not self._finished else None,
                    percent=round(b.shown, 1),
                    state=str(bstate),
                )
            )
        return Progress(
            run_id=self.run_id,
            percent=round(percent, 1),
            phase=phase,
            bank=None if self._finished or current is None else current.name,
            step=None if self._finished or current is None else (current.waiting or current.step),
            seconds_remaining=0 if done else self._seconds_remaining(now),
            cancel_requested=bool(self._cancel is not None and self._cancel.cancelled()),
            state=str(state),
            banks=banks,
        )

    def _write(self, *, force: bool = False, final: bool = False) -> None:
        now = self._clock()
        if not force and now - self._last_write < self._min_interval:
            return
        frame = self._frame(now)
        key = (
            frame.percent,
            frame.phase,
            frame.bank,
            frame.step,
            frame.seconds_remaining,
            frame.cancel_requested,
            frame.state,
            tuple((b.connection_id, b.step, b.percent, b.state) for b in frame.banks),
        )
        if not force and key == self._last_key:
            return  # nothing moved: no write
        ok = (self._final_writer if final else self._writer)(self.path, frame.to_json())
        self._last_write = now
        self._last_key = key if ok else None
        if ok:
            self.writes += 1
