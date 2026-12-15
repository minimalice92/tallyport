# SPDX-License-Identifier: Apache-2.0
"""Atomic file writes for the worker's hand-off files (progress.json, status files).

A reader (the tray) must never see a half-written file, so every write goes to a
temp file in the same folder and is renamed over the target. On Windows the rename
fails while another process has the target open without delete sharing, so it is
retried briefly; a progress write that still fails is simply skipped (the next one
follows within a quarter of a second), while final writes retry longer.
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)


def write_atomic(
    path: Path,
    text: str,
    *,
    durable: bool = False,
    attempts: int = 5,
    retry_delay_s: float = 0.02,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Write `text` to `path` by temp file and rename. Returns False if every attempt
    to rename failed (the temp file is removed); raises only if the folder can't be
    written at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        if durable:
            fh.flush()
            os.fsync(fh.fileno())
    for attempt in range(max(1, attempts)):
        try:
            os.replace(tmp, path)
            return True
        except PermissionError:
            if attempt + 1 < attempts:
                sleep(retry_delay_s * (attempt + 1))
    with contextlib.suppress(OSError):
        tmp.unlink()
    log.debug("could not replace %s; skipped this write", path.name)
    return False


def read_text(path: Path) -> str | None:
    """The file's text, or None if it is missing or unreadable right now."""
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None
