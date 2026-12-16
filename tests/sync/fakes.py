# SPDX-License-Identifier: Apache-2.0
"""Test doubles for the engine: a recording SyncWriter (lane A builds the real one),
an in-memory StateSource, and a provider that routes each bank to its own fake."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from tallyport import branding
from tallyport.contracts.products import ProductState
from tallyport.contracts.provider import ProviderError
from tallyport.contracts.storage import ItemUpdate
from tallyport.sync.state import ItemState, ProductStatus
from tallyport.testing.fakes import FakeProvider, MemorySecretStore

RECORDED = Path(__file__).parent.parent / "fixtures" / "recorded" / "user_good"
IDENTITY = branding.identity()


class FakeWriter:
    """Records every call and the thread it ran on; can be told to fail commits."""

    def __init__(self) -> None:
        self.runs: list[tuple[str, str]] = []
        self.commits: list[ItemUpdate] = []
        self.failures: list[tuple[int, str, str, str | None]] = []
        self.failure_calls: list[tuple[str | None, int | None, int | None]] = []
        self.finished: list[tuple[int, str, str | None]] = []
        self.threads: set[str] = set()
        self.fail_commit_for: set[str] = set()
        self.lock = threading.Lock()

    def _seen(self) -> None:
        with self.lock:
            self.threads.add(threading.current_thread().name)

    def begin_run(self, trigger: str, app_version: str) -> int:
        self._seen()
        self.runs.append((trigger, app_version))
        return len(self.runs)

    def commit_item(self, update: ItemUpdate) -> None:
        self._seen()
        if update.item_id in self.fail_commit_for:
            raise RuntimeError("disk full")
        self.commits.append(update)

    def record_failure(
        self,
        run_id: int,
        item_id: str,
        error_code: str,
        request_id: str | None,
        *,
        endpoint: str | None = None,
        http_status: int | None = None,
        duration_ms: int | None = None,
    ) -> None:
        self._seen()
        self.failures.append((run_id, item_id, error_code, request_id))
        self.failure_calls.append((endpoint, http_status, duration_ms))

    def finish_run(self, run_id: int, result: str, error_summary: str | None) -> None:
        self._seen()
        self.finished.append((run_id, result, error_summary))

    def close(self) -> None:
        pass

    def commits_for(self, item_id: str) -> list[ItemUpdate]:
        return [c for c in self.commits if c.item_id == item_id]


class MemoryState:
    def __init__(self, items: list[ItemState]) -> None:
        self._items = items

    def items(self) -> list[ItemState]:
        return list(self._items)

    def account_currency(self, item_id: str, account_id: str) -> tuple[str, bool] | None:
        return None


def bank_state(item_id: str, **kw: Any) -> ItemState:
    base: dict[str, Any] = {
        "item_id": item_id,
        "institution_name": f"Bank {item_id}",
        "status": "active",
        "cursor": None,
    }
    base.update(kw)
    return ItemState(**base)


def products(**states: ProductState) -> dict[str, ProductStatus]:
    return {k: ProductStatus(v) for k, v in states.items()}


def recorded(prefix: str) -> str:
    (path,) = RECORDED.glob(f"{prefix}_*.json")
    return path.read_text(encoding="utf-8")


def good_bank(**overrides: Any) -> FakeProvider:
    """user_good with data ready: item, accounts, one sync page, every product."""
    fake = FakeProvider()
    scripts: dict[str, Any] = {
        "/item/get": recorded("03"),
        "/accounts/get": recorded("04"),
        "/transactions/sync": recorded("06"),
        "/transactions/recurring/get": recorded("08"),
        "/liabilities/get": recorded("09"),
        "/investments/holdings/get": recorded("10"),
        "/investments/transactions/get": recorded("11"),
        "/transactions/refresh": {"request_id": "refresh-1"},
    }
    scripts.update(overrides)
    for endpoint, value in scripts.items():
        values = value if isinstance(value, list) else [value]
        fake.script(endpoint, *values)
    return fake


class RoutingProvider(FakeProvider):
    """One FakeProvider per access token, so parallel banks get their own scripts."""

    def __init__(self, banks: Mapping[str, FakeProvider]) -> None:
        super().__init__()
        self.banks = dict(banks)

    def _route(self, token: str) -> FakeProvider:
        try:
            return self.banks[token]
        except KeyError:
            raise ProviderError("/route", "UNKNOWN_TOKEN") from None

    def get_item(self, access_token: str) -> Any:
        return self._route(access_token).get_item(access_token)

    def get_accounts(self, access_token: str) -> Any:
        return self._route(access_token).get_accounts(access_token)

    def sync_transactions(self, access_token: str, page: Any) -> Any:
        return self._route(access_token).sync_transactions(access_token, page)

    def refresh_transactions(self, access_token: str) -> Any:
        return self._route(access_token).refresh_transactions(access_token)

    def get_recurring(self, access_token: str) -> Any:
        return self._route(access_token).get_recurring(access_token)

    def get_liabilities(self, access_token: str) -> Any:
        return self._route(access_token).get_liabilities(access_token)

    def get_holdings(self, access_token: str) -> Any:
        return self._route(access_token).get_holdings(access_token)

    def get_investment_transactions(self, access_token: str, window: Any) -> Any:
        return self._route(access_token).get_investment_transactions(access_token, window)


def secrets_for(*item_ids: str) -> MemorySecretStore:
    return MemorySecretStore({IDENTITY.cred_item(i): f"access-sandbox-{i}" for i in item_ids})
