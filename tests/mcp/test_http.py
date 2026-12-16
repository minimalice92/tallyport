# SPDX-License-Identifier: Apache-2.0
"""The Streamable HTTP transport: token, loopback, Host and Origin checks, the
hosting API and the supervisor (plan: AI access, Safety)."""

from __future__ import annotations

import http.client
import json
import socket
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import identity
from tallyport.mcp import http as mcp_http
from tallyport.mcp import protocol
from tallyport.mcp.server import build_server, reader_opener
from tallyport.secrets.scrubber import default_scrubber
from tallyport.testing.fakes import MemorySecretStore

from .conftest import NOW, fixture_store


@pytest.fixture
def host(master_db: Path) -> Iterator[mcp_http.HttpHost]:
    store = fixture_store()
    server = build_server(reader_opener(store, path=master_db), clock=lambda: NOW)
    h = mcp_http.HttpHost(server, store, port=0)
    h.start()
    yield h
    h.stop()


def call(
    host: mcp_http.HttpHost,
    body: Any = None,
    *,
    method: str = "POST",
    path: str = "/mcp",
    headers: dict[str, str] | None = None,
    token: str | None = "default",
    raw: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", host.port or 0, timeout=10)
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token == "default":
        token = host.token()
    if token is not None:
        h["Authorization"] = f"Bearer {token}"
    h.update(headers or {})
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    conn.request(method, path, body=data, headers=h)
    resp = conn.getresponse()
    out = resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    conn.close()
    return out


def req(i: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}


def test_a_full_session(host: mcp_http.HttpHost) -> None:
    assert host.url == f"http://127.0.0.1:{host.port}/mcp"
    status, headers, body = call(host, req(1, "initialize", {"protocolVersion": "2025-06-18"}))
    assert status == 200 and headers["content-type"] == "application/json"
    assert json.loads(body)["result"]["protocolVersion"] == "2025-06-18"
    status, _, body = call(host, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert status == 202 and body == b""
    status, _, body = call(
        host,
        req(2, "tools/call", {"name": "accounts"}),
        headers={"MCP-Protocol-Version": "2025-06-18"},
    )
    result = json.loads(body)["result"]
    assert status == 200 and not result["isError"] and "Household" in result["content"][0]["text"]


@pytest.mark.parametrize("token", [None, "wrong", ""])
def test_the_token_is_required(host: mcp_http.HttpHost, token: str | None) -> None:
    status, headers, _ = call(host, req(1, "ping"), token=token)
    assert status == 401 and headers["www-authenticate"].startswith("Bearer")
    status, _, _ = call(host, req(1, "ping"), headers={"Authorization": f"Basic {host.token()}"})
    assert status == 401


def test_rotating_the_token(host: mcp_http.HttpHost) -> None:
    old = host.token()
    new = host.rotate_token()
    assert new != old and host.store.get(identity().cred_mcp_token) == new
    assert call(host, req(1, "ping"), token=old)[0] == 401
    assert call(host, req(1, "ping"), token=new)[0] == 200
    assert new not in default_scrubber().scrub(f"token {new}")


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"Origin": "https://evil.example"}, 403),
        ({"Origin": "http://localhost.evil.example"}, 403),
        ({"Origin": "null"}, 403),
        ({"Origin": "http://localhost:6274"}, 200),
        ({"Origin": "http://127.0.0.1:3000"}, 200),
        ({"Host": "evil.example"}, 403),
        ({"Host": "attacker.example:47815"}, 403),
        ({"Host": "localhost:47815"}, 200),
        ({"MCP-Protocol-Version": "1999-01-01"}, 400),
        ({"Content-Type": "text/plain"}, 415),
        ({"Accept": "text/html"}, 406),
    ],
)
def test_request_checks(host: mcp_http.HttpHost, headers: dict[str, str], status: int) -> None:
    assert call(host, req(1, "ping"), headers=headers)[0] == status


def test_methods_paths_and_bodies(host: mcp_http.HttpHost) -> None:
    assert call(host, method="GET")[0] == 405
    assert call(host, method="DELETE")[0] == 405
    assert call(host, method="GET", token=None)[0] == 401  # token checked first
    assert call(host, req(1, "ping"), path="/other")[0] == 404
    status, _, body = call(host, raw=b"{nope")
    assert status == 200 and json.loads(body)["error"]["code"] == protocol.PARSE_ERROR
    status, _, body = call(host, raw=b"\xff\xfe")
    assert json.loads(body)["error"]["code"] == protocol.PARSE_ERROR
    status, _, body = call(host, raw=b'[{"jsonrpc":"2.0","id":1,"method":"ping"}]')
    assert json.loads(body)["error"]["code"] == protocol.INVALID_REQUEST


def test_oversized_and_unsized_bodies(host: mcp_http.HttpHost) -> None:
    sock = socket.create_connection(("127.0.0.1", host.port or 0), timeout=10)
    sock.sendall(
        b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
        + f"Authorization: Bearer {host.token()}\r\n".encode()
        + f"Content-Length: {protocol.MAX_MESSAGE_BYTES + 1}\r\n\r\n".encode()
    )
    assert sock.recv(64).startswith(b"HTTP/1.1 413")
    sock.close()
    sock = socket.create_connection(("127.0.0.1", host.port or 0), timeout=10)
    sock.sendall(
        b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
        + f"Authorization: Bearer {host.token()}\r\n\r\n".encode()
    )
    assert sock.recv(64).startswith(b"HTTP/1.1 411")
    sock.close()


def test_listens_on_loopback_only_by_default(host: mcp_http.HttpHost) -> None:
    assert host._httpd is not None
    assert host._httpd.server_address[0] == mcp_http.LOOPBACK


def test_other_devices_skip_the_host_check_but_keep_the_token(master_db: Path) -> None:
    store = fixture_store()
    h = mcp_http.HttpHost(
        build_server(reader_opener(store, path=master_db)), store, port=0, allow_other_devices=True
    )
    h.start()
    try:
        assert h._httpd is not None and h._httpd.server_address[0] == mcp_http.ANY_ADDRESS
        assert call(h, req(1, "ping"), headers={"Host": "192.168.1.20:47815"})[0] == 200
        assert call(h, req(1, "ping"), token=None)[0] == 401
    finally:
        h.stop()


def test_token_is_created_once_and_kept() -> None:
    store = MemorySecretStore()
    first = mcp_http.load_or_create_token(store)
    assert len(first) >= 40 and store.get(identity().cred_mcp_token) == first
    assert mcp_http.load_or_create_token(store) == first
    assert default_scrubber().scrub(f"x {first} y") != f"x {first} y"


def test_busy_port_moves_to_the_next_free_one(master_db: Path) -> None:
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()
    busy = blocker.getsockname()[1]
    store = fixture_store()
    h = mcp_http.HttpHost(build_server(reader_opener(store, path=master_db)), store, port=busy)
    try:
        port = h.start()
        assert port != busy and busy < port < busy + mcp_http.PORT_TRIES
        assert h.start() == port  # already running
    finally:
        h.stop()
        blocker.close()
    one = mcp_http.HttpHost(build_server(reader_opener(store)), store, port=busy, port_tries=1)
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", busy))
    blocker.listen()
    try:
        with pytest.raises(mcp_http.PortUnavailable):
            one.start()
    finally:
        blocker.close()


def test_stop_and_restart(host: mcp_http.HttpHost) -> None:
    assert host.running
    host.stop()
    assert not host.running and host.port is None and host.url is None
    host.stop()  # twice is fine
    host.start()
    assert host.running and call(host, req(1, "ping"))[0] == 200


def test_supervisor_restarts_with_backoff_and_reports_ports(master_db: Path) -> None:
    store = fixture_store()
    h = mcp_http.HttpHost(build_server(reader_opener(store, path=master_db)), store, port=0)
    seen: list[int | None] = []
    sup = mcp_http.HttpSupervisor(h, on_change=seen.append, sleep=lambda s: None)
    try:
        assert sup.step() == sup.check_every_s and h.running and seen == [h.port]
        assert sup.step() == sup.check_every_s  # healthy: nothing to do
        h.stop()  # the server died
        sup.step()
        assert h.running and len(seen) in (1, 2)
    finally:
        h.stop()

    class Failing(mcp_http.HttpHost):
        def start(self) -> int:
            raise OSError("no")

    bad = Failing(build_server(reader_opener(store)), store, port=0)
    seen.clear()
    sup = mcp_http.HttpSupervisor(bad, on_change=seen.append, max_backoff_s=10)
    waits = [sup.step() for _ in range(6)]
    assert waits == [2.0, 4.0, 8.0, 10.0, 10.0, 10.0] and seen == [None]


def test_supervisor_thread(master_db: Path) -> None:
    store = fixture_store()
    h = mcp_http.HttpHost(build_server(reader_opener(store, path=master_db)), store, port=0)
    sup = mcp_http.HttpSupervisor(h, check_every_s=0.01)
    sup.start()
    try:
        for _ in range(500):
            if h.running:
                break
            time.sleep(0.01)
        assert h.running
    finally:
        sup.stop()
    assert not h.running


def test_connection_limit_and_deadline(master_db: Path) -> None:
    store = fixture_store()
    h = mcp_http.HttpHost(
        build_server(reader_opener(store, path=master_db)),
        store,
        port=0,
        max_connections=2,
        request_deadline_s=0.5,
    )
    h.start()
    idle = [socket.create_connection(("127.0.0.1", h.port or 0), timeout=5) for _ in range(2)]
    try:
        time.sleep(0.1)
        extra = socket.create_connection(("127.0.0.1", h.port or 0), timeout=5)
        assert extra.recv(64).startswith(b"HTTP/1.1 503")  # refused at once, not queued
        extra.close()
        # A client trickling bytes is cut off at the deadline, freeing its slot.
        idle[0].sendall(b"POST /mcp HTTP/1.1\r\n")
        time.sleep(0.8)
        assert idle[0].recv(64) == b""
        assert call(h, req(1, "ping"))[0] == 200
    finally:
        for s in idle:
            s.close()
        h.stop()


def test_many_half_open_requests_hold_few_threads(master_db: Path) -> None:
    import threading

    store = fixture_store()
    h = mcp_http.HttpHost(build_server(reader_opener(store, path=master_db)), store, port=0)
    h.start()
    before = threading.active_count()
    socks = [socket.create_connection(("127.0.0.1", h.port or 0), timeout=5) for _ in range(60)]
    try:
        time.sleep(0.3)
        assert threading.active_count() - before <= 2 * mcp_http.MAX_CONNECTIONS + 2
    finally:
        for s in socks:
            s.close()
        h.stop()


@pytest.mark.parametrize("length", ["١٢", "+5", "-1", "1e3", "9" * 12])
def test_content_length_is_strict(host: mcp_http.HttpHost, length: str) -> None:
    sock = socket.create_connection(("127.0.0.1", host.port or 0), timeout=10)
    sock.sendall(
        b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
        + f"Authorization: Bearer {host.token()}\r\n".encode()
        + f"Content-Length: {length}\r\n\r\n".encode()
    )
    assert sock.recv(64).startswith((b"HTTP/1.1 411", b"HTTP/1.1 400"))
    sock.close()


def test_token_store_failure_is_503(master_db: Path) -> None:
    store = fixture_store()
    h = mcp_http.HttpHost(build_server(reader_opener(store, path=master_db)), store, port=0)
    h.start()
    token = h.token()
    try:
        with h._lock:
            h._token = ""
        store.unavailable = True
        assert call(h, req(1, "ping"), token=token)[0] == 503
    finally:
        store.unavailable = False
        h.stop()
