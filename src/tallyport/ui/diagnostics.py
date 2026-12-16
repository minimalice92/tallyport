# SPDX-License-Identifier: Apache-2.0
"""Help → Export diagnostics (F28): one zip of scrubbed logs, the sync log and versions.

It holds no token, secret, key, account number or transaction detail: logs pass
through the scrubber again on the way in (rule 4), the sync log carries results,
counts, error codes and Plaid request IDs only, and new-field reports carry field
paths, never values. Without a scrubber the logs are left out rather than copied
unscrubbed.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import logging
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Final

from tallyport.contracts.services import Scrubber
from tallyport.ui.data import Conn

log = logging.getLogger(__name__)

MAX_LOG_BYTES: Final = 5 * 1024 * 1024  # per file
MAX_ROWS: Final = 1000

# Operational tables only, and only columns that carry no money or account details.
SYNC_LOG_SQL: Final = (
    "SELECT r.run_id, r.trigger, r.started_at, r.finished_at, r.result,"  # glossary: ok
    " r.error_summary, r.refresh, r.app_version, i.item_id, i.result, i.phase, i.added,"
    " i.modified, i.removed, i.error_code, i.request_id FROM sync_runs r"
    " LEFT JOIN sync_run_items i ON i.run_id = r.run_id ORDER BY r.run_id DESC LIMIT ?"
)
SYNC_LOG_HEAD: Final = (
    "run_id",
    "trigger",
    "started_at",
    "finished_at",
    "result",
    "error_summary",
    "refresh",
    "app_version",
    "item_id",
    "item_result",
    "phase",
    "added",
    "modified",
    "removed",
    "error_code",
    "request_id",
)
CALLS_SQL: Final = (
    "SELECT run_id, item_id, endpoint, request_id, error_code, http_status,"  # glossary: ok
    " duration_ms, called_at, plaid_api_version FROM plaid_calls ORDER BY call_id DESC LIMIT ?"
)
CALLS_HEAD: Final = (
    "run_id",
    "item_id",
    "endpoint",
    "request_id",
    "error_code",
    "http_status",
    "duration_ms",
    "called_at",
    "plaid_api_version",
)
DRIFT_SQL: Final = (
    "SELECT endpoint, field_path, example_type, first_seen_at FROM schema_drift"  # glossary: ok
)
DRIFT_HEAD: Final = ("endpoint", "field_path", "example_type", "first_seen_at")
SCHEMA_SQL: Final = "SELECT MAX(version) FROM schema_version"  # glossary: ok


def file_name(now: dt.datetime) -> str:
    """Matches the repository's never-commit pattern diagnostics-*.zip."""
    return f"diagnostics-{now.astimezone().strftime('%Y%m%d-%H%M%S')}.zip"


def _csv(head: tuple[str, ...], rows: list[tuple[Any, ...]], scrub: Callable[[str], str]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(head)
    for r in rows:
        w.writerow(["" if v is None else scrub(str(v)) for v in r])
    return buf.getvalue()


def _query(conn: Conn, sql: str, *params: Any) -> list[tuple[Any, ...]]:
    try:
        return [tuple(r) for r in conn.execute(sql, params).fetchall()]
    except Exception:
        log.exception("diagnostics: a query failed")
        return []


def export(
    dest: Path,
    *,
    conn: Conn | None,
    log_dir: Path,
    versions: Mapping[str, str],
    scrubber: Scrubber | None,
    now: dt.datetime | None = None,
) -> Path:
    """Write the zip to `dest` (a folder, or a .zip path) and return its path."""
    now = now or dt.datetime.now(dt.UTC)
    path = dest / file_name(now) if dest.suffix.lower() != ".zip" else dest
    path.parent.mkdir(parents=True, exist_ok=True)
    scrub: Callable[[str], str] = scrubber.scrub if scrubber else (lambda s: s)
    lines = [f"{k}: {v}" for k, v in sorted(versions.items())]
    lines.append(f"created_at: {now.astimezone(dt.UTC).isoformat(timespec='seconds')}")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        if conn is not None:
            schema = _query(conn, SCHEMA_SQL)
            if schema:
                lines.append(f"schema_version: {schema[0][0]}")
            z.writestr(
                "sync_log.csv", _csv(SYNC_LOG_HEAD, _query(conn, SYNC_LOG_SQL, MAX_ROWS), scrub)
            )
            z.writestr(
                "plaid_calls.csv", _csv(CALLS_HEAD, _query(conn, CALLS_SQL, MAX_ROWS), scrub)
            )
            z.writestr("new_fields.csv", _csv(DRIFT_HEAD, _query(conn, DRIFT_SQL), scrub))
        if scrubber is None:
            lines.append("logs: left out (no scrubber in this build)")  # glossary: ok
        else:
            for f in sorted(log_dir.glob("*.log*")) if log_dir.is_dir() else []:
                try:
                    data = f.read_bytes()[-MAX_LOG_BYTES:]
                except OSError:
                    continue
                text = scrubber.scrub(data.decode("utf-8", errors="replace"))
                z.writestr(f"logs/{f.name}", text)
        z.writestr("versions.txt", "\n".join(lines) + "\n")
    log.info("diagnostics written (%d bytes)", path.stat().st_size)
    return path
