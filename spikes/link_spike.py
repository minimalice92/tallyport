# SPDX-License-Identifier: Apache-2.0
"""M0 spike: an OAuth bank links from a local 127.0.0.1 Link page with no redirect_uri.

  python spikes/link_spike.py                   Sandbox: link an OAuth test bank end to end
  python spikes/link_spike.py --trial           Trial keys: open Link on a real OAuth bank,
                                                reach its login screen and CANCEL there

Link token settings follow CLAUDE.md rule 7 exactly. The page is served on
127.0.0.1 on a random port under a one-time path token, checks the Host header,
and shuts down after one result or when the link token expires.

Secrets: Sandbox keys come from PLAID_CLIENT_ID / PLAID_SECRET. Trial keys are
typed at a masked prompt and live only in this process's memory: never in an
environment variable, file, command line or log. An access token, if any, is
held in memory only and never printed.

In --trial mode no Item should ever be created: the owner cancels at the bank's
login screen. If a public token arrives anyway, the Item already exists at Plaid,
so the spike exchanges it at once (rule 17), revokes it with /item/remove, and says
plainly that one Trial connection was used.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import secrets
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
from plaid import Plaid
from plaid.core.api_error import ApiError
from plaid.environment import PlaidEnvironment

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<title>Link a bank (M0 spike, {env})</title>
<style>body{{font:15px system-ui;margin:3em auto;max-width:40em}}</style></head>
<body><h1>Link a bank ({env})</h1>
<p id="msg">Click the button to open Plaid Link.</p>
<button id="open">Open Plaid Link</button>
<script nonce="{nonce}" src="https://cdn.plaid.com/link/v2/stable/link-initialize.js"></script>
<script nonce="{nonce}">
const post = (path, body) => fetch(path, {{method: "POST",
  headers: {{"Content-Type": "application/json"}}, body: JSON.stringify(body)}});
const events = [];
const handler = Plaid.create({{
  token: {link_token},
  onSuccess: (public_token, md) => {{
    document.getElementById("msg").textContent = "Linked. You can close this tab.";
    post("result", {{kind: "success", public_token,
      institution: md.institution, accounts: (md.accounts || []).length, events}});
  }},
  onExit: (err, md) => {{
    document.getElementById("msg").textContent = "Link closed. You can close this tab.";
    post("result", {{kind: "exit", error: err && {{error_code: err.error_code,
      error_type: err.error_type}}, status: md.status, institution: md.institution, events}});
  }},
  onEvent: (name, md) => {{
    events.push({{name, view: md.view_name || null, institution: md.institution_name || null,
      oauth: md.is_oauth || null}});
    post("event", {{name, view: md.view_name || null, oauth: md.is_oauth || null}});
  }},
}});
document.getElementById("open").onclick = () => handler.open();
</script></body></html>
"""


CSP = "; ".join(
    [
        "default-src 'none'",
        "script-src 'nonce-{nonce}' https://cdn.plaid.com",
        "frame-src https://cdn.plaid.com https://*.plaid.com",
        "connect-src 'self'",
        "style-src 'unsafe-inline'",
    ]
)


def make_client(env: PlaidEnvironment, client_id: str, secret: str) -> Plaid:
    return Plaid(
        environment=env,
        client_id=client_id,
        secret=secret,
        version="2020-09-14",
        httpx_client=httpx.Client(
            timeout=httpx.Timeout(30.0, connect=10.0),
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=8),
        ),
    )


def find_oauth_sandbox_bank(client: Plaid) -> tuple[str, str]:
    res = client.institutions.search(
        query="OAuth", products=["transactions"], country_codes=["US"], options={"oauth": True}
    )
    inst = res.institutions[0]
    return inst.institution_id, inst.name


def create_link_token(client: Plaid, institution_id: str | None) -> str:
    kwargs: dict[str, Any] = dict(
        client_name="Tallyport (M0 spike)",  # <= 30 characters
        language="en",
        country_codes=["US", "CA"],
        user={"client_user_id": str(uuid.uuid4())},
        products=["transactions"],
        additional_consented_products=["liabilities", "investments"],
        transactions={"days_requested": 730},
        # No redirect_uri (rule 7): OAuth banks open in a pop-up window.
    )
    if institution_id:
        kwargs["institution_id"] = institution_id  # skips the search screen in Sandbox
    return client.link.create_token(**kwargs).link_token


def serve(env_name: str, link_token: str, timeout_s: int) -> dict[str, Any]:
    path_token = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(16)
    state: dict[str, Any] = {"result": None}
    done = threading.Event()
    html = PAGE.format(
        env=env_name, nonce=nonce, csp=CSP.format(nonce=nonce), link_token=json.dumps(link_token)
    ).encode()

    class Handler(BaseHTTPRequestHandler):
        def _host_ok(self) -> bool:
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_address[1]}"

        def log_message(self, fmt: str, *args: Any) -> None:  # no request logging
            pass

        def _reply(self, code: int, body: bytes = b"", ctype: str = "text/plain") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self._host_ok() and self.path == f"/{path_token}/link.html":
                self._reply(200, html, "text/html; charset=utf-8")
            else:
                self._reply(404)

        def do_POST(self) -> None:
            if not self._host_ok() or not self.path.startswith(f"/{path_token}/"):
                self._reply(404)
                return
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            if self.path.endswith("/event"):
                print(f"  event: {body['name']:<28} view={body['view']} oauth={body['oauth']}")
                self._reply(204)
            elif self.path.endswith("/result") and state["result"] is None:
                state["result"] = body
                self._reply(204)
                done.set()
            else:
                self._reply(404)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/{path_token}/link.html"
    print(f"\nLink page: {url}\n(one-time address; it stops after one result)\n")
    if os.environ.get("SPIKE_NO_BROWSER") != "1":
        webbrowser.open(url)
    done.wait(timeout_s)
    httpd.shutdown()
    httpd.server_close()
    return state["result"] or {"kind": "timeout"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trial", action="store_true", help="use Trial (Production) keys")
    ap.add_argument("--timeout", type=int, default=15 * 60)
    args = ap.parse_args()

    if args.trial:
        print("TRIAL CHECK: open Link, choose a real OAuth bank, wait for its login")
        print("screen to load in the pop-up, then CLOSE the pop-up / exit Link there.")
        print("Do NOT log in. Keys are typed below and kept in memory only.\n")
        client_id = getpass.getpass("Plaid client ID (hidden): ").strip()
        secret = getpass.getpass("Plaid Production secret (hidden): ").strip()
        env, env_name = PlaidEnvironment.PRODUCTION, "Trial"
        institution_id = None
    else:
        client_id, secret = os.environ["PLAID_CLIENT_ID"], os.environ["PLAID_SECRET"]
        env, env_name = PlaidEnvironment.SANDBOX, "Sandbox"
    client = make_client(env, client_id, secret)
    del secret

    if not args.trial:
        try:
            institution_id, inst_name = find_oauth_sandbox_bank(client)
        except ApiError as ex:
            code = getattr(ex.body, "error_code", None)
            print(f"Plaid refused the Sandbox keys: {code}. If you changed PLAID_SECRET, open a")
            print("new terminal window (or reload it from the user environment) and retry.")
            return 2
        print(f"Sandbox OAuth bank: {inst_name} ({institution_id}); log in with the")
        print("pre-filled Sandbox credentials (user_good / pass_good) and approve.")

    try:
        # institution_id on /link/token/create answers INVALID_INSTITUTION for this
        # configuration, so the bank is chosen in Link's own search screen.
        link_token = create_link_token(client, None)
    except ApiError as ex:
        body = ex.body
        print(
            f"link/token/create failed: {getattr(body, 'error_code', None)} "
            f"request_id={getattr(body, 'request_id', None)}"
        )
        return 2
    started = time.monotonic()
    result = serve(env_name, link_token, args.timeout)
    print(f"\nResult after {time.monotonic() - started:.0f} s: kind={result['kind']}")

    events = result.get("events", [])
    oauth_seen = any(e.get("oauth") for e in events) or any(
        e.get("name") in ("OPEN_OAUTH", "TRANSITION_VIEW") and e.get("view") == "OAUTH"
        for e in events
    )
    print(f"OAuth flow observed: {oauth_seen}")
    if result["kind"] == "exit":
        print(f"exit status={result.get('status')} error={result.get('error')}")
        print("No public token was issued, so no Item was created.")
        return 0 if args.trial else 1
    if result["kind"] != "success":
        return 1

    # Rule 17: exchange the moment the public token arrives.
    exchanged = client.item.exchange_public_token(public_token=result["public_token"])
    access_token = exchanged.access_token
    item = client.item.get(access_token=access_token).item
    print(f"Exchanged: item for {item.institution_name}, accounts={result.get('accounts')}")
    if args.trial:
        print("!!! An Item WAS created with the Trial keys: one of the 10 connections is used.")
    client.item.remove(access_token=access_token)
    print("Item removed (Sandbox cleanup / revoke).")
    return 0 if not args.trial else 3


if __name__ == "__main__":
    sys.exit(main())
