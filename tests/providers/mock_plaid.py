# SPDX-License-Identifier: Apache-2.0
"""A mocked Plaid HTTP API for the Direct provider: replays recorded response bodies
through httpx.MockTransport and records every request, so tests see exactly what
Direct sends and what it keeps. No network."""

from __future__ import annotations

import json
import threading
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from tallyport.contracts.provider import Environment
from tallyport.providers.direct import DirectProvider
from tallyport.testing.fakes import RECORDED_ENDPOINTS

RECORDED = Path(__file__).parent.parent / "fixtures" / "recorded"

# Test-only key values; never real keys.
CLIENT_ID = "test-client-id"
SECRET = "test-secret-value"

Reply = tuple[int, str] | Callable[[httpx.Request], httpx.Response] | Exception


@dataclass
class Sent:
    path: str
    body: dict[str, Any]
    headers: httpx.Headers
    timeout: dict[str, float | None]
    host: str


class MockPlaid:
    def __init__(self) -> None:
        self.replies: dict[str, deque[Reply]] = defaultdict(deque)
        self.last: dict[str, Reply] = {}
        self.sent: list[Sent] = []
        self.lock = threading.Lock()

    def reply(self, path: str, *replies: Reply) -> None:
        self.replies[path].extend(replies)

    def json(self, path: str, body: dict[str, Any], status: int = 200) -> None:
        self.reply(path, (status, json.dumps(body)))

    def load_recorded(self, user: str) -> None:
        for f in sorted((RECORDED / user).glob("*.json")):
            endpoint = RECORDED_ENDPOINTS[f.stem.split("_", 1)[1]]
            self.reply(endpoint, (200, f.read_text(encoding="utf-8")))

    def sent_to(self, path: str) -> list[Sent]:
        return [s for s in self.sent if s.path == path]

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        timeout = dict(request.extensions.get("timeout", {}))
        with self.lock:
            self.sent.append(
                Sent(request.url.path, body, request.headers, timeout, request.url.host)
            )
            queue = self.replies[request.url.path]
            if queue:
                reply = queue.popleft()
                self.last[request.url.path] = reply
            elif request.url.path in self.last:
                reply = self.last[request.url.path]
            else:
                reply = (400, json.dumps({"error_code": "UNSCRIPTED", "request_id": "r-x"}))
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            return reply(request)
        status, text = reply
        return httpx.Response(
            status, content=text.encode("utf-8"), headers={"content-type": "application/json"}
        )

    def provider(self, environment: Environment = Environment.SANDBOX) -> DirectProvider:
        return DirectProvider(
            CLIENT_ID, SECRET, environment, transport=httpx.MockTransport(self.handler)
        )
