# SPDX-License-Identifier: Apache-2.0
"""AI access (F35, M11): the tray hosts lane I's HTTP server and Options offers the
set-up text for each AI app. The server itself reads ai.hidden_groups, ai.allow_sql
and ai.enabled on every request; the tray only starts, stops or rebuilds the host
when ai.enabled, ai.http_enabled, ai.http_port or ai.allow_other_devices change.
The token lives in Credential Manager (lane I) and is shown masked until revealed."""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from tallyport.branding import Identity
from tallyport.contracts.settings import SettingsStore

log = logging.getLogger(__name__)
CLI_MODULE = __name__.split(".")[0] + ".cli"
MASK = "•" * 12


class Client(StrEnum):
    CLAUDE_DESKTOP = "claude_desktop"
    CLAUDE_CODE = "claude_code"
    LM_STUDIO = "lm_studio"
    OPEN_WEBUI = "open_webui"


@dataclass(frozen=True)
class HostConfig:
    port: int
    allow_other_devices: bool


def wanted(settings: SettingsStore) -> HostConfig | None:
    """The HTTP host the settings ask for, or None for no host."""
    try:
        if not settings.get("ai.enabled") or not settings.get("ai.http_enabled"):
            return None
        return HostConfig(
            int(settings.get("ai.http_port")), bool(settings.get("ai.allow_other_devices"))
        )
    except Exception:
        log.exception("could not read the AI access settings")
        return None


def cli_command(identity: Identity, *, frozen: bool | None = None) -> tuple[str, list[str]]:
    """How an AI app starts the stdio server: the packed CLI beside the tray, or
    `python -m <package>.cli mcp` from source."""
    is_frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if is_frozen:
        return str(Path(sys.executable).with_name(identity.exe_cli)), ["mcp"]
    return sys.executable, ["-m", CLI_MODULE, "mcp"]


def mcp_servers_json(identity: Identity, command: str, args: list[str]) -> str:
    """The `mcpServers` entry Claude Desktop and LM Studio use."""
    entry = {"mcpServers": {identity.app_id: {"command": command, "args": args}}}
    return json.dumps(entry, indent=2)


def claude_code_command(identity: Identity, command: str, args: list[str]) -> str:
    parts = ["claude", "mcp", "add", identity.app_id, "--scope", "user", "--", command, *args]
    return " ".join(f'"{p}"' if " " in p else p for p in parts)


def open_webui_text(url: str | None, token: str) -> str:
    lines = [f"URL: {url or ''}", f"Authorization: Bearer {token}"]  # glossary: ok
    return "\n".join(lines)


def snippet(
    client: Client, identity: Identity, url: str | None, token: str, *, frozen: bool | None = None
) -> str:
    command, args = cli_command(identity, frozen=frozen)
    if client is Client.CLAUDE_CODE:
        return claude_code_command(identity, command, args)
    if client is Client.OPEN_WEBUI:
        return open_webui_text(url, token)
    return mcp_servers_json(identity, command, args)


def url_and_token(url: str | None, token: str) -> str:
    return open_webui_text(url, token)


class Host(Protocol):
    @property
    def url(self) -> str | None: ...
    @property
    def port(self) -> int | None: ...
    def token(self) -> str: ...
    def rotate_token(self) -> str: ...
    def stop(self) -> None: ...


class Supervisor(Protocol):
    def start(self) -> None: ...
    def stop(self) -> None: ...


HostFactory = Callable[[HostConfig, Callable[[int | None], None]], tuple[Any, Supervisor]]


class AiHost:
    """Starts, stops and rebuilds the HTTP host to match the settings. A controller
    listener: every status refresh (and every Options apply) re-checks the settings."""

    def __init__(
        self,
        settings: SettingsStore,
        factory: HostFactory,
        on_port: Callable[[int | None], None] = lambda _p: None,
    ) -> None:
        self.settings = settings
        self.factory = factory
        self.on_port = on_port
        self.config: HostConfig | None = None
        self.host: Any = None
        self.supervisor: Supervisor | None = None
        self.port: int | None = None

    def apply(self) -> None:
        want = wanted(self.settings)
        if want == self.config and (want is None or self.host is not None):
            return
        self.stop()
        if want is None:
            return
        try:
            self.host, self.supervisor = self.factory(want, self._port_changed)
            self.supervisor.start()
            self.config = want
        except Exception:
            log.exception("could not start the AI access server")
            self.host = self.supervisor = None
            self.config = None

    def _port_changed(self, port: int | None) -> None:
        self.port = port
        self.on_port(port)

    def stop(self) -> None:
        if self.supervisor is not None:
            try:
                self.supervisor.stop()
            except Exception:
                log.exception("could not stop the AI access server")
        self.host = self.supervisor = None
        self.config = None
        if self.port is not None:
            self._port_changed(None)

    def url(self) -> str | None:
        return getattr(self.host, "url", None) if self.host is not None else None

    def token(self) -> str:
        return str(self.host.token()) if self.host is not None else ""

    def rotate_token(self) -> str:
        return str(self.host.rotate_token()) if self.host is not None else ""

    # controller listener
    def status_changed(self) -> None:
        self.apply()

    def progress_changed(self) -> None:
        pass

    def message(self, msg: object) -> None:
        pass


def lane_i_factory(store: Any, identity: Identity, local_appdata: str | None = None) -> HostFactory:
    """The real host: lane I's HttpHost and HttpSupervisor over a read-only reader."""

    def make(cfg: HostConfig, on_change: Callable[[int | None], None]) -> tuple[Any, Supervisor]:
        from tallyport.mcp.http import HttpHost, HttpSupervisor
        from tallyport.mcp.server import build_server, reader_opener

        opener = reader_opener(store, path=identity.database_path(local_appdata), ident=identity)
        host = HttpHost(
            build_server(opener, ident=identity),
            store,
            port=cfg.port,
            allow_other_devices=cfg.allow_other_devices,
            ident=identity,
        )
        return host, HttpSupervisor(host, on_change=on_change)

    return make
