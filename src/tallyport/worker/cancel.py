# SPDX-License-Identifier: Apache-2.0
"""Cancel sync: the tray writes cancel.request; the worker checks it between pages
and steps (plan: How progress reaches the screen; contracts.worker.CancelRequest).

A request for this run cancels it. A request for another run, or one that can't be
read as a CancelRequest, is ignored and deleted, so a stale file from a crashed tray
never cancels a later run. The file is checked at most every POLL_S, because the
engine asks between every page of every bank.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final

from tallyport.contracts.worker import WORKER_FORMAT_VERSION, CancelRequest
from tallyport.worker.files import read_text, write_atomic

log = logging.getLogger(__name__)

POLL_S: Final = 0.1


def parse_cancel(text: str) -> CancelRequest | None:
    try:
        d = json.loads(text)
        if d.get("version") not in (WORKER_FORMAT_VERSION, WORKER_FORMAT_VERSION - 1):
            return None
        return CancelRequest(
            run_id=int(d["run_id"]), requested_at=str(d["requested_at"]), version=d["version"]
        )
    except ValueError, TypeError, KeyError, AttributeError:
        return None


def request_cancel(path: Path, run_id: int) -> bool:
    """The tray's side, here so both sides share one format: write cancel.request."""
    req = CancelRequest(run_id, dt.datetime.now(dt.UTC).isoformat(timespec="seconds"))
    return write_atomic(path, req.to_json(), attempts=10)


class FileCancel:
    """`contracts.services.CancelToken` backed by cancel.request. Thread-safe."""

    def __init__(
        self,
        path: Path,
        run_id: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        poll_s: float = POLL_S,
    ) -> None:
        self.path = path
        self.run_id = run_id
        self._clock = clock
        self._poll_s = poll_s
        self._lock = threading.Lock()
        self._next_check = float("-inf")
        self._cancelled = False

    def _delete(self) -> None:
        with contextlib.suppress(OSError):
            self.path.unlink()

    def clear_stale(self) -> None:
        """At run start: a request already on disk for another run is dropped."""
        text = read_text(self.path)
        if text is None:
            return
        req = parse_cancel(text)
        if req is None or req.run_id != self.run_id:
            self._delete()

    def cancelled(self) -> bool:
        with self._lock:
            if self._cancelled:
                return True
            now = self._clock()
            if now < self._next_check:
                return False
            self._next_check = now + self._poll_s
            text = read_text(self.path)
            if text is None:
                return False
            req = parse_cancel(text)
            if req is not None and req.run_id == self.run_id:
                log.info("cancel requested for run %s", self.run_id)
                self._cancelled = True
                return True
            self._delete()  # another run's request, or unreadable: ignore it
            return False

    def finish(self) -> None:
        """At run end: delete this run's request so it can't linger."""
        text = read_text(self.path)
        if text is None:
            return
        req = parse_cancel(text)
        if req is None or req.run_id == self.run_id:
            self._delete()
