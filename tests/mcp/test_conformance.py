# SPDX-License-Identifier: Apache-2.0
"""Conformance with the official MCP Python SDK as the reference client (D11), over
both transports. The SDK is a CI test dependency only, never a runtime one (rule 24);
these tests skip when it isn't installed. Every protocol revision is also covered
without the SDK in test_resilience.py."""

from __future__ import annotations

import contextlib
import os
import sys
import textwrap
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import identity
from tallyport.cli import main as cli_main
from tallyport.mcp import http as mcp_http
from tallyport.mcp import protocol
from tallyport.mcp.server import build_server, reader_opener
from tallyport.testing import fixture_db
from tallyport.testing.fakes import MemorySecretStore

from .conftest import NOW, fixture_store, set_settings

mcp = pytest.importorskip("mcp")
anyio = pytest.importorskip("anyio")

from mcp.client.stdio import stdio_client  # noqa: E402

from mcp import ClientSession, StdioServerParameters  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def sql_db(master_db: Path, tmp_path: Path) -> Path:
    path = tmp_path / "sql.sqlcipher"
    path.write_bytes(master_db.read_bytes())
    set_settings(path, {"ai.allow_sql": True})
    return path


def g(obj: Any, camel: str) -> Any:
    """SDK 1.x models use camelCase attributes, 2.x snake_case."""
    snake = "".join("_" + c.lower() if c.isupper() else c for c in camel)
    return getattr(obj, snake) if hasattr(obj, snake) else getattr(obj, camel)


async def exercise(session: Any) -> None:
    init = await session.initialize()
    assert g(init, "protocolVersion") in protocol.SUPPORTED_VERSIONS
    assert g(init, "serverInfo").name == identity().app_id
    listed = await session.list_tools()
    names = [t.name for t in listed.tools]
    assert names[:2] == ["status", "spending"] and "sql" in names and len(names) == 10
    for name in names:
        args = {"query": "SELECT COUNT(*) AS n FROM v_accounts"} if name == "sql" else {}
        result = await session.call_tool(name, args)
        assert not g(result, "isError"), (name, result.content)
        assert result.content[0].type == "text"
        assert len(result.content[0].text) <= 8000
    bad = await session.call_tool("transactions", {"from": "not a date"})
    assert g(bad, "isError")
    resources = await session.list_resources()
    first = resources.resources[0]
    read = await session.read_resource(first.uri)
    assert "v_transactions" in read.contents[0].text
    await session.send_ping()


def test_sdk_client_over_stdio(sql_db: Path, tmp_path: Path) -> None:
    launcher = tmp_path / "launch.py"
    launcher.write_text(
        textwrap.dedent(
            f"""
            from pathlib import Path
            from {identity.__module__} import identity
            from {fixture_db.__name__} import FIXTURE_KEY
            from {MemorySecretStore.__module__} import MemorySecretStore
            from {cli_main.__name__} import main
            s = MemorySecretStore({{identity().cred_db_key: FIXTURE_KEY.hex()}})
            raise SystemExit(main(["mcp"], store=s, db_path=Path({str(sql_db)!r}),
                                  local_appdata={str(tmp_path)!r}))
            """
        ),
        encoding="utf-8",
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT)])}
    params = StdioServerParameters(command=sys.executable, args=[str(launcher)], env=env)

    async def run() -> None:
        with anyio.fail_after(60):
            async with (
                stdio_client(params) as (read, write),
                ClientSession(read, write) as session,
            ):
                await exercise(session)

    anyio.run(run)


@pytest.fixture
def host(sql_db: Path) -> Iterator[mcp_http.HttpHost]:
    store = fixture_store()
    h = mcp_http.HttpHost(
        build_server(reader_opener(store, path=sql_db), clock=lambda: NOW), store, port=0
    )
    h.start()
    yield h
    h.stop()


@contextlib.asynccontextmanager
async def http_session(url: str, headers: dict[str, str]) -> AsyncIterator[Any]:
    """A ClientSession over Streamable HTTP, for SDK 1.x and 2.x."""
    from mcp.client import streamable_http

    connect = getattr(streamable_http, "streamablehttp_client", None)
    if connect is not None:  # SDK 1.x
        async with (
            connect(url, headers=headers) as streams,
            ClientSession(streams[0], streams[1]) as session,
        ):
            yield session
        return
    import httpx2  # type: ignore[import-not-found]  # SDK 2.x's own HTTP client

    async with (
        httpx2.AsyncClient(headers=headers, timeout=30) as client,
        streamable_http.streamable_http_client(url, http_client=client) as streams,
        ClientSession(streams[0], streams[1]) as session,
    ):
        yield session


def test_sdk_client_over_streamable_http(host: mcp_http.HttpHost) -> None:
    headers = {"Authorization": f"Bearer {host.token()}"}

    async def run() -> None:
        with anyio.fail_after(60):
            async with http_session(host.url or "", headers) as session:
                await exercise(session)

    anyio.run(run)


def test_sdk_client_is_refused_without_the_token(host: mcp_http.HttpHost) -> None:
    async def run() -> None:
        with anyio.fail_after(30):
            async with http_session(host.url or "", {}) as session:
                await session.initialize()

    with pytest.raises(BaseException) as caught:
        anyio.run(run)
    assert (
        "401" in repr(caught.value)
        or "Unauthorized" in repr(caught.value)
        or isinstance(caught.value, BaseExceptionGroup)
    )
