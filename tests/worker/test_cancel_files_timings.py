# SPDX-License-Identifier: Apache-2.0
"""cancel.request handling, atomic writes and the EWMA step timings."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tallyport.contracts.services import CancelToken
from tallyport.worker import cancel as cancel_mod
from tallyport.worker import files, timings
from tallyport.worker.cancel import FileCancel, parse_cancel, request_cancel


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_cancel_for_this_run(tmp_path: Path) -> None:
    path = tmp_path / "cancel.request"
    clock = Clock()
    tok = FileCancel(path, 5, clock=clock)
    assert isinstance(tok, CancelToken)
    assert not tok.cancelled()
    assert request_cancel(path, 5)
    assert not tok.cancelled()  # polled at most every 100 ms
    clock.t += 0.2
    assert tok.cancelled()
    assert tok.cancelled()  # sticky
    tok.finish()
    assert not path.exists()


def test_cancel_for_another_run_is_ignored_and_deleted(tmp_path: Path) -> None:
    path = tmp_path / "cancel.request"
    request_cancel(path, 4)
    tok = FileCancel(path, 5, poll_s=0)
    assert not tok.cancelled()
    assert not path.exists()
    path.write_text("not json", encoding="utf-8")
    assert not tok.cancelled()
    assert not path.exists()


def test_stale_request_cleared_at_start_and_kept_for_own_run(tmp_path: Path) -> None:
    path = tmp_path / "cancel.request"
    tok = FileCancel(path, 5, poll_s=0)
    tok.clear_stale()  # nothing there
    request_cancel(path, 1)
    tok.clear_stale()
    assert not path.exists()
    request_cancel(path, 5)
    tok.clear_stale()
    assert path.exists()  # this run's own request survives
    request_cancel(path, 6)
    tok.finish()
    assert path.exists()  # another run's request is not ours to delete at finish
    tok.finish()
    FileCancel(path, 6).finish()
    assert not path.exists()
    FileCancel(path, 6).finish()  # nothing there: fine


@pytest.mark.parametrize(
    "text",
    [
        '{"run_id": 1, "requested_at": "x", "version": 99}',
        '{"requested_at": "x", "version": 1}',
        '{"run_id": "abc", "requested_at": "x", "version": 1}',
        "[]",
    ],
)
def test_parse_cancel_rejects_bad_requests(text: str) -> None:
    assert parse_cancel(text) is None


def test_parse_cancel_accepts_current_version() -> None:
    req = parse_cancel(json.dumps({"run_id": 3, "requested_at": "t", "version": 1}))
    assert req is not None and req.run_id == 3
    assert cancel_mod.POLL_S > 0


def test_write_atomic_replaces_and_leaves_no_temp(tmp_path: Path) -> None:
    path = tmp_path / "a" / "status.json"
    assert files.write_atomic(path, "one", durable=True)
    assert files.write_atomic(path, "two")
    assert path.read_text(encoding="utf-8") == "two"
    assert sorted(p.name for p in path.parent.iterdir()) == ["status.json"]
    assert files.read_text(tmp_path / "missing") is None


def test_write_atomic_retries_then_gives_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "progress.json"
    calls: list[int] = []
    real = os.replace

    def flaky(src: str, dst: str) -> None:
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(files.os, "replace", flaky)
    sleeps: list[float] = []
    assert files.write_atomic(path, "x", sleep=sleeps.append)
    assert len(calls) == 3 and len(sleeps) == 2

    def always(src: str, dst: str) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(files.os, "replace", always)
    assert not files.write_atomic(path, "y", attempts=2, sleep=sleeps.append)
    assert path.read_text(encoding="utf-8") == "x"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["progress.json"]


def test_fold_first_sample_then_ewma() -> None:
    t = timings.fold(None, 1000)
    assert t == timings.Timing(1000, 1)
    t = timings.fold(t, 2000)
    assert t == timings.Timing(1300, 2)
    assert timings.fold(timings.Timing(5, 0), -3) == timings.Timing(0, 1)


def test_step_timings_store() -> None:
    st = timings.StepTimings([("i", "item", 800, 2)])
    assert st.expected_ms("i", "item") == 800
    assert st.expected_ms("i", "transactions") == timings.DEFAULT_STEP_MS["transactions"]
    assert st.expected_ms("i", "something_new") == timings.FALLBACK_STEP_MS
    assert st.page_ms("i", "transactions") is None
    st.record("i", "transactions", 3000, pages=3)
    assert st.page_ms("i", "transactions") == 1000
    assert st.changed() == [("i", "transactions", 3000, 1), ("i", "transactions.page", 1000, 1)]
    assert ("i", "item", 800, 2) in st.rows()


def test_first_sync_pages() -> None:
    assert timings.first_sync_pages(0, 0) == 1
    assert timings.first_sync_pages(3, 730) == 5
