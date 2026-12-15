# SPDX-License-Identifier: Apache-2.0
"""Harness that runs upstream plaid-sync's code, unchanged, against recorded Sandbox data.

Upstream imports the pre-48 SDK (`plaid.api`, `plaid.model.*`), which plaid-python
48 no longer has. These tests never use `plaid.legacy`: they put inert stand-ins
for those import names in sys.modules, and swap upstream's SDK client for
FakeLegacyClient, which replays recorded Sandbox responses (tests/fixtures/recorded).
"""

from __future__ import annotations

import copy
import importlib
import importlib.util
import json
import sys
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
RECORDED = ROOT / "tests" / "fixtures" / "recorded"


class Req:
    """Stand-in for every legacy request/model class: records its arguments."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args = args
        self.kwargs = kwargs

    def __getattr__(self, name: str) -> Any:
        try:
            return self.__dict__["kwargs"][name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("args", "kwargs"):
            object.__setattr__(self, name, value)
        else:
            self.kwargs[name] = value


class LegacyApiException(Exception):
    """Shape of plaid.legacy's ApiException: `reason` is the HTTP reason phrase."""

    def __init__(self, status: int, error_code: str) -> None:
        super().__init__(error_code)
        self.status = status
        self.reason = {400: "Bad Request", 429: "Too Many Requests"}.get(status, "Error")
        self.body = json.dumps({"error_code": error_code, "error_type": "ITEM_ERROR"})


class _StubModule(types.ModuleType):
    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return Req


class _StubFinder:
    PREFIXES = ("plaid.api", "plaid.model")

    def find_spec(self, name: str, path: Any, target: Any = None) -> Any:
        if name.startswith(self.PREFIXES):
            return importlib.util.spec_from_loader(name, self, is_package=True)
        return None

    def create_module(self, spec: Any) -> types.ModuleType:
        return _StubModule(spec.name)

    def exec_module(self, module: types.ModuleType) -> None:
        module.__path__ = []  # type: ignore[attr-defined]
        module.plaid_api = _StubModule("plaid_api")  # type: ignore[attr-defined]


@pytest.fixture(scope="session")
def upstream() -> Iterator[types.SimpleNamespace]:
    import plaid

    finder = _StubFinder()
    sys.meta_path.insert(0, finder)
    saved = {
        k: getattr(plaid, k, None)
        for k in ("ApiException", "Configuration", "ApiClient", "Environment")
    }
    plaid.ApiException = LegacyApiException  # type: ignore[attr-defined]
    plaid.Configuration = Req  # type: ignore[attr-defined]
    plaid.ApiClient = Req  # type: ignore[attr-defined]
    plaid.Environment = types.SimpleNamespace(Sandbox="sandbox", Production="production")  # type: ignore[attr-defined]
    try:
        plaidapi = importlib.import_module("plaidapi")
        transactionsdb = importlib.import_module("transactionsdb")
        config = importlib.import_module("config")
        spec = importlib.util.spec_from_file_location("plaid_sync", ROOT / "plaid-sync.py")
        assert spec and spec.loader
        plaid_sync = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plaid_sync)
        yield types.SimpleNamespace(
            plaidapi=plaidapi, transactionsdb=transactionsdb, config=config, plaid_sync=plaid_sync
        )
    finally:
        sys.meta_path.remove(finder)
        for k, v in saved.items():
            if v is None:
                if hasattr(plaid, k):
                    delattr(plaid, k)
            else:
                setattr(plaid, k, v)
        for name in [m for m in sys.modules if m.startswith(_StubFinder.PREFIXES)]:
            del sys.modules[name]
        for name in ("plaidapi", "transactionsdb", "config"):
            sys.modules.pop(name, None)


def recorded(user: str, name: str) -> dict[str, Any]:
    """The first recorded response whose file name contains `name`."""
    path = sorted((RECORDED / user).glob(f"*_{name}.json"))[0]
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


class Resp:
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def to_dict(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)

    def __getitem__(self, key: str) -> Any:
        return self._data[key]


class FakeLegacyClient:
    """Replays responses for upstream's PlaidAPI. Each endpoint holds a queue; an
    entry that is an Exception is raised instead of returned."""

    def __init__(self) -> None:
        self.queues: dict[str, list[Any]] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def queue(self, endpoint: str, *responses: Any) -> None:
        self.queues.setdefault(endpoint, []).extend(responses)

    def _answer(self, endpoint: str, req: Any) -> Resp:
        self.calls.append((endpoint, dict(getattr(req, "kwargs", {}))))
        q = self.queues.get(endpoint)
        if not q:
            raise AssertionError(f"unexpected call to {endpoint}")
        item = q.pop(0) if len(q) > 1 else q[0]
        if isinstance(item, Exception):
            raise item
        return Resp(item)

    def __getattr__(self, endpoint: str) -> Callable[[Any], Resp]:
        if endpoint.startswith("_"):
            raise AttributeError(endpoint)
        return lambda req: self._answer(endpoint, req)

    def cursors(self) -> list[Any]:
        return [c.get("cursor") for e, c in self.calls if e == "transactions_sync"]


@pytest.fixture
def fake_client() -> FakeLegacyClient:
    return FakeLegacyClient()


@pytest.fixture
def api(upstream: types.SimpleNamespace, fake_client: FakeLegacyClient) -> Any:
    instance = upstream.plaidapi.PlaidAPI.__new__(upstream.plaidapi.PlaidAPI)
    instance.client = fake_client
    return instance
