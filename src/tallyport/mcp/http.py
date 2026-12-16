# SPDX-License-Identifier: Apache-2.0
"""The Streamable HTTP transport (plan: AI access, Safety). It runs in its own
process, `<cli> mcp-http`, which the tray starts and supervises with
`tallyport.mcp.child.HttpChild`; never host it inside the tray (R8 N1).

One endpoint, `POST /mcp`, answers each JSON-RPC request with one JSON response
(no server-initiated streams, so GET and DELETE return 405). Every request needs
the bearer token, which lives only in Credential Manager (`Identity.cred_mcp_token`).
The server listens on 127.0.0.1 only unless the user allows other devices; on
loopback it also checks the Host header, and any Origin header must be a loopback
origin, which blocks DNS-rebinding pages in a browser.

Inside the child process (`child.run_http_child`):

    host = HttpHost(build_server(reader_opener(store)), store, port=47815)
    host.start()          # -> the port in use (the next free one if 47815 is taken)
    host.url, host.port, host.running, host.token()
    host.rotate_token()   # new token, saved to Credential Manager, in force at once
    host.stop()
    HttpSupervisor(host, on_change=update_setup_text).start()   # restarts with backoff

Nothing here logs a request body, a result or the token.
"""

from __future__ import annotations

import contextlib
import hmac
import io
import logging
import secrets
import socket
import socketserver
import sys
import threading
import time
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Final
from urllib.parse import urlsplit

from tallyport.branding import Identity, identity
from tallyport.contracts.platform import SecretStore
from tallyport.mcp.protocol import MAX_MESSAGE_BYTES, SUPPORTED_VERSIONS, Server
from tallyport.secrets.scrubber import default_scrubber

log = logging.getLogger(__name__)

PATH: Final = "/mcp"
DEFAULT_PORT: Final = 47815
PORT_TRIES: Final = 20
LOOPBACK: Final = "127.0.0.1"
ANY_ADDRESS: Final = "0.0.0.0"  # noqa: S104 (only when the user allows other devices)
_LOOPBACK_HOSTS: Final = frozenset({"127.0.0.1", "localhost", "[::1]"})
REQUEST_TIMEOUT_S: Final = 10.0  # per socket read
REQUEST_DEADLINE_S: Final = 30.0  # a whole connection, however slowly it trickles in
MAX_CONNECTIONS: Final = 16
_BUSY_REPLY: Final = (
    b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
)
TOKEN_BYTES: Final = 32
POLL_S: Final = 0.05  # how quickly stop() takes effect


# --- the token ------------------------------------------------------------------------------


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def load_or_create_token(store: SecretStore, ident: Identity | None = None) -> str:
    """The stored bearer token; one is made and stored on first use."""
    ident = ident or identity()
    token = store.get(ident.cred_mcp_token)
    if not token:
        token = new_token()
        store.set(ident.cred_mcp_token, token)
    default_scrubber().register(token)
    return token


def rotate_token(store: SecretStore, ident: Identity | None = None) -> str:
    ident = ident or identity()
    token = new_token()
    store.set(ident.cred_mcp_token, token)
    default_scrubber().register(token)
    return token


# --- request handling -----------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    server: _HttpServer
    server_version = "mcp"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = REQUEST_TIMEOUT_S

    def log_message(self, format: str, *args: Any) -> None:
        pass  # the default writes to stderr; outcomes are logged in _finish instead

    def setup(self) -> None:
        super().setup()
        # Every read gets only the time left until the connection's deadline, so a
        # client trickling bytes can't hold a slot (the socket timeout alone resets
        # with each byte).
        deadline = time.monotonic() + self.server.host.request_deadline_s
        self.rfile = io.BufferedReader(_DeadlineReader(self.connection, deadline))

    def _finish(self, status: HTTPStatus, body: bytes = b"", ctype: str = "") -> None:
        self.send_response(status)
        if ctype:
            self.send_header("Content-Type", ctype)
        if status == HTTPStatus.UNAUTHORIZED:
            self.send_header("WWW-Authenticate", 'Bearer realm="mcp"')
        if status == HTTPStatus.METHOD_NOT_ALLOWED:
            self.send_header("Allow", "POST")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.close_connection = True  # one request per connection, then the slot is free
        self.end_headers()
        if body:
            self.wfile.write(body)
        if status >= 400:
            log.info("MCP HTTP %s %s -> %d", self.command, self.path[:32], status)

    def _error(self, status: HTTPStatus, text: str) -> None:
        self._drain()
        self._finish(status, text.encode("utf-8"), "text/plain; charset=utf-8")

    def _drain(self) -> None:
        """Read a declared body we won't use, so closing the connection doesn't reset it
        before the client reads the error (Windows sends RST on unread data)."""
        if getattr(self, "_drained", False):
            return
        self._drained = True
        length = _content_length(self.headers.get("Content-Length"))
        if length is not None and 0 < length <= MAX_MESSAGE_BYTES:
            with contextlib.suppress(OSError):
                self.rfile.read(length)

    def _guard(self) -> bool:
        """Host, Origin, path and token checks shared by every method."""
        host = self.server.host
        if not host.allow_other_devices:
            name = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
            if name not in _LOOPBACK_HOSTS:
                self._error(HTTPStatus.FORBIDDEN, "host not allowed")
                return False
        origin = self.headers.get("Origin")
        if origin is not None and not _loopback_origin(origin):
            self._error(HTTPStatus.FORBIDDEN, "origin not allowed")
            return False
        if urlsplit(self.path).path.rstrip("/") != PATH:
            self._error(HTTPStatus.NOT_FOUND, "not found")
            return False
        try:
            allowed = host.authorized(self.headers.get("Authorization"))
        except Exception as ex:  # the credential store can't be read right now
            log.warning("MCP HTTP token check failed: %s", type(ex).__name__)
            self._error(HTTPStatus.SERVICE_UNAVAILABLE, "token store unavailable; open the app")
            return False
        if not allowed:
            self._error(HTTPStatus.UNAUTHORIZED, "bearer token required")
            return False
        return True

    def do_GET(self) -> None:
        if self._guard():
            self._error(HTTPStatus.METHOD_NOT_ALLOWED, "this server offers no event stream")

    def do_DELETE(self) -> None:
        if self._guard():
            self._error(HTTPStatus.METHOD_NOT_ALLOWED, "this server keeps no sessions")

    def do_POST(self) -> None:
        if not self._guard():
            return
        version = self.headers.get("MCP-Protocol-Version")
        if version is not None and version not in SUPPORTED_VERSIONS:
            self._error(HTTPStatus.BAD_REQUEST, "unsupported MCP-Protocol-Version")
            return
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "send application/json")
            return
        accept = (self.headers.get("Accept") or "*/*").lower()
        if not any(a in accept for a in ("application/json", "*/*", "application/*")):
            self._error(HTTPStatus.NOT_ACCEPTABLE, "accept application/json")
            return
        length = _content_length(self.headers.get("Content-Length"))
        if length is None:
            self._error(HTTPStatus.LENGTH_REQUIRED, "Content-Length required")
            return
        if length > MAX_MESSAGE_BYTES:
            self.close_connection = True
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "message too large")
            return
        self._drained = True
        body = self.rfile.read(length)
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            text = "\x00"  # becomes a JSON-RPC parse error
        reply = self.server.host.mcp.handle_text(text)
        if reply is None:
            self._finish(HTTPStatus.ACCEPTED)
        else:
            self._finish(HTTPStatus.OK, reply.encode("utf-8"), "application/json")


def _content_length(text: str | None) -> int | None:
    """A strict Content-Length: 1 to 9 ASCII digits, nothing else."""
    if text is None or not 0 < len(text) <= 9 or not text.isascii() or not text.isdigit():
        return None
    return int(text)


class _DeadlineReader(io.RawIOBase):
    """Socket reads that stop at a fixed deadline."""

    def __init__(self, sock: socket.socket, deadline: float) -> None:
        self.sock = sock
        self.deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("request deadline passed")
        self.sock.settimeout(min(left, REQUEST_TIMEOUT_S))
        return self.sock.recv_into(buffer)


def _loopback_origin(origin: str) -> bool:
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and (parts.hostname or "") in (
        "127.0.0.1",
        "localhost",
        "::1",
    )


class _HttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # never share a port with another listener

    def __init__(self, address: tuple[str, int], host: HttpHost) -> None:
        self.host = host
        self.slots = threading.BoundedSemaphore(host.max_connections)
        super().__init__(address, _Handler)

    def process_request(self, request: Any, client_address: Any) -> None:
        # At most max_connections handler threads; beyond that, a quick 503 and close.
        if not self.slots.acquire(blocking=False):
            try:
                request.settimeout(1.0)
                request.sendall(_BUSY_REPLY)
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        # socketserver prints a traceback to stderr; log the type only (no request data).

        log.info("MCP HTTP connection error: %s", type(sys.exc_info()[1]).__name__)

    def server_bind(self) -> None:
        # Windows lets a second socket bind a port in use unless it is exclusive.
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        # TCPServer's bind, without HTTPServer's slow getfqdn lookup.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = (
            str(self.server_address[0]),
            int(self.server_address[1]),
        )


# --- the hosting API ------------------------------------------------------------------------


class PortUnavailable(OSError):
    """No free port in the range tried."""


class HttpHost:
    """Runs the HTTP transport on a background thread. Thread-safe."""

    def __init__(
        self,
        mcp: Server,
        store: SecretStore,
        *,
        port: int = DEFAULT_PORT,
        allow_other_devices: bool = False,
        ident: Identity | None = None,
        port_tries: int = PORT_TRIES,
        max_connections: int = MAX_CONNECTIONS,
        request_deadline_s: float = REQUEST_DEADLINE_S,
    ) -> None:
        self.mcp = mcp
        self.store = store
        self.ident = ident or identity()
        self.wanted_port = port
        self.allow_other_devices = allow_other_devices
        self.port_tries = max(1, port_tries)
        self.max_connections = max(1, max_connections)
        self.request_deadline_s = request_deadline_s
        self._lock = threading.Lock()
        self._httpd: _HttpServer | None = None
        self._thread: threading.Thread | None = None
        self._token = ""

    # --- token ----------------------------------------------------------------------------
    def token(self) -> str:
        with self._lock:
            if not self._token:
                self._token = load_or_create_token(self.store, self.ident)
            return self._token

    def rotate_token(self) -> str:
        """A new token, stored and in force for the next request."""
        token = rotate_token(self.store, self.ident)
        with self._lock:
            self._token = token
        log.info("MCP HTTP token regenerated")
        return token

    def authorized(self, header: str | None) -> bool:
        scheme, _, given = (header or "").partition(" ")
        if scheme.lower() != "bearer" or not given:
            return False
        return hmac.compare_digest(given.strip().encode("utf-8"), self.token().encode("utf-8"))

    # --- lifecycle ------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    @property
    def port(self) -> int | None:
        with self._lock:
            return self._httpd.server_address[1] if self._httpd else None

    @property
    def url(self) -> str | None:
        port = self.port
        return None if port is None else f"http://127.0.0.1:{port}{PATH}"

    def start(self) -> int:
        """Start listening; returns the port. Already running: returns its port."""
        self.token()  # make sure a token exists before the first request
        with self._lock:
            if self._thread is not None and self._thread.is_alive() and self._httpd:
                return int(self._httpd.server_address[1])
            address = ANY_ADDRESS if self.allow_other_devices else LOOPBACK
            httpd = self._bind(address)
            self._httpd = httpd
            self._thread = threading.Thread(
                target=httpd.serve_forever, args=(POLL_S,), name="mcp-http", daemon=True
            )
            self._thread.start()
            port = int(httpd.server_address[1])
        log.info("MCP HTTP server listening on %s:%d", address, port)
        return port

    def _bind(self, address: str) -> _HttpServer:
        if self.wanted_port == 0:
            return _HttpServer((address, 0), self)
        last: OSError | None = None
        for port in range(self.wanted_port, min(self.wanted_port + self.port_tries, 65536)):
            try:
                return _HttpServer((address, port), self)
            except OSError as ex:
                last = ex
        raise PortUnavailable(
            f"no free port from {self.wanted_port} ({self.port_tries} tried)"
        ) from last

    def stop(self) -> None:
        with self._lock:
            httpd, thread = self._httpd, self._thread
            self._httpd = self._thread = None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        if thread is not None:
            thread.join(timeout=5)
        if httpd is not None:
            log.info("MCP HTTP server stopped")


class HttpSupervisor:
    """Keeps an HttpHost running: restarts it with backoff if it stops, and reports the
    port whenever it changes (the tray updates its setup text from `on_change`)."""

    def __init__(
        self,
        host: HttpHost,
        *,
        on_change: Callable[[int | None], None] | None = None,
        check_every_s: float = 5.0,
        max_backoff_s: float = 60.0,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.host = host
        self.on_change = on_change
        self.check_every_s = check_every_s
        self.max_backoff_s = max_backoff_s
        self._stop = threading.Event()
        self._sleep = sleep or self._stop.wait
        self._thread: threading.Thread | None = None
        self.last_port: int | None = -1  # nothing reported yet
        self.failures = 0

    def step(self) -> float:
        """One check; returns how long to wait before the next one."""
        if self.host.running:
            self.failures = 0
            return self.check_every_s
        try:
            port: int | None = self.host.start()
        except OSError as ex:
            self.failures += 1
            log.warning("MCP HTTP server could not start: %s", type(ex).__name__)
            port = None
        if port != self.last_port:
            self.last_port = port
            if self.on_change is not None:
                self.on_change(port)
        if port is None:
            return float(min(self.max_backoff_s, 2 ** min(self.failures, 16)))
        self.failures = 0
        return self.check_every_s

    def _run(self) -> None:
        while not self._stop.is_set():
            self._sleep(self.step())

    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="mcp-supervisor", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """Stop supervising and stop the server."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        self.host.stop()
