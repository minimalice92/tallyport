# SPDX-License-Identifier: Apache-2.0
"""The local Link page: a one-shot HTTP server on 127.0.0.1 (plan: Architecture,
Security; M0 spike, hardened).

- Binds 127.0.0.1 only, on a random port, and serves only under a one-time path
  token (`/<token>/link.html`); everything else is 404.
- Checks the Host header (DNS rebinding) and, on POST, the Origin header and the
  JSON content type and size (another site can't post a result).
- The page carries a CSP with a per-session script nonce; scripts only from
  Plaid's CDN and the inline nonce'd script; no referrer, no caching.
- `on_result` runs inside the request, before the browser gets its reply, so the
  public token is exchanged and stored first (rule 17).
- Stops after one result, or when the link token expires.
- Logs nothing about requests; never sees an access token.

User-visible text comes from `text(key)`, so the tray's glossary (rule 22) can
supply it; the defaults are the glossary keys' English wording.
"""

from __future__ import annotations

import html
import json
import logging
import secrets
import socket
import socketserver
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Final

log = logging.getLogger(__name__)

MAX_BODY: Final = 64 * 1024
LINK_JS: Final = "https://cdn.plaid.com/link/v2/stable/link-initialize.js"

DEFAULT_TEXT: Final[Mapping[str, str]] = {
    "link.page_title": "Connect a bank",
    "link.intro": "Click the button to open Plaid Link and choose your bank.",
    "link.open": "Open Plaid Link",
    "link.working": "Saving the connection. Keep this tab open.",
    "link.done": "Done. You can close this tab.",
    "link.closed": "Link was closed. You can close this tab.",
    "link.failed": "The connection could not be saved. Return to the app for details.",
}

CSP: Final = "; ".join(
    [
        "default-src 'none'",
        "script-src 'nonce-{nonce}' https://cdn.plaid.com",
        "frame-src https://cdn.plaid.com https://*.plaid.com",
        "connect-src 'self'",
        "style-src 'unsafe-inline'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    ]
)

PAGE: Final = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<title>{title}</title>
<style>body{{font:15px system-ui;margin:3em auto;max-width:40em}}</style></head>
<body><h1>{title}</h1>
<p id="msg">{intro}</p>
<button id="open">{open}</button>
<script nonce="{nonce}" src="{link_js}"></script>
<script nonce="{nonce}">
const T = {texts};
const msg = (k) => {{ document.getElementById("msg").textContent = T[k]; }};
const post = (body) => fetch("result", {{method: "POST",
  headers: {{"Content-Type": "application/json"}}, body: JSON.stringify(body)}})
  .then((r) => r.json()).then((r) => msg(r.ok ? r.message : "link.failed"))
  .catch(() => msg("link.failed"));
const handler = Plaid.create({{
  token: {link_token},
  onSuccess: (public_token, md) => {{
    msg("link.working");
    document.getElementById("open").disabled = true;
    post({{kind: "success", public_token,
      institution: md.institution || null, accounts: (md.accounts || []).length}});
  }},
  onExit: (err, md) => {{
    post({{kind: "exit", error_code: (err && err.error_code) || null,
      status: (md && md.status) || null}});
  }},
}});
document.getElementById("open").onclick = () => handler.open();
</script></body></html>
"""


class _ExclusiveServer(ThreadingHTTPServer):
    """The Link page's server: its port is never shared (R6 M1). Windows lets another
    socket bind a port in use unless it is exclusive, and the stock server sets
    SO_REUSEADDR, so a process could race for the POST carrying the public token."""

    allow_reuse_address = False

    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        # TCPServer's bind, without HTTPServer's slow getfqdn lookup.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = (
            str(self.server_address[0]),
            int(self.server_address[1]),
        )


@dataclass(frozen=True)
class PageResult:
    """What the page reported: success with a public token, Link's exit, or timeout."""

    kind: str  # "success", "exit", "timeout"
    public_token: str | None = None
    exit_status: str | None = None
    error_code: str | None = None
    institution_id: str | None = None
    institution_name: str | None = None


# on_result returns (ok, glossary key of the message the page shows).
ResultHandler = Callable[[PageResult], tuple[bool, str]]


def _parse_result(body: Mapping[str, Any]) -> PageResult | None:
    kind = body.get("kind")
    inst = body.get("institution") if isinstance(body.get("institution"), Mapping) else {}
    assert isinstance(inst, Mapping)

    def s(v: Any) -> str | None:
        return v if isinstance(v, str) and v and len(v) <= 512 else None

    if kind == "success" and s(body.get("public_token")):
        return PageResult(
            "success",
            public_token=s(body.get("public_token")),
            institution_id=s(inst.get("institution_id")),
            institution_name=s(inst.get("name")),
        )
    if kind == "exit":
        return PageResult(
            "exit", exit_status=s(body.get("status")), error_code=s(body.get("error_code"))
        )
    return None


class LinkPage:
    """One Link session's page. `serve()` blocks until a result or the deadline."""

    def __init__(
        self,
        link_token: str,
        on_result: ResultHandler,
        *,
        text: Callable[[str], str] | None = None,
        title_key: str = "link.page_title",
    ) -> None:
        self._token = link_token
        self._on_result = on_result
        self._text = text or (lambda key: DEFAULT_TEXT.get(key, key))
        self._title_key = title_key
        self.path_token = secrets.token_urlsafe(24)
        self.nonce = secrets.token_urlsafe(16)
        self.result: PageResult | None = None
        self._done = threading.Event()
        self._lock = threading.Lock()
        self._httpd = _ExclusiveServer(("127.0.0.1", 0), self._handler())
        self._httpd.daemon_threads = True
        self.port: int = self._httpd.server_address[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/{self.path_token}/link.html"

    def html(self) -> bytes:
        texts = {k: self._text(k) for k in DEFAULT_TEXT}
        return PAGE.format(
            csp=html.escape(CSP.format(nonce=self.nonce), quote=True),
            nonce=self.nonce,
            link_js=LINK_JS,
            title=html.escape(self._text(self._title_key)),
            intro=html.escape(texts["link.intro"]),
            open=html.escape(texts["link.open"]),
            texts=json.dumps(texts).replace("<", "\\u003c"),
            link_token=json.dumps(self._token).replace("<", "\\u003c"),
        ).encode("utf-8")

    def _handle_result(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        parsed = _parse_result(body)
        if parsed is None:
            return 400, {"ok": False}
        with self._lock:  # one result only; the handler runs before any reply (rule 17)
            if self.result is not None:
                return 409, {"ok": False}
            self.result = parsed
            try:
                ok, key = self._on_result(parsed)
            except Exception as ex:  # the page always replies
                log.error("link page: %s handling the result", type(ex).__name__)
                ok, key = False, "link.failed"
            finally:
                self._done.set()
        return 200, {"ok": ok, "message": key}

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        page = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "local"
            sys_version = ""

            def log_message(self, format: str, *args: Any) -> None:
                pass  # no request logging: URLs hold the one-time path

            def _origin(self) -> str:
                return f"http://127.0.0.1:{page.port}"

            def _host_ok(self) -> bool:
                return self.headers.get("Host") == f"127.0.0.1:{page.port}"

            def _reply(self, code: int, body: bytes = b"", ctype: str = "text/plain") -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.end_headers()
                self.wfile.write(body)

            def _refuse(self, code: int) -> None:
                """Reply early without leaving the request body unread: on Windows,
                closing a socket with unread data resets the connection, and the
                browser may then never see the reply. Drain briefly, then close."""
                self.close_connection = True
                declared = self.headers.get("Content-Length") or ""
                ok = declared.isascii() and declared.isdigit()
                pending = min(int(declared), MAX_BODY) if ok else 0
                if pending:
                    try:
                        self.connection.settimeout(0.2)
                        while pending > 0:
                            chunk = self.rfile.read1(min(pending, 8192))
                            if not chunk:
                                break
                            pending -= len(chunk)
                    except OSError:
                        pass
                self._reply(code)

            def do_GET(self) -> None:
                if self._host_ok() and self.path == f"/{page.path_token}/link.html":
                    self._reply(200, page.html(), "text/html; charset=utf-8")
                else:
                    self._reply(404)

            def do_POST(self) -> None:
                if (
                    not self._host_ok()
                    or self.path != f"/{page.path_token}/result"
                    or self.headers.get("Origin") != self._origin()
                    or not (self.headers.get("Content-Type") or "").startswith("application/json")
                ):
                    self._refuse(404)
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = -1
                if length <= 0 or length > MAX_BODY:
                    self._refuse(413)
                    return
                try:
                    body = json.loads(self.rfile.read(length))
                except ValueError:
                    body = None
                if not isinstance(body, dict):
                    self._reply(400)
                    return
                code, out = page._handle_result(body)
                self._reply(code, json.dumps(out).encode(), "application/json")

            def do_PUT(self) -> None:
                self._reply(405)

            do_DELETE = do_PUT

        return Handler

    def serve(self, timeout_s: float) -> PageResult:
        thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        thread.start()
        try:
            self._done.wait(max(0.0, timeout_s))
        finally:
            self._httpd.shutdown()
            self._httpd.server_close()
            thread.join(timeout=5)
        with self._lock:
            return self.result or PageResult("timeout", error_code="LINK_EXPIRED")

    def close(self) -> None:
        self._httpd.server_close()


__all__ = ["DEFAULT_TEXT", "LinkPage", "PageResult"]
