# SPDX-License-Identifier: Apache-2.0
"""The Streamable HTTP server as its own process (R8 N1).

The MCP server caps SQLite's heap, and that cap is per process, so the HTTP server
never runs inside the tray: the tray starts `<cli> mcp-http` as a child and
supervises it with `HttpChild`. Nothing in this module (or anything the tray
imports) sets the cap; only the child's `run_http_child` does.

Tray side (lane E):

    child = HttpChild(on_change=lambda port: update_setup_text(port))
    child.start()        # launches the child, restarts it with 2, 4, 8 .. 60 s backoff
    child.running, child.port, child.url
    child.restart()      # after Regenerate token, a new port or "Allow other devices"
    child.stop()         # on tray exit, or when AI access or the HTTP server is off

    rotate_token(store)  # from tallyport.mcp.http; then child.restart()
    load_or_create_token(store)   # the token to show in the setup text

The child reads the port and "allow other devices" from the settings, and the
token from Credential Manager, when it starts. It writes `mcp-http.json` (the
launch's instance id, its pid and the port, nothing secret) in the data folder so the tray
can show the URL, and exits when the pipe on its standard input closes, so a tray
that crashes leaves no child holding the port.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import secrets
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import IO, Any, Final

from tallyport.branding import Identity, identity
from tallyport.contracts.platform import SecretStore
from tallyport.contracts.settings import BY_KEY

log = logging.getLogger(__name__)

STATUS_FILE: Final = "mcp-http.json"
COMMAND: Final = "mcp-http"
WATCH_STDIN: Final = "--watch-stdin"
INSTANCE: Final = "--instance="
_PACKAGE: Final = __name__.split(".", 1)[0]
_QUICK_EXIT_S: Final = 10.0  # a child that dies sooner than this counts as a failure


def status_path(ident: Identity | None = None, local_appdata: str | None = None) -> Path:
    return (ident or identity()).data_dir(local_appdata) / STATUS_FILE


def read_status(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    return value if isinstance(value, dict) else None


# --- child side ---------------------------------------------------------------------------


def _http_settings(store: SecretStore, db_path: Path | None, ident: Identity) -> tuple[int, bool]:
    """Port and "allow other devices" from the settings; the defaults if unreadable."""
    port = int(BY_KEY["ai.http_port"].default)
    other = bool(BY_KEY["ai.allow_other_devices"].default)
    try:
        from tallyport.config.settings_store import DbSettingsStore
        from tallyport.reader import open_reader

        reader = open_reader(store, path=db_path, ident=ident)
        try:
            settings = DbSettingsStore(reader.conn)
            port = int(settings.get("ai.http_port"))
            other = bool(settings.get("ai.allow_other_devices"))
        finally:
            reader.close()
    except Exception as ex:
        log.warning("MCP HTTP child uses default settings: %s", type(ex).__name__)
    return port, other


def run_http_child(
    store: SecretStore,
    *,
    db_path: Path | None = None,
    ident: Identity | None = None,
    local_appdata: str | None = None,
    watch: IO[bytes] | None = None,
    stop: threading.Event | None = None,
    instance: str = "",
) -> int:
    """Serve Streamable HTTP until `stop` is set or `watch` reaches end of input."""
    from tallyport.mcp import data
    from tallyport.mcp.http import HttpHost
    from tallyport.mcp.server import build_server, reader_opener

    ident = ident or identity()
    stop = stop or threading.Event()
    data.enable_heap_cap()  # this process serves MCP only
    port, other = _http_settings(store, db_path, ident)
    host = HttpHost(
        build_server(reader_opener(store, path=db_path, ident=ident), ident=ident),
        store,
        port=port,
        allow_other_devices=other,
        ident=ident,
    )
    actual = host.start()
    path = status_path(ident, local_appdata)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"instance": instance, "port": actual, "pid": os.getpid()}), encoding="utf-8"
    )
    os.replace(tmp, path)
    if watch is not None:

        def lifeline() -> None:
            with contextlib.suppress(Exception):
                while watch.read(1):
                    pass
            stop.set()

        threading.Thread(target=lifeline, name="mcp-lifeline", daemon=True).start()
    try:
        stop.wait()
    finally:
        host.stop()
        status = read_status(path)
        if status is not None and status.get("instance") == instance:
            with contextlib.suppress(OSError):
                path.unlink()
        log.info("MCP HTTP child stopped")
    return 0


# --- tray side ----------------------------------------------------------------------------


def default_command(ident: Identity | None = None) -> list[str]:
    """The console CLI next to the running executable, or this Python from source."""
    ident = ident or identity()
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).with_name(ident.exe_cli))]
    return [sys.executable, "-m", f"{_PACKAGE}.cli"]


class HttpChild:
    """Runs and supervises `<cli> mcp-http`. Thread-safe; never touches SQLite."""

    def __init__(
        self,
        *,
        ident: Identity | None = None,
        local_appdata: str | None = None,
        command: Sequence[str] | None = None,
        on_change: Callable[[int | None], None] | None = None,
        check_every_s: float = 1.0,
        max_backoff_s: float = 60.0,
        stop_timeout_s: float = 5.0,
        popen: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
    ) -> None:
        self.ident = ident or identity()
        self.local_appdata = local_appdata
        self.command = list(command) if command else default_command(self.ident)
        self.on_change = on_change
        self.check_every_s = check_every_s
        self.max_backoff_s = max_backoff_s
        self.stop_timeout_s = stop_timeout_s
        self._popen = popen
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._instance = ""
        self._started_at = 0.0
        self._wake = threading.Event()
        self._halt = threading.Event()
        self._thread: threading.Thread | None = None
        self._reported: int | None = -1
        self.failures = 0

    # --- state ----------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    @property
    def port(self) -> int | None:
        with self._lock:
            proc, instance = self._proc, self._instance
        if proc is None or proc.poll() is not None:
            return None
        status = read_status(status_path(self.ident, self.local_appdata))
        # Matched by instance id, not pid: a venv python.exe or a one-file exe runs
        # the real process as its own child.
        if status is None or status.get("instance") != instance:
            return None
        port = status.get("port")
        valid = isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535
        return port if valid else None

    @property
    def url(self) -> str | None:
        port = self.port
        return None if port is None else f"http://127.0.0.1:{port}/mcp"

    # --- lifecycle ------------------------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._halt.clear()
        self._thread = threading.Thread(target=self._run, name="mcp-http-child", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop supervising and end the child (gracefully, then by force)."""
        self._halt.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=self.stop_timeout_s + 5)
            self._thread = None
        self._end_child()
        self._report(None)

    def restart(self) -> None:
        """End the child; the supervisor starts a fresh one at once (new settings,
        new token)."""
        self._end_child()
        self.failures = 0
        self._wake.set()

    # --- internals ------------------------------------------------------------------------
    def _launch(self) -> None:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # rule 19: no console window
        instance = secrets.token_hex(8)
        proc = self._popen(
            [*self.command, COMMAND, WATCH_STDIN, INSTANCE + instance],
            stdin=subprocess.PIPE,  # the lifeline: the child exits when this closes
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
        )
        with self._lock:
            self._proc, self._instance = proc, instance
            self._started_at = time.monotonic()
        log.info("MCP HTTP child started (pid %d)", proc.pid)

    def _end_child(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.stdin is not None:
            with contextlib.suppress(OSError):
                proc.stdin.close()  # graceful: the child sees end of input and stops
        try:
            proc.wait(timeout=self.stop_timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=self.stop_timeout_s)
        log.info("MCP HTTP child ended (pid %d)", proc.pid)

    def _report(self, port: int | None) -> None:
        if port != self._reported:
            self._reported = port
            if self.on_change is not None:
                try:
                    self.on_change(port)
                except Exception as ex:
                    log.error("MCP HTTP on_change failed: %s", type(ex).__name__)

    def step(self) -> float:
        """One supervision pass; returns how long to wait before the next."""
        with self._lock:
            proc, started = self._proc, self._started_at
        if proc is not None and proc.poll() is not None:
            with self._lock:
                ours = self._proc is proc  # not ended by restart() meanwhile
                if ours:
                    self._proc = None
            if ours:
                quick = time.monotonic() - started < _QUICK_EXIT_S
                self.failures = self.failures + 1 if quick else 0
                log.warning("MCP HTTP child exited with code %s", proc.returncode)
            proc = None
            self._report(None)
            if ours and self.failures:
                return float(min(self.max_backoff_s, 2 ** min(self.failures, 16)))
        if proc is None:
            try:
                self._launch()
            except OSError as ex:
                self.failures += 1
                log.warning("MCP HTTP child could not start: %s", type(ex).__name__)
                return float(min(self.max_backoff_s, 2 ** min(self.failures, 16)))
        port = self.port
        if port is not None:
            self._report(port)
        return self.check_every_s if port is not None else min(self.check_every_s, 0.2)

    def _run(self) -> None:
        while not self._halt.is_set():
            wait = self.step()
            self._wake.wait(wait)
            self._wake.clear()
