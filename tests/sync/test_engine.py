# SPDX-License-Identifier: Apache-2.0
"""The sync engine on recorded responses: two phases per bank, one writer thread,
the cursor in the same commit as its data, isolation, retries, error handling by
error_code, cancel, the due-schedule and progress."""

from __future__ import annotations

import datetime as dt
import threading
from typing import Any

import pytest

from tallyport.contracts.products import ProductState
from tallyport.contracts.provider import ProviderError
from tallyport.contracts.services import SyncEngine
from tallyport.contracts.storage import ItemUpdate
from tallyport.contracts.worker import RunResult
from tallyport.sync import engine as engine_mod
from tallyport.sync.engine import Engine
from tallyport.sync.state import ProductStatus
from tallyport.testing.fakes import FakeProvider, FlagCancel, MemorySecretStore, RecordingProgress
from tests.products.helpers import NOW, clock
from tests.sync.fakes import (
    FakeWriter,
    MemoryState,
    RoutingProvider,
    bank_state,
    good_bank,
    products,
    secrets_for,
)

TOKEN = "access-sandbox-b1"


def make(
    banks: dict[str, FakeProvider],
    states: list[Any] | None = None,
    **kw: Any,
) -> tuple[Engine, FakeWriter, list[float]]:
    writer = FakeWriter()
    slept: list[float] = []
    provider = RoutingProvider({f"access-sandbox-{k}": v for k, v in banks.items()})
    eng = Engine(
        7,
        provider,
        writer,
        MemoryState(states if states is not None else [bank_state(k) for k in banks]),
        kw.pop("secrets", secrets_for(*banks)),
        clock=clock,
        sleep=slept.append,
        backoff_s=kw.pop("backoff_s", (1, 4, 15)),
        **kw,
    )
    return eng, writer, slept


def run(eng: Engine, trigger: str = "schedule", **kw: Any) -> tuple[Any, RecordingProgress]:
    progress = RecordingProgress()
    result = eng.run(
        trigger,
        refresh=kw.pop("refresh", False),
        cancel=kw.pop("cancel", FlagCancel()),
        progress=progress,
        **kw,
    )
    return result, progress


def assert_evidence_only(update: ItemUpdate) -> None:
    """A stopped bank's commit: its calls, nothing else (no rows, cursor or status)."""
    assert update.calls and all(c.request_id for c in update.calls if "error_code" not in c.data)
    assert update.batches == [] and update.item_fields == {} and update.product_states == {}
    assert update.closed_account_ids == []


def batch(update: ItemUpdate, product: str) -> Any:
    return next(b for b in update.batches if b.product == product)


# --- the happy path -----------------------------------------------------------------------


def test_one_bank_two_phases_one_writer_thread() -> None:
    bank = good_bank()
    eng, writer, _ = make({"b1": bank})
    assert isinstance(eng, SyncEngine)
    result, progress = run(eng)
    assert result.result == RunResult.OK
    (b,) = result.banks
    assert (b.result, b.added, b.modified, b.removed) == (RunResult.OK, 16, 0, 0)
    assert result.run_id == 7
    assert writer.runs == [] and writer.finished == []  # the worker owns the run
    assert {c.run_id for c in writer.commits} == {7}
    assert writer.threads == {next(iter(writer.threads))}
    assert next(iter(writer.threads)).startswith("db-writer")
    fresh, detail = writer.commits
    assert (fresh.phase, detail.phase) == ("fresh", "detail")
    txns = batch(fresh, "transactions")
    assert len(txns.rows["transactions"]) == 16
    assert txns.cursor and txns.cursor.startswith("CAES")  # cursor in the same commit
    assert len(batch(fresh, "accounts").rows["accounts"]) == 14
    assert fresh.item_fields["status"] == "active"
    assert fresh.item_fields["transactions_update_status"] == "INITIAL_UPDATE_COMPLETE"
    assert fresh.item_fields["last_synced_at"] == "2026-12-15T14:30:00Z"
    assert fresh.product_states == {"transactions": "active"}
    assert [c.endpoint for c in fresh.calls] == ["/item/get", "/accounts/get", "/transactions/sync"]
    assert all(c.request_id for c in fresh.calls)
    assert {b.product for b in detail.batches} == {"liabilities", "investments", "recurring"}
    assert detail.product_states == {
        "liabilities": "active",
        "investments": "active",
        "recurring": "active",
    }
    # 1170 investment transactions in pages of 500
    assert len(bank.calls_to("/investments/transactions/get")) == 3
    kinds = [e[0] for e in progress.events]
    assert kinds[0] == "plan" and "committed" not in kinds  # the worker finishes the bar
    planned = [s for _, s, _ in progress.events[0][1][0]]
    assert planned == [
        "item",
        "accounts",
        "transactions",
        "liabilities",
        "investments",
        "recurring",
    ]
    assert bank.items_created == 0 and not bank.calls_to("/item/public_token/exchange")


def test_banks_run_in_parallel() -> None:
    barrier = threading.Barrier(3, timeout=5)

    class Slow(FakeProvider):
        def get_item(self, access_token: str) -> Any:
            barrier.wait()  # deadlocks (BrokenBarrierError) unless 3 banks run at once
            return super().get_item(access_token)

    banks: dict[str, FakeProvider] = {}
    for k in ("b1", "b2", "b3"):
        slow = Slow()
        src = good_bank()
        slow._scripts = src._scripts
        banks[k] = slow
    eng, writer, _ = make(banks)
    result, _ = run(eng, max_parallel=4)
    assert [b.result for b in result.banks] == [RunResult.OK] * 3
    assert len(writer.commits) == 6 and len(writer.threads) == 1


# --- due-schedule -------------------------------------------------------------------------


def test_second_run_today_skips_daily_products() -> None:
    empty_page = {
        "added": [],
        "modified": [],
        "removed": [],
        "next_cursor": "C2",
        "has_more": False,
        "request_id": "r",
    }
    bank = good_bank(**{"/transactions/sync": empty_page})
    today = NOW - dt.timedelta(hours=2)
    done = {
        p: ProductStatus(ProductState.ACTIVE, today)
        for p in ("transactions", "liabilities", "investments", "recurring")
    }
    eng, writer, _ = make({"b1": bank}, [bank_state("b1", cursor="C1", products=done)])
    result, _progress = run(eng)
    assert result.result == RunResult.OK
    assert [c.phase for c in writer.commits] == ["fresh"]  # nothing due in phase 2
    assert bank.calls_to("/transactions/sync")[0].args["cursor"] == "C1"
    for endpoint in (
        "/liabilities/get",
        "/investments/holdings/get",
        "/transactions/recurring/get",
    ):
        assert not bank.calls_to(endpoint)
    # Sync now runs them all
    bank2 = good_bank(**{"/transactions/sync": empty_page})
    eng, writer, _ = make({"b1": bank2}, [bank_state("b1", cursor="C1", products=done)])
    run(eng, trigger="manual")
    assert bank2.calls_to("/liabilities/get") and bank2.calls_to("/transactions/recurring/get")


def test_refresh_is_only_on_request_and_tolerates_unsupported() -> None:
    bank = good_bank()
    eng, _, _ = make({"b1": bank})
    run(eng)
    assert not bank.calls_to("/transactions/refresh")
    unsupported = ProviderError("/transactions/refresh", "PRODUCTS_NOT_SUPPORTED")
    bank = good_bank(**{"/transactions/refresh": unsupported})
    eng, writer, _ = make({"b1": bank})
    result, _ = run(eng, trigger="manual", refresh=True)
    assert result.result == RunResult.OK
    assert len(bank.calls_to("/transactions/refresh")) == 1
    assert writer.commits[0].calls[1].data["error_code"] == "PRODUCTS_NOT_SUPPORTED"


# --- errors by error_code -----------------------------------------------------------------


def test_item_error_in_item_get_marks_relogin_and_stops_the_bank() -> None:
    import json

    from tests.sync.fakes import recorded

    item = json.loads(recorded("03"))
    item["item"]["error"] = {"error_code": "ITEM_LOGIN_REQUIRED", "error_type": "ITEM_ERROR"}
    bank = good_bank(**{"/item/get": item})
    eng, writer, _ = make({"b1": bank})
    result, _ = run(eng)
    assert result.result == RunResult.NEEDS_USER
    (b,) = result.banks
    assert (b.result, b.error_code) == (RunResult.NEEDS_USER, "ITEM_LOGIN_REQUIRED")
    (commit,) = writer.commits
    assert commit.item_fields["status"] == "login_required"
    assert commit.item_fields["error_code"] == "ITEM_LOGIN_REQUIRED"
    assert commit.batches == []
    assert not bank.calls_to("/accounts/get")
    assert writer.failures[0][2] == "ITEM_LOGIN_REQUIRED"


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("ITEM_LOGIN_REQUIRED", "login_required"),
        ("ITEM_LOCKED", "needs_action"),
        ("ITEM_NOT_FOUND", "disconnected"),
        ("NO_ACCOUNTS", "needs_action"),
    ],
)
def test_user_errors_during_sync_commit_the_status_not_the_cursor(code: str, status: str) -> None:
    err = ProviderError(
        "/transactions/sync", code, request_id="req-7", http_status=400, duration_ms=33
    )
    bank = good_bank(**{"/transactions/sync": err})
    eng, writer, slept = make({"b1": bank})
    result, _ = run(eng)
    assert result.banks[0].result == RunResult.NEEDS_USER
    assert result.banks[0].request_id == "req-7"
    (commit,) = writer.commits
    assert commit.item_fields["status"] == status
    assert commit.item_fields["error_request_id"] == "req-7"
    assert all(b.product != "transactions" for b in commit.batches)  # cursor untouched
    assert commit.calls[-1].data == {
        "error_code": code,
        "error_type": None,
        "request_id": "req-7",
    }
    assert slept == [] and len(bank.calls_to("/transactions/sync")) == 1  # never retried
    assert writer.failures == [(7, "b1", code, "req-7")]
    assert writer.failure_calls == [("/transactions/sync", 400, 33)]
    assert not bank.calls_to("/liabilities/get")


def test_transient_errors_retry_with_backoff_then_succeed() -> None:
    down = ProviderError("/accounts/get", "INTERNAL_SERVER_ERROR", http_status=500)
    bank = good_bank()
    bank._scripts["/accounts/get"].clear()
    bank.script("/accounts/get", down, down, *[_recorded("04")])
    eng, writer, slept = make({"b1": bank})
    result, progress = run(eng)
    assert result.result == RunResult.OK
    assert sum(slept) == 1 + 4
    waits = [e for e in progress.events if e[0] == "waiting"]
    assert [w[1][2] for w in waits] == [1, 4]
    assert [w[1][1] for w in waits] == [engine_mod.REASON_RETRY] * 2
    codes = [c.data.get("error_code") for c in writer.commits[0].calls]
    assert codes.count("INTERNAL_SERVER_ERROR") == 2


def _recorded(prefix: str) -> str:
    from tests.sync.fakes import recorded

    return recorded(prefix)


def test_one_bank_failing_never_stops_the_others() -> None:
    down = ProviderError("/accounts/get", "TIMEOUT")
    bad = good_bank(**{"/accounts/get": down})
    good = good_bank()
    eng, writer, slept = make({"bad": bad, "good": good})
    result, _ = run(eng)
    assert result.result == RunResult.PARTIAL
    res = {b.item_id: b for b in result.banks}
    assert res["bad"].result == RunResult.FAILED and res["bad"].error_code == "TIMEOUT"
    assert res["good"].result == RunResult.OK
    assert len(bad.calls_to("/accounts/get")) == 4  # first try plus 3 retries
    assert sum(slept) == 1 + 4 + 15  # backoff 1, 4, 15 (minutes in production)
    # Nothing of the failed phase is committed but its calls (rule 13).
    (evidence,) = writer.commits_for("bad")
    assert_evidence_only(evidence)
    endpoints = [c.endpoint for c in evidence.calls]
    assert endpoints == ["/item/get"] + ["/accounts/get"] * 4
    assert len(writer.commits_for("good")) == 2
    assert ("bad", "TIMEOUT") in {(f[1], f[2]) for f in writer.failures}
    assert writer.failure_calls == [("/accounts/get", None, 0)]


def test_product_errors_mark_the_product_and_the_bank_carries_on() -> None:
    bank = good_bank(
        **{
            "/liabilities/get": ProviderError("/liabilities/get", "NO_LIABILITY_ACCOUNTS"),
            "/investments/holdings/get": ProviderError(
                "/investments/holdings/get", "PRODUCT_NOT_READY"
            ),
            "/transactions/recurring/get": ProviderError(
                "/transactions/recurring/get", "INVALID_PRODUCT"
            ),
        }
    )
    eng, writer, slept = make({"b1": bank})
    result, _ = run(eng)
    assert result.result == RunResult.OK
    detail = writer.commits[1]
    assert detail.product_states == {
        "liabilities": "not_applicable",
        "investments": "not_ready",
        "recurring": "not_enabled",
    }
    assert detail.batches == [] and slept == []


def test_not_applicable_is_not_called_until_accounts_change() -> None:
    na = products(liabilities=ProductState.NOT_APPLICABLE)
    bank = good_bank()
    eng, _, _ = make({"b1": bank}, [bank_state("b1", products=na)])
    run(eng, trigger="manual")
    assert not bank.calls_to("/liabilities/get")
    # A new account appears: call again.
    bank = good_bank()
    known = frozenset({"ovBB5NEKbPcbQg7pX7R3TPbdd4oLpJCX94qe7"})
    eng, writer, _ = make({"b1": bank}, [bank_state("b1", products=na, open_account_ids=known)])
    run(eng, trigger="manual")
    assert bank.calls_to("/liabilities/get")
    assert writer.commits[1].product_states["liabilities"] == "active"


def test_unknown_error_is_a_bug_logged_with_its_request_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    err = ProviderError("/transactions/recurring/get", "SOMETHING_NEW", request_id="rid-9")
    bank = good_bank(**{"/transactions/recurring/get": err})
    eng, writer, slept = make({"b1": bank})
    with caplog.at_level("WARNING"):
        result, _ = run(eng)
    assert result.result == RunResult.PARTIAL
    assert (result.banks[0].error_code, result.banks[0].request_id) == ("SOMETHING_NEW", "rid-9")
    assert "rid-9" in caplog.text and slept == []
    assert len(writer.commits) == 2  # phase 1 and the rest of phase 2 still commit
    assert writer.failures == [(7, "b1", "SOMETHING_NEW", "rid-9")]
    assert writer.failure_calls == [("/transactions/recurring/get", None, 0)]
    assert "access-sandbox" not in caplog.text


def test_missing_token_and_skipped_banks() -> None:
    states = [
        bank_state("b1"),
        bank_state("relogin", status="login_required", error_code="ITEM_LOGIN_REQUIRED"),
        bank_state("old", status="archived", archived=True),
    ]
    eng, _writer, _ = make({"b1": good_bank()}, states, secrets=MemorySecretStore())
    result, progress = run(eng)
    res = {b.item_id: b for b in result.banks}
    assert set(res) == {"b1", "relogin"}
    assert res["b1"].error_code == "ACCESS_TOKEN_MISSING"
    assert res["relogin"].result == RunResult.NEEDS_USER
    assert {s[0] for s in progress.events[0][1][0]} == {"b1"}
    assert result.result == RunResult.PARTIAL


def test_writer_failure_fails_only_that_bank() -> None:
    eng, writer, _ = make({"b1": good_bank(), "b2": good_bank()})
    writer.fail_commit_for.add("b1")
    result, _ = run(eng)
    res = {b.item_id: b.result for b in result.banks}
    assert res == {"b1": RunResult.FAILED, "b2": RunResult.OK}


def test_closed_and_excluded_accounts() -> None:
    gone = "acct-no-longer-returned"
    excluded = "ovBB5NEKbPcbQg7pX7R3TPbdd4oLpJCX94qe7"
    deselected = "acct-deselected-in-update-mode"  # excluded, no longer returned
    state = bank_state(
        "b1",
        open_account_ids=frozenset({gone, excluded, deselected}),
        excluded_account_ids=frozenset({excluded, deselected}),
    )
    eng, writer, _ = make({"b1": good_bank()}, [state])
    run(eng)
    fresh = writer.commits[0]
    assert fresh.closed_account_ids == [gone]  # the excluded one is never closed
    assert excluded not in {
        r["account_id"] for r in batch(fresh, "transactions").rows["transactions"]
    }
    assert excluded not in {r["account_id"] for r in batch(fresh, "accounts").rows["balances"]}


# --- cancel --------------------------------------------------------------------------------


def test_cancel_drops_the_bank_in_flight() -> None:
    cancel = FlagCancel()

    class CancelDuringSync(FakeProvider):
        def sync_transactions(self, access_token: str, page: Any) -> Any:
            out = super().sync_transactions(access_token, page)
            cancel.cancel()
            return out

    bank = CancelDuringSync()
    bank._scripts = good_bank()._scripts
    eng, writer, _ = make({"b1": bank})
    result, progress = run(eng, cancel=cancel)
    assert result.result == RunResult.CANCELLED
    assert result.banks[0].result == RunResult.CANCELLED
    # Cursor unchanged: nothing of the bank is committed but its calls.
    (evidence,) = writer.commits
    assert_evidence_only(evidence)
    assert [c.endpoint for c in evidence.calls] == [
        "/item/get",
        "/accounts/get",
        "/transactions/sync",
    ]
    assert writer.failures == [(7, "b1", "CANCELLED", None)]
    assert progress.events[0][0] == "plan"


def test_cancel_while_waiting_to_retry() -> None:
    cancel = FlagCancel()
    down = ProviderError("/accounts/get", "RATE_LIMIT_EXCEEDED")
    eng, writer, _ = make({"b1": good_bank(**{"/accounts/get": down})})
    eng.sleep = lambda s: cancel.cancel()
    result, _ = run(eng, cancel=cancel)
    assert result.banks[0].result == RunResult.CANCELLED
    (evidence,) = writer.commits
    assert_evidence_only(evidence)
    assert evidence.calls[-1].data["error_code"] == "RATE_LIMIT_EXCEEDED"


def test_progress_uses_learned_timings() -> None:
    eng, _, _ = make(
        {"b1": good_bank()}, timings=lambda item, step: 1234 if step == "item" else None
    )
    _, progress = run(eng)
    plan = dict((s, ms) for _, s, ms in progress.events[0][1][0])
    assert plan["item"] == 1234 and plan["transactions"] == 2500
    finished = [e[1][1] for e in progress.events if e[0] == "finished"]
    assert finished[:3] == ["item", "accounts", "transactions"]
    pages = [e for e in progress.events if e[0] == "progress"]
    assert pages and pages[0][1][:2] == ("b1", "transactions")


@pytest.mark.parametrize(
    ("results", "cancelled", "expected"),
    [
        ([], False, RunResult.OK),
        ([RunResult.OK, RunResult.OK], False, RunResult.OK),
        ([RunResult.FAILED], False, RunResult.FAILED),
        ([RunResult.FAILED, RunResult.OK], False, RunResult.PARTIAL),
        ([RunResult.PARTIAL], False, RunResult.PARTIAL),
        ([RunResult.NEEDS_USER, RunResult.OK], False, RunResult.NEEDS_USER),
        ([RunResult.OK], True, RunResult.CANCELLED),
    ],
)
def test_run_result(results: list[RunResult], cancelled: bool, expected: RunResult) -> None:
    from tallyport.contracts.services import BankResult

    banks = [BankResult(f"b{i}", r) for i, r in enumerate(results)]
    assert engine_mod._run_result(banks, cancelled) == expected


def test_pages_discarded_by_a_restart_keep_their_request_ids() -> None:
    page = {"added": [], "modified": [], "removed": [], "has_more": True}
    restart = ProviderError(
        "/transactions/sync", "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION", request_id="m-1"
    )
    last = {"added": [], "modified": [], "removed": [], "next_cursor": "C9", "has_more": False}
    bank = good_bank(
        **{
            "/transactions/sync": [
                page | {"next_cursor": "P1", "request_id": "p-1"},
                restart,
                last | {"request_id": "p-2"},
            ]
        }
    )
    eng, writer, _ = make({"b1": bank})
    run(eng)
    fresh = writer.commits[0]
    sync_ids = [c.request_id for c in fresh.calls if c.endpoint == "/transactions/sync"]
    assert sync_ids == ["p-1", "m-1", "p-2"]  # the discarded page is still evidence
    assert batch(fresh, "transactions").raw[-1].request_id == "p-2"


def test_an_account_included_again_resets_the_transactions_cursor() -> None:
    bank = good_bank()
    state = bank_state("b1", cursor="C-OLD", resync_transactions=True)
    eng, writer, _ = make({"b1": bank}, [state])
    run(eng)
    assert bank.calls_to("/transactions/sync")[0].args["cursor"] is None
    assert batch(writer.commits[0], "transactions").cursor  # a fresh cursor is stored


def test_bank_threads_never_read_the_database() -> None:
    from tallyport.products.base import InvestmentHistory

    calls: list[str] = []
    hist = InvestmentHistory("2025-01-01", NOW - dt.timedelta(days=3))
    ok = ProductStatus(ProductState.ACTIVE, NOW - dt.timedelta(hours=1))

    class Watched(MemoryState):
        def items(self) -> list[Any]:
            calls.append(threading.current_thread().name)
            return super().items()

        def account_currency(self, item_id: str, account_id: str) -> Any:
            raise AssertionError("no per-call database reads")

    state = bank_state(
        "b1",
        investment_history=hist,
        products={"investments": ok},
        currencies={"acct": ("CAD", False)},
    )
    bank = good_bank()
    writer = FakeWriter()
    provider = RoutingProvider({"access-sandbox-b1": bank})
    eng = Engine(7, provider, writer, Watched([state]), secrets_for("b1"), clock=clock)
    run(eng, trigger="manual")
    assert calls == [threading.current_thread().name]
    assert eng.lookups.account_currency("b1", "acct") == ("CAD", False)
    # The preloaded history settles the window: the last 30 days only.
    start = bank.calls_to("/investments/transactions/get")[0].args["start_date"]
    assert start == NOW.date() - dt.timedelta(days=30)
