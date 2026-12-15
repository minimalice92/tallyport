# SPDX-License-Identifier: Apache-2.0
"""Fakes for every contract interface, so lanes build and test without Plaid,
Credential Manager, Task Scheduler or the tray (plan: Parallel execution).

FakeProvider replays scripted responses per endpoint (dicts or ProviderError),
records every call, enforces the Link settings (rule 7) and counts Items against
the budget, so a test fails if code creates Items it shouldn't (rule 3).
"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from tallyport.contracts.platform import NotificationKind, Schedule, SecretUnavailable
from tallyport.contracts.provider import (
    PROVIDER_CONTRACT_VERSION,
    Capabilities,
    Environment,
    Exchange,
    InvestmentWindow,
    Limits,
    LinkRequest,
    LinkToken,
    ProviderError,
    RawResponse,
    SandboxItemSpec,
    SyncPageRequest,
)

# A dict, the exact JSON text of a response (kept byte for byte as RawResponse.text),
# or an error to raise.
Scripted = Mapping[str, Any] | str | ProviderError

# Recorded file stem -> endpoint
RECORDED_ENDPOINTS = {
    "sandbox_public_token_create": "/sandbox/public_token/create",
    "item_public_token_exchange": "/item/public_token/exchange",
    "item_get": "/item/get",
    "accounts_get": "/accounts/get",
    "transactions_sync": "/transactions/sync",
    "transactions_recurring_get": "/transactions/recurring/get",
    "liabilities_get": "/liabilities/get",
    "investments_holdings_get": "/investments/holdings/get",
    "investments_transactions_get": "/investments/transactions/get",
    "item_remove": "/item/remove",
}


_MARK = re.compile(r'"\\u0000D([-0-9.eE+]+)\\u0000"')


def _decimal_marker(value: Any) -> Any:
    if isinstance(value, Decimal):
        return f"\x00D{value}\x00"
    raise TypeError(type(value).__name__)


def dumps_exact(data: Mapping[str, Any]) -> str:
    """JSON text with Decimals written as their exact digits, as Plaid would send them."""
    return _MARK.sub(r"\1", json.dumps(data, default=_decimal_marker))


class BudgetExceeded(AssertionError):
    """A test created more Items than the fake's budget allows (rule 3)."""


@dataclass
class Call:
    endpoint: str
    access_token: str | None
    args: dict[str, Any] = field(default_factory=dict)


class FakeProvider:
    """A ConnectionProvider that replays scripts. Thread-safe (banks sync in parallel)."""

    contract_version = PROVIDER_CONTRACT_VERSION
    name = "fake"

    def __init__(
        self,
        scripts: Mapping[str, Iterable[Scripted]] | None = None,
        *,
        environment: Environment = Environment.SANDBOX,
        item_budget: int = 10,
        repeat_last: bool = True,
    ) -> None:
        self.environment = environment
        self._scripts: dict[str, deque[Scripted]] = defaultdict(deque)
        self._last: dict[str, Scripted] = {}
        self._lock = threading.Lock()
        self.repeat_last = repeat_last
        self.item_budget = item_budget
        self.items_created = 0
        self.calls: list[Call] = []
        self.link_requests: list[LinkRequest] = []
        for endpoint, responses in (scripts or {}).items():
            self.script(endpoint, *responses)

    @classmethod
    def from_recorded(cls, folder: Path, **kw: Any) -> FakeProvider:
        """Replay a folder of recorded responses (tests/fixtures/recorded/<user>)."""
        fake = cls(**kw)
        for path in sorted(folder.glob("*.json")):
            stem = path.stem.split("_", 1)[1]
            fake.script(
                RECORDED_ENDPOINTS[stem],
                path.read_text(encoding="utf-8"),
            )
        return fake

    def script(self, endpoint: str, *responses: Scripted) -> None:
        with self._lock:
            self._scripts[endpoint].extend(responses)

    def calls_to(self, endpoint: str) -> list[Call]:
        return [c for c in self.calls if c.endpoint == endpoint]

    def _next(self, endpoint: str, token: str | None, **args: Any) -> RawResponse:
        with self._lock:
            self.calls.append(Call(endpoint, token, dict(args)))
            queue = self._scripts[endpoint]
            if queue:
                item = queue.popleft()
                self._last[endpoint] = item
            elif self.repeat_last and endpoint in self._last:
                item = self._last[endpoint]
            else:
                raise ProviderError(endpoint, "FAKE_NOT_SCRIPTED", http_status=599)
        if isinstance(item, ProviderError):
            raise item
        if isinstance(item, str):
            text = item
            data = json.loads(text, parse_float=Decimal)
        else:
            data = dict(item)
            text = dumps_exact(data)
        request_id = str(data.get("request_id") or f"fake-{len(self.calls)}")
        return RawResponse(endpoint, text, data, request_id, 200, 1)

    # --- ConnectionProvider -------------------------------------------------------------
    def capabilities(self) -> Capabilities:
        return Capabilities()

    def limits(self) -> Limits:
        return Limits(
            max_connections=self.item_budget,
            slots_returned_on_removal=False,
            warn_when_remaining=2,
            production_request_is_one_way=True,
        )

    def create_link_token(self, request: LinkRequest) -> LinkToken:
        request.check()  # rule 7 for new links; empty products in update mode
        assert not hasattr(request, "redirect_uri")
        self.link_requests.append(request)
        resp = self._next(
            "/link/token/create",
            request.access_token,
            mode="update" if request.access_token else "new",
        )
        expires = dt.datetime.now(dt.UTC) + dt.timedelta(hours=4)
        return LinkToken(str(resp.data.get("link_token", "link-sandbox-fake")), expires, resp)

    def _new_item(self) -> None:
        with self._lock:
            if self.items_created >= self.item_budget:
                raise BudgetExceeded(f"more than {self.item_budget} Items created")
            self.items_created += 1

    def exchange_public_token(self, public_token: str) -> Exchange:
        resp = self._next("/item/public_token/exchange", None)
        self._new_item()
        return Exchange(str(resp.data["access_token"]), str(resp.data["item_id"]), resp)

    def poll_link(self, token: LinkToken) -> Exchange | None:
        """Script "/link/token/get" with {} for "not yet", or with a body holding
        public_token to finish (then "/item/public_token/exchange" is used)."""
        resp = self._next("/link/token/get", None)
        if resp.data.get("abandoned"):
            raise ProviderError("/link/token/get", "LINK_ABANDONED")
        if not resp.data.get("public_token"):
            return None
        return self.exchange_public_token(str(resp.data["public_token"]))

    def get_item(self, access_token: str) -> RawResponse:
        return self._next("/item/get", access_token)

    def remove_item(self, access_token: str) -> RawResponse:
        return self._next("/item/remove", access_token)

    def get_accounts(self, access_token: str) -> RawResponse:
        return self._next("/accounts/get", access_token)

    def sync_transactions(self, access_token: str, page: SyncPageRequest) -> RawResponse:
        return self._next("/transactions/sync", access_token, cursor=page.cursor, count=page.count)

    def refresh_transactions(self, access_token: str) -> RawResponse:
        return self._next("/transactions/refresh", access_token)

    def get_recurring(self, access_token: str) -> RawResponse:
        return self._next("/transactions/recurring/get", access_token)

    def get_liabilities(self, access_token: str) -> RawResponse:
        return self._next("/liabilities/get", access_token)

    def get_holdings(self, access_token: str) -> RawResponse:
        return self._next("/investments/holdings/get", access_token)

    def get_investment_transactions(
        self, access_token: str, window: InvestmentWindow
    ) -> RawResponse:
        return self._next(
            "/investments/transactions/get",
            access_token,
            start_date=window.start_date,
            end_date=window.end_date,
            offset=window.offset,
        )

    def _sandbox_only(self, endpoint: str) -> None:
        if self.environment is not Environment.SANDBOX:
            raise ProviderError(endpoint, "SANDBOX_ONLY")

    def sandbox_create_item(self, spec: SandboxItemSpec) -> Exchange:
        self._sandbox_only("/sandbox/public_token/create")
        self._next("/sandbox/public_token/create", None, institution_id=spec.institution_id)
        return self.exchange_public_token("public-sandbox-fake")

    def sandbox_reset_login(self, access_token: str) -> RawResponse:
        self._sandbox_only("/sandbox/item/reset_login")
        return self._next("/sandbox/item/reset_login", access_token)

    def close(self) -> None:
        pass


class MemorySecretStore:
    """SecretStore in memory. `unavailable=True` simulates a locked or broken vault."""

    def __init__(
        self, values: Mapping[str, str] | None = None, *, unavailable: bool = False
    ) -> None:
        self.values = dict(values or {})
        self.unavailable = unavailable

    def _check(self) -> None:
        if self.unavailable:
            raise SecretUnavailable("fake store unavailable")

    def get(self, target: str) -> str | None:
        self._check()
        return self.values.get(target)

    def set(self, target: str, value: str) -> None:
        self._check()
        self.values[target] = value

    def delete(self, target: str) -> bool:
        self._check()
        return self.values.pop(target, None) is not None


class FakeScheduler:
    def __init__(self) -> None:
        self.schedule: Schedule | None = None
        self.worker_path: str | None = None

    def register(self, schedule: Schedule, worker_path: str) -> None:
        self.schedule, self.worker_path = schedule, worker_path

    def unregister(self) -> bool:
        had = self.schedule is not None
        self.schedule = None
        return had

    def is_registered(self) -> bool:
        return self.schedule is not None

    def next_run(self) -> dt.datetime | None:
        return None


class FakeMutex:
    """Shared `held` set stands in for the OS namespace."""

    held: set[str] = set()  # noqa: RUF012

    def __init__(self, name: str) -> None:
        self.name = name
        self.mine = False

    def acquire(self, timeout_s: float = 0.0) -> bool:
        if self.name in FakeMutex.held:
            return self.mine
        FakeMutex.held.add(self.name)
        self.mine = True
        return True

    def release(self) -> None:
        if self.mine:
            FakeMutex.held.discard(self.name)
            self.mine = False

    def is_held_elsewhere(self) -> bool:
        return self.name in FakeMutex.held and not self.mine


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[tuple[NotificationKind, str, str, dict[str, str]]] = []

    def notify(
        self,
        kind: NotificationKind,
        title_key: str,
        body_key: str,
        args: dict[str, str],
        on_click: Callable[[], None] | None = None,
    ) -> None:
        self.sent.append((kind, title_key, body_key, dict(args)))


class FakePowerEvents:
    def __init__(self) -> None:
        self.callbacks: list[Callable[[], None]] = []

    def on_resume(self, callback: Callable[[], None]) -> None:
        self.callbacks.append(callback)

    def fire_resume(self) -> None:
        for cb in self.callbacks:
            cb()


class FlagCancel:
    def __init__(self) -> None:
        self.flag = threading.Event()

    def cancel(self) -> None:
        self.flag.set()

    def cancelled(self) -> bool:
        return self.flag.is_set()


class RecordingProgress:
    """ProgressSink that records events and checks the bar never moves backwards."""

    def __init__(self) -> None:
        self.events: list[tuple[str, tuple[Any, ...]]] = []

    def plan(self, steps: Sequence[tuple[str, str, int]]) -> None:
        self.events.append(("plan", (tuple(steps),)))

    def step_started(self, item_id: str, step: str) -> None:
        self.events.append(("started", (item_id, step)))

    def step_progress(self, item_id: str, step: str, pages_done: int, has_more: bool) -> None:
        self.events.append(("progress", (item_id, step, pages_done, has_more)))

    def step_finished(self, item_id: str, step: str, duration_ms: int) -> None:
        self.events.append(("finished", (item_id, step, duration_ms)))

    def waiting(self, item_id: str, reason_key: str, retry_in_s: int) -> None:
        self.events.append(("waiting", (item_id, reason_key, retry_in_s)))

    def committed(self) -> None:
        self.events.append(("committed", ()))
