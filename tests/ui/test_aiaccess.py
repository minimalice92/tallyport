# SPDX-License-Identifier: Apache-2.0
"""AI access: settings to host, set-up snippets, and a loopback-only real host."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tallyport.branding import Identity
from tallyport.testing.fakes import MemorySecretStore
from tallyport.ui import aiaccess as ai

from .conftest import MemorySettings

IDENT = Identity("uitest", "Test App")


def test_wanted() -> None:
    assert ai.wanted(MemorySettings()) == ai.HostConfig(47815, False)
    assert ai.wanted(MemorySettings({"ai.enabled": False})) is None
    assert ai.wanted(MemorySettings({"ai.http_enabled": False})) is None
    cfg = ai.wanted(MemorySettings({"ai.http_port": 5000, "ai.allow_other_devices": True}))
    assert cfg == ai.HostConfig(5000, True)

    class Broken(MemorySettings):
        def get(self, key: str) -> Any:
            raise KeyError(key)

    assert ai.wanted(Broken()) is None


def test_snippets() -> None:
    cmd, args = ai.cli_command(IDENT, frozen=True)
    assert cmd.endswith("uitest-cli.exe") and args == ["mcp"]
    _src_cmd, src_args = ai.cli_command(IDENT, frozen=False)
    assert src_args[-2:] == [ai.CLI_MODULE, "mcp"]
    desktop = json.loads(ai.snippet(ai.Client.CLAUDE_DESKTOP, IDENT, None, "", frozen=True))
    assert desktop["mcpServers"]["uitest"] == {"command": cmd, "args": ["mcp"]}
    assert ai.snippet(ai.Client.LM_STUDIO, IDENT, None, "", frozen=True) == json.dumps(
        desktop, indent=2
    )
    code = ai.claude_code_command(IDENT, r"C:\Program Files\x\uitest-cli.exe", ["mcp"])
    assert code == r'claude mcp add uitest --scope user -- "C:\Program Files\x\uitest-cli.exe" mcp'
    web = ai.snippet(ai.Client.OPEN_WEBUI, IDENT, "http://127.0.0.1:1/mcp", "tok")
    assert "http://127.0.0.1:1/mcp" in web and "Bearer tok" in web


class FakeChild:
    def __init__(self, on_change: Any) -> None:
        self.on_change = on_change
        self.running = False
        self.restarts = 0
        self.port: int | None = None

    @property
    def url(self) -> str | None:
        return None if self.port is None else f"http://127.0.0.1:{self.port}/mcp"

    def start(self) -> None:
        self.running = True
        self.port = 47815
        self.on_change(self.port)

    def restart(self) -> None:
        self.restarts += 1

    def stop(self) -> None:
        self.running = False
        self.port = None


class FakeTokens:
    def __init__(self) -> None:
        self.tok = "t1"

    def load(self) -> str:
        return self.tok

    def rotate(self) -> str:
        self.tok = "t2"
        return self.tok


def test_child_follows_settings() -> None:
    s = MemorySettings()
    made: list[FakeChild] = []
    ports: list[int | None] = []

    def factory(on_change: Any) -> FakeChild:
        made.append(FakeChild(on_change))
        return made[-1]

    h = ai.AiHost(s, factory, FakeTokens(), ports.append)
    assert h.url() is None
    h.status_changed()
    assert len(made) == 1 and made[0].running and h.port == 47815
    assert h.url() == "http://127.0.0.1:47815/mcp" and h.token() == "t1"
    h.apply()
    assert len(made) == 1 and made[0].restarts == 0  # nothing changed
    s.set("ai.http_port", 5000)
    h.apply()
    assert len(made) == 1 and made[0].restarts == 1  # the child reads the new port
    s.set("ai.allow_other_devices", True)
    h.apply()
    assert made[0].restarts == 2
    assert h.rotate_token() == "t2" and made[0].restarts == 3  # new token: restart
    s.set("ai.http_enabled", False)
    h.apply()
    assert not made[0].running and h.url() is None and ports[-1] is None
    s.set("ai.http_enabled", True)
    s.set("ai.enabled", False)  # AI access off: no child either
    h.apply()
    assert len(made) == 1 and h.child is None
    assert h.rotate_token() == "t2"  # no child to restart
    h.progress_changed()
    h.message("x")


def test_child_start_failure() -> None:
    def factory(on_change: Any) -> Any:
        raise OSError("cli missing")

    h = ai.AiHost(MemorySettings(), factory, FakeTokens())
    h.apply()
    assert h.child is None and h.config is None

    class Stubborn(FakeChild):
        def stop(self) -> None:
            raise OSError("gone")

    h2 = ai.AiHost(MemorySettings(), Stubborn, FakeTokens())
    h2.apply()
    h2.stop()  # only logged
    assert h2.child is None


def test_tray_never_enables_the_heap_cap() -> None:
    """R8: the MCP heap cap is process-wide; only the CLI child may turn it on."""
    data = pytest.importorskip(ai.__name__.split(".")[0] + ".mcp.data")
    store = MemorySecretStore()
    tokens = ai.Tokens(store, IDENT)
    made: list[FakeChild] = []

    def factory(on_change: Any) -> FakeChild:
        made.append(FakeChild(on_change))
        return made[-1]

    h = ai.AiHost(MemorySettings(), factory, tokens)
    h.apply()
    first = h.token()
    assert len(first) > 20 and h.token() == first  # stored, then reused
    assert h.rotate_token() != first
    h.stop()
    assert data.heap_cap_enabled() is False
    ai.lane_i_factory(IDENT)  # building the factory starts nothing
    assert data.heap_cap_enabled() is False
