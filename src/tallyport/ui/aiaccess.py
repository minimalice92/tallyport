# SPDX-License-Identifier: Apache-2.0
"""AI access (F35, M11): the tray supervises lane I's HTTP server, which runs as its
own process (`<app-id>-cli mcp-http`), and Options offers the set-up text for each
AI app. The server reads ai.hidden_groups, ai.allow_sql and ai.enabled on every
request; the tray only starts, restarts or stops the child when ai.enabled,
ai.http_enabled, ai.http_port or ai.allow_other_devices change, or after a new
token. The token lives in Credential Manager (lane I), shown masked until revealed.
The tray never enables the MCP heap cap: it is process-wide."""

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


class Child(Protocol):
    """lane I's HttpChild: `<cli> mcp-http` in its own process (R8), supervised."""

    @property
    def url(self) -> str | None: ...
    @property
    def port(self) -> int | None: ...
    def start(self) -> None: ...
    def restart(self) -> None: ...
    def stop(self) -> None: ...


ChildFactory = Callable[[Callable[[int | None], None]], Child]


class AiHost:
    """Starts, restarts and stops the HTTP child to match the settings. The server
    runs in its own process, never in the tray (a SQLite heap cap there is process-wide
    and would starve the tray's own writes). A controller listener: every status refresh
    and every Options apply re-checks the settings. The child reads the port and
    allow-other-devices itself, so a change of either means a restart."""

    def __init__(
        self,
        settings: SettingsStore,
        factory: ChildFactory,
        tokens: Tokens,
        on_port: Callable[[int | None], None] = lambda _p: None,
    ) -> None:
        self.settings = settings
        self.factory = factory
        self.tokens = tokens
        self.on_port = on_port
        self.config: HostConfig | None = None
        self.child: Child | None = None
        self.port: int | None = None
        self.suspended = False  # off while the database key changes (review R5)

    def apply(self) -> None:
        if self.suspended:
            return
        want = wanted(self.settings)
        if want is None:
            self.stop()
            return
        if self.child is None:
            try:
                self.child = self.factory(self._port_changed)
                self.child.start()
            except Exception:
                log.exception("could not start the AI access server")
                self.child = None
                return
        elif want != self.config:
            self.child.restart()  # new port or network setting
        self.config = want

    def _port_changed(self, port: int | None) -> None:
        self.port = port
        self.on_port(port)

    def stop(self) -> None:
        child, self.child = self.child, None
        self.config = None
        if child is not None:
            try:
                child.stop()
            except Exception:
                log.exception("could not stop the AI access server")
        if self.port is not None:
            self._port_changed(None)

    def suspend(self) -> None:
        """Stop the child and keep it stopped (its reader holds the database open)
        until resume(); settings changes meanwhile are applied then."""
        self.suspended = True
        self.stop()

    def resume(self) -> None:
        self.suspended = False
        self.apply()

    def url(self) -> str | None:
        return self.child.url if self.child is not None else None

    def token(self) -> str:
        return self.tokens.load()

    def rotate_token(self) -> str:
        token = self.tokens.rotate()
        if self.child is not None:
            self.child.restart()  # the child loads the token when it starts
        return token

    # controller listener
    def status_changed(self) -> None:
        self.apply()

    def progress_changed(self) -> None:
        pass

    def message(self, msg: object) -> None:
        pass


class Tokens:
    """The bearer token in Credential Manager, through lane I's helpers."""

    def __init__(self, store: Any, identity: Identity) -> None:
        self.store = store
        self.identity = identity

    def load(self) -> str:
        from tallyport.mcp.http import load_or_create_token

        return load_or_create_token(self.store, self.identity)

    def rotate(self) -> str:
        from tallyport.mcp.http import rotate_token

        return rotate_token(self.store, self.identity)


def lane_i_factory(identity: Identity, local_appdata: str | None = None) -> ChildFactory:
    """The real child: lane I's HttpChild running `<app-id>-cli mcp-http`."""

    def make(on_change: Callable[[int | None], None]) -> Child:
        from tallyport.mcp.child import HttpChild

        return HttpChild(ident=identity, local_appdata=local_appdata, on_change=on_change)

    return make
