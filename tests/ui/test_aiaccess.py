# SPDX-License-Identifier: Apache-2.0
"""AI access: settings to host, set-up snippets, and a loopback-only real host."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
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


class FakeHost:
    def __init__(self, cfg: ai.HostConfig) -> None:
        self.cfg = cfg
        self.url = f"http://127.0.0.1:{cfg.port}/mcp"
        self.tok = "t1"

    def token(self) -> str:
        return self.tok

    def rotate_token(self) -> str:
        self.tok = "t2"
        return self.tok


class FakeSupervisor:
    def __init__(self, on_change: Any, port: int) -> None:
        self.on_change, self.port = on_change, port
        self.running = False

    def start(self) -> None:
        self.running = True
        self.on_change(self.port)

    def stop(self) -> None:
        self.running = False


def test_host_follows_settings() -> None:
    s = MemorySettings()
    made: list[tuple[ai.HostConfig, FakeSupervisor]] = []
    ports: list[int | None] = []

    def factory(cfg: ai.HostConfig, on_change: Any) -> tuple[Any, Any]:
        sup = FakeSupervisor(on_change, cfg.port)
        made.append((cfg, sup))
        return FakeHost(cfg), sup

    h = ai.AiHost(s, factory, ports.append)
    assert h.url() is None and h.token() == "" and h.rotate_token() == ""
    h.status_changed()
    assert len(made) == 1 and made[0][1].running and h.port == 47815
    assert h.url() == "http://127.0.0.1:47815/mcp" and h.token() == "t1"
    assert h.rotate_token() == "t2"
    h.apply()
    assert len(made) == 1  # nothing changed, nothing rebuilt
    s.set("ai.http_port", 5000)
    h.apply()
    assert len(made) == 2 and not made[0][1].running and made[1][1].running
    s.set("ai.allow_other_devices", True)
    h.apply()
    assert len(made) == 3 and made[2][0].allow_other_devices
    s.set("ai.http_enabled", False)
    h.apply()
    assert not made[2][1].running and h.url() is None and ports[-1] is None
    s.set("ai.http_enabled", True)
    s.set("ai.enabled", False)  # AI access off: no host either
    h.apply()
    assert len(made) == 3
    h.progress_changed()
    h.message("x")


def test_host_start_failure() -> None:
    def factory(cfg: ai.HostConfig, on_change: Any) -> tuple[Any, Any]:
        raise OSError("port")

    h = ai.AiHost(MemorySettings(), factory)
    h.apply()
    assert h.host is None and h.config is None


def test_real_host_on_loopback(tmp_path: Path) -> None:
    pytest.importorskip(ai.__name__.split(".")[0] + ".mcp.http")
    s = MemorySettings({"ai.http_port": 0})  # an ephemeral loopback port
    got = threading.Event()
    h = ai.AiHost(
        s, ai.lane_i_factory(MemorySecretStore(), IDENT, str(tmp_path)), lambda _p: got.set()
    )
    h.apply()
    try:
        assert got.wait(10)
        url = h.url()
        assert url is not None and url.startswith("http://127.0.0.1:")
        assert len(h.token()) > 20
        req = urllib.request.Request(url, data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=5)
        assert err.value.code in (401, 403)  # no token, no data
    finally:
        h.stop()
    assert h.url() is None
