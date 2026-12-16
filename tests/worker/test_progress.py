# SPDX-License-Identifier: Apache-2.0
"""progress.json: never backwards, 100% only at the end, learned timings converge.

The plan's acceptance test: with a fake clock and scripted step durations, the bar
never decreases, never shows 100% before the run ends, and after three runs its
time-remaining estimate is within 15% of the actual time.
"""

from __future__ import annotations

import heapq
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from tallyport.contracts.services import ProgressSink
from tallyport.contracts.worker import PROGRESS_KEYS, ProgressState, parse_progress
from tallyport.testing.fakes import FlagCancel
from tallyport.worker.progress import ProgressFile, step_key
from tallyport.worker.timings import StepTimings


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@dataclass
class Bank:
    item_id: str
    steps: list[tuple[str, float, int]]  # (step, seconds, pages; 0 = not paginated)


BANKS = [
    Bank("item-a", [("item", 0.5, 0), ("accounts", 0.6, 0), ("transactions", 6.0, 4)]),
    Bank(
        "item-b",
        [("item", 0.4, 0), ("accounts", 0.5, 0), ("transactions", 3.0, 3), ("recurring", 1.0, 0)],
    ),
    Bank("item-c", [("item", 0.7, 0), ("accounts", 0.4, 0), ("liabilities", 2.0, 0)]),
]


class Recorder:
    def __init__(self) -> None:
        self.frames: list[dict[str, object]] = []

    def __call__(self, path: Path, text: str) -> bool:
        d = json.loads(text)
        assert set(d) == PROGRESS_KEYS  # nothing else, ever (rule 20)
        self.frames.append(d)
        return True


def simulate(
    timings: StepTimings, *, finish_state: str = ProgressState.DONE
) -> tuple[ProgressFile, Recorder, float, int | None]:
    """Banks in parallel, steps sequential within a bank; pages report as they end.
    Returns the sink, its frames, the run's real duration and the first estimate."""
    clock = Clock()
    rec = Recorder()
    sink = ProgressFile(
        Path("progress.json"),
        7,
        bank_names={"item-a": "Example Bank", "item-b": "Credit Union"},
        timings=timings,
        clock=clock,
        writer=rec,
        final_writer=rec,
    )
    assert isinstance(sink, ProgressSink)
    start = clock.t
    sink.start(ticker=False)
    sink.plan([(b.item_id, s, 0) for b in BANKS for s, _, _ in b.steps])
    first_estimate = sink.snapshot().seconds_remaining

    events: list[tuple[float, int, Callable[[], None]]] = []
    seq = 0

    def at(t: float, fn: Callable[[], None]) -> None:
        nonlocal seq
        heapq.heappush(events, (t, seq, fn))
        seq += 1

    for b in BANKS:
        t = start
        for step, secs, pages in b.steps:
            at(t, lambda i=b.item_id, s=step: sink.step_started(i, s))
            if pages:
                for p in range(1, pages + 1):
                    at(
                        t + secs * p / pages,
                        lambda i=b.item_id, s=step, p=p, n=pages: sink.step_progress(
                            i, s, p, p < n
                        ),
                    )
            at(
                t + secs,
                lambda i=b.item_id, s=step, ms=int(secs * 1000): sink.step_finished(i, s, ms),
            )
            t += secs
    tick = start
    while events:
        t, _, fn = heapq.heappop(events)
        while tick + 0.1 < t:  # the ticker, between events
            tick += 0.1
            clock.t = tick
            sink.tick()
        clock.t = t
        fn()
    end = clock.t
    clock.t += 0.2
    sink.committed()
    sink.finish(finish_state)
    return sink, rec, end - start, first_estimate


def test_bar_never_moves_backwards_and_reaches_100_only_at_finish() -> None:
    _, rec, _, _ = simulate(StepTimings())
    percents = [float(f["percent"]) for f in rec.frames]  # type: ignore[arg-type]
    assert percents == sorted(percents)
    assert all(p < 100 for p in percents[:-1])
    assert max(percents[:-1]) <= 99.0
    assert percents[-1] == 100.0
    last = rec.frames[-1]
    assert last["state"] == "done" and last["phase"] == "commit" and last["seconds_remaining"] == 0
    assert all(b["percent"] == 100.0 for b in last["banks"])  # type: ignore[attr-defined]
    for frame in rec.frames:
        for b in frame["banks"]:  # type: ignore[attr-defined]
            assert set(b) == {"connection_id", "bank", "step", "percent", "state", "retry_in_s"}
    # Per-bank bars never move backwards either.
    for item in ("item-a", "item-b", "item-c"):
        seen = [
            b["percent"]
            for f in rec.frames
            for b in f["banks"]  # type: ignore[attr-defined]
            if b["connection_id"] == item
        ]
        assert seen == sorted(seen)


def test_estimate_converges_within_15_percent_after_three_runs() -> None:
    timings = StepTimings()
    errors = []
    for _ in range(3):
        sink, _, actual, estimate = simulate(timings)
        assert estimate is not None
        errors.append(abs(estimate - actual) / actual)
        timings = StepTimings(sink.timings.rows())  # persisted and reloaded
    assert errors[-1] <= 0.15
    assert errors[-1] <= errors[0]


def test_frames_name_bank_step_and_phase() -> None:
    _, rec, _, _ = simulate(StepTimings())
    assert rec.frames[0]["phase"] == "plan" and rec.frames[0]["percent"] == 0.0
    names = {f["bank"] for f in rec.frames}
    assert "Example Bank" in names and "Credit Union" in names
    assert "item-c" in names  # no nickname given: falls back to the connection id
    steps = {f["step"] for f in rec.frames if f["step"]}
    assert steps <= {
        step_key(s) for s in ("item", "accounts", "transactions", "recurring", "liabilities")
    }
    phases = {f["phase"] for f in rec.frames}
    assert {"plan", "fresh", "detail", "commit"} <= phases
    # Text is never numbers from the bank: only the keys we wrote.
    blob = json.dumps(rec.frames)
    assert "amount" not in blob and "balance" not in blob


def test_cancel_keeps_bar_where_it_stands_and_flags_cancel() -> None:
    clock = Clock()
    rec = Recorder()
    cancel = FlagCancel()
    sink = ProgressFile(Path("p"), 3, cancel=cancel, clock=clock, writer=rec, final_writer=rec)
    sink.plan([("i", "transactions", 4000)])
    sink.step_started("i", "transactions")
    clock.t += 2.0
    cancel.cancel()
    sink.tick()
    assert rec.frames[-1]["cancel_requested"] is True
    before = float(rec.frames[-1]["percent"])  # type: ignore[arg-type]
    sink.finish(ProgressState.CANCELLED, {"i": ProgressState.CANCELLED})
    last = rec.frames[-1]
    assert last["state"] == "cancelled"
    assert before <= float(last["percent"]) < 100  # type: ignore[arg-type]
    assert last["banks"][0]["state"] == "cancelled"  # type: ignore[index]


def test_more_pages_than_expected_grows_estimate_without_going_back() -> None:
    clock = Clock()
    rec = Recorder()
    sink = ProgressFile(Path("p"), 1, clock=clock, writer=rec, final_writer=rec, min_interval_s=0)
    sink.plan([("i", "transactions", 1000), ("i", "accounts", 1000)])
    sink.step_started("i", "accounts")
    clock.t += 1.0
    sink.step_finished("i", "accounts", 1000)
    sink.step_started("i", "transactions")
    seen = []
    for page in range(1, 11):  # 10 pages of 0.5 s, far over the 1 s estimate
        clock.t += 0.5
        sink.step_progress("i", "transactions", page, page < 10)
        seen.append(sink.snapshot().percent)
    assert seen == sorted(seen)
    assert seen[-1] < 100
    assert sink.snapshot().seconds_remaining is not None


def test_waiting_state_and_unplanned_steps() -> None:
    clock = Clock()
    rec = Recorder()
    sink = ProgressFile(
        Path("p"), 1, bank_names={"i": "Example Bank"}, clock=clock, writer=rec, final_writer=rec
    )
    sink.plan([("i", "item", 500)])
    sink.step_started("i", "item")
    sink.waiting("i", "wait.plaid_retry", 15)
    f = rec.frames[-1]
    assert f["state"] == "waiting" and f["step"] == "wait.plaid_retry"
    assert f["banks"][0]["state"] == "waiting"  # type: ignore[index]
    assert f["banks"][0]["retry_in_s"] == 15  # type: ignore[index]
    clock.t += 1
    sink.step_started("i", "refresh")  # not in the plan: added with a default estimate
    assert sink.snapshot().state == "running"
    assert sink.snapshot().banks[0].retry_in_s is None  # cleared once it leaves waiting
    assert sink.snapshot().step == "step.refresh"
    sink.finish(ProgressState.FAILED)
    assert rec.frames[-1]["state"] == "failed" and float(rec.frames[-1]["percent"]) < 100  # type: ignore[arg-type]


def test_write_throttle_and_identical_frames(tmp_path: Path) -> None:
    clock = Clock()
    path = tmp_path / "progress.json"
    sink = ProgressFile(path, 9, clock=clock)
    sink.start(ticker=False)
    sink.plan([("i", "item", 1000)])  # within 250 ms of start: throttled
    assert sink.writes == 1
    clock.t += 0.3
    sink.tick()
    assert sink.writes == 2
    clock.t += 0.3
    sink.tick()  # nothing running, nothing moved: no write
    assert sink.writes == 2
    parsed = parse_progress(path.read_text(encoding="utf-8"))
    assert parsed is not None and parsed.run_id == 9
    sink.finish(ProgressState.DONE)
    parsed = parse_progress(path.read_text(encoding="utf-8"))
    assert parsed is not None and parsed.percent == 100.0
    assert [p.name for p in tmp_path.iterdir()] == ["progress.json"]  # no temp files left


def test_ticker_thread_starts_and_stops(tmp_path: Path) -> None:
    sink = ProgressFile(tmp_path / "progress.json", 1, min_interval_s=0.01)
    sink.start()
    sink.plan([("i", "item", 50)])
    sink.step_started("i", "item")
    sink.finish(ProgressState.DONE)
    assert sink._ticker is not None and not sink._ticker.is_alive()


def test_step_key() -> None:
    assert step_key("transactions") == "step.transactions"
    assert step_key("step.x") == "step.x"


@pytest.mark.parametrize("engine_ms", [0, 4321])
def test_learned_timing_beats_engine_estimate(engine_ms: int) -> None:
    t = StepTimings([("i", "transactions", 9000, 3)])
    sink = ProgressFile(Path("p"), 1, timings=t, writer=lambda p, s: True)
    sink.plan([("i", "transactions", engine_ms), ("j", "transactions", engine_ms)])
    snap = sink.snapshot()
    expected_j = engine_ms or 2500
    assert snap.seconds_remaining == round(max(9000, (9000 + expected_j) / 4) / 1000)
