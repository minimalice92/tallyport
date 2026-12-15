# SPDX-License-Identifier: Apache-2.0
"""Learned step timings (plan: How progress stays accurate; F32).

Each step's expected duration is learned per bank: an exponentially weighted
average of that step's past durations, kept in `sync_step_timings` (item_id, step,
ewma_ms, samples). Paginated steps also learn a per-page time under
`<step>.page`, used when a step turns out to have more pages than expected.

The first sample is taken as is, so a bank's second run already estimates well;
later samples move the average by ALPHA.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final

ALPHA: Final = 0.3
PAGE_SUFFIX: Final = ".page"
# Estimates before a bank has any history. Product modules may pass their own
# default_weight_ms in the plan instead; these cover steps that pass 0.
DEFAULT_STEP_MS: Final[Mapping[str, int]] = {
    "item": 700,
    "accounts": 900,
    "transactions": 2500,
    "transactions.page": 1500,
    "liabilities": 1500,
    "investments": 2500,
    "holdings": 1500,
    "investment_transactions": 2000,
    "recurring": 1500,
    "refresh": 15000,
}
FALLBACK_STEP_MS: Final = 1500
# First sync: about how many transactions an account produces per day of history.
FIRST_SYNC_TXNS_PER_ACCOUNT_DAY: Final = 1.0
SYNC_PAGE_SIZE: Final = 500


@dataclass(frozen=True)
class Timing:
    ewma_ms: int
    samples: int


def fold(old: Timing | None, sample_ms: int, alpha: float = ALPHA) -> Timing:
    sample_ms = max(0, int(sample_ms))
    if old is None or old.samples <= 0:
        return Timing(sample_ms, 1)
    return Timing(round(alpha * sample_ms + (1 - alpha) * old.ewma_ms), old.samples + 1)


def default_ms(step: str) -> int:
    return DEFAULT_STEP_MS.get(step, FALLBACK_STEP_MS)


def first_sync_pages(
    account_count: int, days_requested: int, page_size: int = SYNC_PAGE_SIZE
) -> int:
    """Pages a first transactions sync is likely to need, from the history requested
    and the bank's account count (plan: First runs have no history)."""
    txns = max(1, account_count) * max(1, days_requested) * FIRST_SYNC_TXNS_PER_ACCOUNT_DAY
    return max(1, math.ceil(txns / page_size))


class StepTimings:
    """In-memory view of `sync_step_timings` for one run. Thread-safe: banks finish
    steps in parallel. `changed()` lists the rows to write back at the end of the run
    (through the single writer; this class never touches the database)."""

    def __init__(self, rows: Iterable[tuple[str, str, int, int]] = ()) -> None:
        self._lock = threading.Lock()
        self._t: dict[tuple[str, str], Timing] = {
            (item, step): Timing(int(ms), int(n)) for item, step, ms, n in rows
        }
        self._changed: set[tuple[str, str]] = set()

    def get(self, item_id: str, step: str) -> Timing | None:
        with self._lock:
            return self._t.get((item_id, step))

    def expected_ms(self, item_id: str, step: str) -> int:
        t = self.get(item_id, step)
        return t.ewma_ms if t is not None and t.samples > 0 else default_ms(step)

    def page_ms(self, item_id: str, step: str) -> int | None:
        t = self.get(item_id, step + PAGE_SUFFIX)
        return t.ewma_ms if t is not None and t.samples > 0 else None

    def record(self, item_id: str, step: str, duration_ms: int, pages: int = 0) -> None:
        with self._lock:
            key = (item_id, step)
            self._t[key] = fold(self._t.get(key), duration_ms)
            self._changed.add(key)
            if pages > 0:
                pkey = (item_id, step + PAGE_SUFFIX)
                self._t[pkey] = fold(self._t.get(pkey), duration_ms // pages)
                self._changed.add(pkey)

    def changed(self) -> list[tuple[str, str, int, int]]:
        """(item_id, step, ewma_ms, samples) for every row updated this run."""
        with self._lock:
            return [
                (i, s, self._t[(i, s)].ewma_ms, self._t[(i, s)].samples)
                for i, s in sorted(self._changed)
            ]

    def rows(self) -> list[tuple[str, str, int, int]]:
        with self._lock:
            return [(i, s, t.ewma_ms, t.samples) for (i, s), t in sorted(self._t.items())]
