# SPDX-License-Identifier: Apache-2.0
"""One writer thread (rule 21): every SyncWriter call of a run happens on the same
single thread, in the order the bank threads hand them over. Bank threads wait for
their commit, so a phase is known committed (or failed) before the next begins."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from tallyport.contracts.storage import ItemUpdate, SyncWriter


class SerialWriter:
    """Runs the engine's SyncWriter calls on one dedicated thread. begin_run and
    finish_run are the worker's, so they are not offered here."""

    def __init__(self, writer: SyncWriter) -> None:
        self._writer = writer
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db-writer")

    def _do(self, name: str, *args: Any) -> Any:
        return self._pool.submit(getattr(self._writer, name), *args).result()

    def commit_item(self, update: ItemUpdate) -> None:
        self._do("commit_item", update)

    def record_failure(
        self,
        run_id: int,
        item_id: str,
        error_code: str,
        request_id: str | None,
        *,
        endpoint: str | None = None,
        http_status: int | None = None,
        duration_ms: int | None = None,
    ) -> None:
        self._pool.submit(
            self._writer.record_failure,
            run_id,
            item_id,
            error_code,
            request_id,
            endpoint=endpoint,
            http_status=http_status,
            duration_ms=duration_ms,
        ).result()

    def shutdown(self) -> None:
        """Stops the thread; the underlying writer stays open (its owner closes it)."""
        self._pool.shutdown(wait=True)


__all__ = ["SerialWriter"]
