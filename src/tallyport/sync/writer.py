# SPDX-License-Identifier: Apache-2.0
"""One writer thread (rule 21): every SyncWriter call of a run happens on the same
single thread, in the order the bank threads hand them over. Bank threads wait for
their commit, so a phase is known committed (or failed) before the next begins."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from tallyport.contracts.storage import ItemUpdate, SyncWriter


class SerialWriter:
    """Runs a SyncWriter's methods on one dedicated thread."""

    def __init__(self, writer: SyncWriter) -> None:
        self._writer = writer
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db-writer")

    def _do(self, name: str, *args: Any) -> Any:
        return self._pool.submit(getattr(self._writer, name), *args).result()

    def begin_run(self, trigger: str, app_version: str) -> int:
        return int(self._do("begin_run", trigger, app_version))

    def commit_item(self, update: ItemUpdate) -> None:
        self._do("commit_item", update)

    def record_failure(
        self, run_id: int, item_id: str, error_code: str, request_id: str | None
    ) -> None:
        self._do("record_failure", run_id, item_id, error_code, request_id)

    def finish_run(self, run_id: int, result: str, error_summary: str | None) -> None:
        self._do("finish_run", run_id, result, error_summary)

    def shutdown(self) -> None:
        """Stops the thread; the underlying writer stays open (its owner closes it)."""
        self._pool.shutdown(wait=True)


__all__ = ["SerialWriter"]
