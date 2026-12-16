# SPDX-License-Identifier: Apache-2.0
"""Acceptance (plan: AI access): killing the HTTP server, locking the database,
deleting the key or feeding malformed JSON never crashes the client session; each
returns a clear message. Also every protocol revision over both transports, with a
plain standard-library client."""

from __future__ import annotations

import http.client
import io
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import identity
from tallyport.mcp import http as mcp_http
from tallyport.mcp import protocol, stdio
from tallyport.mcp.server import build_server, reader_opener
from tallyport.storage.cipher import open_encrypted
from tallyport.testing import fixture_db

from .conftest import NOW, MakeToolbox, fixture_store


def post(host: mcp_http.HttpHost, port: int, body: bytes) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request(
            "POST",
            "/mcp",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {host.token()}",
            },
        )
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def rpc(i: int, method: str, params: dict[str, Any] | None = None) -> bytes:
    return json.dumps(
        {"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}
    ).encode()


def tool_text(raw: bytes) -> tuple[bool, str]:
    result = json.loads(raw)["result"]
    return result["isError"], result["content"][0]["text"]


@pytest.mark.parametrize("version", protocol.SUPPORTED_VERSIONS)
def test_every_revision_over_http_and_stdio(master_db: Path, version: str) -> None:
    store = fixture_store()
    server = build_server(reader_opener(store, path=master_db), clock=lambda: NOW)
    session = [
        rpc(1, "initialize", {"protocolVersion": version, "capabilities": {}}),
        rpc(2, "tools/list"),
        *[
            rpc(10 + n, "tools/call", {"name": t["name"]})
            for n, t in enumerate(server.backend.tool_definitions())
        ],
        rpc(3, "resources/list"),
        rpc(4, "resources/read", {"uri": f"{identity().app_id}://catalog"}),
        rpc(5, "ping"),
    ]
    out = io.BytesIO()
    stdio.serve(server, io.BytesIO(b"\n".join(session) + b"\n"), out)
    stdio_replies = [json.loads(x) for x in out.getvalue().splitlines()]
    host = mcp_http.HttpHost(server, store, port=0)
    port = host.start()
    try:
        http_replies = []
        for body in session:
            status, raw = post(host, port, body)
            assert status == 200
            http_replies.append(json.loads(raw))
    finally:
        host.stop()
    for replies in (stdio_replies, http_replies):
        assert replies[0]["result"]["protocolVersion"] == version
        assert all("error" not in r for r in replies)
        calls = [r for r in replies if isinstance(r["id"], int) and r["id"] >= 10]
        assert len(calls) == 9 and not any(r["result"]["isError"] for r in calls)


def test_killing_the_http_server_mid_session(master_db: Path) -> None:
    store = fixture_store()
    host = mcp_http.HttpHost(build_server(reader_opener(store, path=master_db)), store, port=0)
    port = host.start()
    assert post(host, port, rpc(1, "ping"))[0] == 200
    host.stop()
    with pytest.raises(OSError):
        post(host, port, rpc(2, "ping"))  # the client sees a refused connection, no hang
    sup = mcp_http.HttpSupervisor(host, sleep=lambda s: None)
    sup.step()  # the tray's supervisor brings it back
    try:
        assert host.port is not None
        assert post(host, host.port, rpc(3, "ping"))[0] == 200
    finally:
        host.stop()


def test_locked_database_deleted_key_and_bad_json_in_one_session(
    make_toolbox: MakeToolbox,
) -> None:
    _, path, store = make_toolbox()
    server = build_server(reader_opener(store, path=path), clock=lambda: NOW)
    host = mcp_http.HttpHost(server, store, port=0)
    port = host.start()
    try:
        # 1. Malformed JSON: an error reply, the session carries on.
        status, raw = post(host, port, b'{"jsonrpc": "2.0", "id": 1, "method": ')
        assert status == 200 and json.loads(raw)["error"]["code"] == protocol.PARSE_ERROR
        # 2. The database locked by a writer: a plain "busy" message after the timeout.
        writer = open_encrypted(path, fixture_db.FIXTURE_KEY)
        writer.execute("PRAGMA locking_mode = EXCLUSIVE")
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("UPDATE account_keys SET nickname = nickname")
        try:
            is_error, text = tool_text(
                post(host, port, rpc(2, "tools/call", {"name": "accounts"}))[1]
            )
            assert is_error and "updating the data" in text
        finally:
            writer.execute("ROLLBACK")
            writer.close()
        is_error, _ = tool_text(post(host, port, rpc(3, "tools/call", {"name": "accounts"}))[1])
        assert not is_error  # recovered on the next request
        # 3. The database key deleted: "needs attention", and back once it returns.
        key = store.get(identity().cred_db_key)
        assert key is not None
        store.delete(identity().cred_db_key)
        is_error, text = tool_text(post(host, port, rpc(4, "tools/call", {"name": "status"}))[1])
        assert is_error and "needs attention: open the app" in text
        assert json.loads(post(host, port, rpc(5, "ping"))[1])["result"] == {}
        store.set(identity().cred_db_key, key)
        is_error, _ = tool_text(post(host, port, rpc(6, "tools/call", {"name": "status"}))[1])
        assert not is_error
    finally:
        host.stop()


def test_concurrent_http_clients(master_db: Path) -> None:
    store = fixture_store()
    host = mcp_http.HttpHost(build_server(reader_opener(store, path=master_db)), store, port=0)
    port = host.start()
    failures: list[int] = []

    def client(n: int) -> None:
        for i in range(5):
            status, raw = post(host, port, rpc(i, "tools/call", {"name": "spending"}))
            if status != 200 or json.loads(raw)["result"]["isError"]:
                failures.append(n)

    threads = [threading.Thread(target=client, args=(n,)) for n in range(4)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        host.stop()
    assert failures == []


def test_hostile_json_keeps_both_sessions_alive(master_db: Path) -> None:
    store = fixture_store()
    server = build_server(reader_opener(store, path=master_db), clock=lambda: NOW)
    nested = b"[" * 200_000
    surrogate = b'{"jsonrpc":"2.0","id":1,"method":"\\ud800"}'
    out = io.BytesIO()
    stdio.serve(server, io.BytesIO(b"\n".join([nested, surrogate, rpc(2, "ping")]) + b"\n"), out)
    replies = [json.loads(x) for x in out.getvalue().splitlines()]
    assert [r.get("error", {}).get("code") for r in replies] == [
        protocol.PARSE_ERROR,
        protocol.METHOD_NOT_FOUND,
        None,
    ]
    host = mcp_http.HttpHost(server, store, port=0)
    port = host.start()
    try:
        for body in (nested, surrogate):
            status, raw = post(host, port, body)
            assert status == 200 and "error" in json.loads(raw)
        assert json.loads(post(host, port, rpc(3, "ping"))[1])["result"] == {}
    finally:
        host.stop()
