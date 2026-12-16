# SPDX-License-Identifier: Apache-2.0
"""The sync engine: contracts.services.SyncEngine (F3, F5, F32; rules 18, 21, 23).

A run, as the plan's "Sync performance and progress" section describes it:

1. Plan first: for each bank that can sync, the due steps, with expected times
   (learned timings from the caller, else each module's default weight).
2. Banks in parallel, up to `max_parallel`, each in its own thread. Phase 1
   (/item/get, /accounts/get, the transactions sync, and a bank refresh when the
   user asked for one) commits as soon as it finishes; phase 2 (liabilities,
   investments, recurring) follows and commits on its own.
3. One writer: every database call goes through one writer thread (SerialWriter).
   Each phase of a bank is one ItemUpdate, committed whole or not at all, with its
   cursor (N5).
4. Errors by error_code only (classify plus each module's own entries): transient
   ones retry with backoff (1, 4, 15 minutes), never re-linking or creating an
   Item (rule 3); errors that need the user stop that bank and mark it; product
   errors such as NO_LIABILITY_ACCOUNTS mark the product; anything unknown is a
   BUG, logged with its request_id. One bank failing never stops the others.
5. Cancel is checked between pages and steps; the bank in flight is dropped, its
   cursor unchanged; banks already committed stay committed.

The core loop only talks to the ProductModule interface; optional module hooks
(`item_fields`, `counts`) are looked up by name, never by product.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Final, TypeVar

from tallyport import branding
from tallyport.contracts.platform import SecretStore
from tallyport.contracts.products import (
    RETRY_BACKOFF_MINUTES,
    DueContext,
    ErrorAction,
    ItemContext,
    NormalizedBatch,
    Phase,
    ProductModule,
    ProductState,
)
from tallyport.contracts.provider import ConnectionProvider, ProviderError, RawResponse
from tallyport.contracts.services import BankResult, CancelToken, ProgressSink, SyncResult
from tallyport.contracts.storage import ItemUpdate, SyncWriter
from tallyport.contracts.worker import RunResult, Trigger
from tallyport.products import build_registry
from tallyport.products.accounts import AccountsModule, account_currencies, account_ids
from tallyport.products.base import (
    Cancelled,
    Clock,
    InvestmentHistory,
    action_for,
    local_now,
)
from tallyport.sync import health
from tallyport.sync.state import ItemState, StateSource
from tallyport.sync.writer import SerialWriter

log = logging.getLogger(__name__)

T = TypeVar("T")

STEP_ITEM: Final = "item"
STEP_ACCOUNTS: Final = "accounts"
STEP_REFRESH: Final = "refresh"
DEFAULT_ITEM_MS: Final = 600
DEFAULT_REFRESH_MS: Final = 10_000
WAIT_SLICE_S: Final = 0.5  # cancel is checked this often while waiting to retry
REASON_RETRY: Final = "waiting.retry"  # glossary key: "waiting for Plaid, retry in n s"
CANCELLED: Final = "CANCELLED"  # record_failure's code for a bank rolled back by Cancel

# Product errors that mark the product and let the bank carry on.
_PRODUCT_STATE: Final = {
    ErrorAction.NOT_APPLICABLE: ProductState.NOT_APPLICABLE,
    ErrorAction.NOT_ENABLED: ProductState.NOT_ENABLED,
    ErrorAction.RETRY_NEXT_RUN: ProductState.NOT_READY,
}

Timings = Callable[[str, str], int | None]  # (item_id, step) -> learned expected ms


class _BankStopped(Exception):
    """A bank's run ends early; `result` says how."""

    def __init__(
        self,
        result: RunResult,
        code: str | None,
        request_id: str | None,
        err: ProviderError | None = None,
    ) -> None:
        super().__init__(code)
        self.result, self.code, self.request_id, self.err = result, code, request_id, err


def _call_details(err: ProviderError | None) -> dict[str, Any]:
    """record_failure's keyword arguments from the failed call (contract v3)."""
    if err is None:
        return {}
    return {
        "endpoint": err.endpoint,
        "http_status": err.http_status,
        "duration_ms": err.duration_ms,
    }


@dataclass
class _RunLookups:
    """products.base.Lookups for this run, from memory only (bank threads never touch
    the database): account currencies from this run's /accounts/get, else the
    stored balances; investment history as loaded before the run."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stored: dict[str, Mapping[str, tuple[str, bool]]] = {}
        self._fresh: dict[str, dict[str, tuple[str, bool]]] = {}
        self._history: dict[str, InvestmentHistory | None] = {}

    def load(self, items: Sequence[ItemState]) -> None:
        with self._lock:
            for i in items:
                self._stored[i.item_id] = i.currencies
                self._history[i.item_id] = i.investment_history

    def account_currency(self, item_id: str, account_id: str) -> tuple[str, bool] | None:
        with self._lock:
            return self._fresh.get(item_id, {}).get(account_id) or self._stored.get(
                item_id, {}
            ).get(account_id)

    def investment_history(self, item_id: str) -> InvestmentHistory | None:
        with self._lock:
            return self._history.get(item_id)

    def remember(self, item_id: str, resp: RawResponse) -> None:
        with self._lock:
            self._fresh[item_id] = account_currencies(resp)


class Engine:
    """SyncEngine over a ConnectionProvider, a SyncWriter and the database state.

    The worker owns the run: it calls begin_run, builds the engine with that run_id,
    and calls finish_run (and finishes the progress bar) after run() returns."""

    def __init__(
        self,
        run_id: int,
        provider: ConnectionProvider,
        writer: SyncWriter,
        state: StateSource,
        secrets: SecretStore,
        *,
        identity: branding.Identity | None = None,
        modules: Sequence[ProductModule] | None = None,
        clock: Clock = local_now,
        sleep: Callable[[float], None] = time.sleep,
        backoff_s: Sequence[float] | None = None,
        timings: Timings | None = None,
    ) -> None:
        self.provider = provider
        self.state = state
        self.secrets = secrets
        self.identity = identity or branding.identity()
        self.run_id = run_id
        self._local = threading.local()  # per bank thread: recording provider, pending update
        # The failed call behind a bank's "partial" result; one key per bank thread.
        self._failed_calls: dict[str, ProviderError] = {}
        self.clock = clock
        self.sleep = sleep
        self.backoff_s = tuple(
            backoff_s if backoff_s is not None else (m * 60 for m in RETRY_BACKOFF_MINUTES)
        )
        self.timings: Timings = timings or (lambda item_id, step: None)
        self.lookups = _RunLookups()
        self.modules: tuple[ProductModule, ...] = tuple(
            modules if modules is not None else build_registry(clock, self.lookups)
        )
        self.accounts = AccountsModule(clock)
        self._writer_target = writer

    # --- SyncEngine ------------------------------------------------------------------------
    def run(
        self,
        trigger: str,
        *,
        refresh: bool,
        cancel: CancelToken,
        progress: ProgressSink,
        max_parallel: int = 4,
    ) -> SyncResult:
        writer = SerialWriter(self._writer_target)
        try:
            run_id = self.run_id
            items = self.state.items()
            self.lookups.load(items)
            sync_now = trigger == Trigger.MANUAL
            banks = [i for i in items if i.syncable]
            plan = [(i, self._due_modules(i, trigger, sync_now)) for i in banks]
            progress.plan(
                [
                    (i.item_id, step, ms)
                    for i, modules in plan
                    for step, ms in self._planned_steps(i, modules, refresh)
                ]
            )
            results: list[BankResult] = [
                BankResult(i.item_id, RunResult.NEEDS_USER, error_code=i.error_code)
                for i in items
                if not i.archived and not i.syncable and i.status != "removed"
            ]
            with ThreadPoolExecutor(
                max_workers=max(1, max_parallel), thread_name_prefix="bank"
            ) as pool:
                futures = [
                    pool.submit(
                        self._bank, writer, run_id, i, trigger, sync_now, refresh, cancel, progress
                    )
                    for i in banks
                ]
                results += [f.result() for f in futures]
            return SyncResult(run_id, _run_result(results, cancel.cancelled()), results)
        finally:
            writer.shutdown()

    # --- planning ------------------------------------------------------------------------
    def _due_modules(self, item: ItemState, trigger: str, sync_now: bool) -> list[ProductModule]:
        now = self.clock()
        due = []
        for m in self.modules:
            status = item.product(m.name)
            ctx = DueContext(
                now=now,
                trigger=trigger,
                sync_now=sync_now,
                last_success=status.last_success,
                # Optimistic: a step that turns out not due finishes at once (0 ms).
                new_transactions_this_run=True,
            )
            if m.due(self._ctx(item, m, ""), ctx):
                due.append(m)
        return due

    def _planned_steps(
        self, item: ItemState, modules: Sequence[ProductModule], refresh: bool
    ) -> list[tuple[str, int]]:
        def ms(step: str, default: int) -> int:
            return self.timings(item.item_id, step) or default

        steps = [(STEP_ITEM, ms(STEP_ITEM, DEFAULT_ITEM_MS))]
        if refresh:
            steps.append((STEP_REFRESH, ms(STEP_REFRESH, DEFAULT_REFRESH_MS)))
        steps.append((STEP_ACCOUNTS, ms(STEP_ACCOUNTS, self.accounts.default_weight_ms)))
        steps += [(m.name, ms(m.name, m.default_weight_ms)) for m in modules]
        return steps

    def _ctx(self, item: ItemState, module: ProductModule, token: str) -> ItemContext:
        status = item.product(module.name)
        return ItemContext(
            item_id=item.item_id,
            access_token=token,
            product_state=status.state,
            cursor=None if item.resync_transactions else item.cursor,
            consented_products=frozenset(),
            last_success=status.last_success,
            first_run=status.last_success is None,
            excluded_account_ids=item.excluded_account_ids,
        )

    # --- one bank -------------------------------------------------------------------------
    def _bank(
        self,
        writer: SerialWriter,
        run_id: int,
        item: ItemState,
        trigger: str,
        sync_now: bool,
        refresh: bool,
        cancel: CancelToken,
        progress: ProgressSink,
    ) -> BankResult:
        result = BankResult(item.item_id, RunResult.OK)
        self._local.provider = _Recording(self.provider)
        self._local.pending = None
        try:
            self._sync_bank(
                writer, run_id, item, trigger, sync_now, refresh, cancel, progress, result
            )
        except Cancelled:
            result.result = RunResult.CANCELLED
            self._evidence(writer)
            writer.record_failure(run_id, item.item_id, CANCELLED, None)  # not an error
        except _BankStopped as stop:
            self._evidence(writer)
            result.result = stop.result
            result.error_code, result.request_id = stop.code, stop.request_id
            if stop.code:
                writer.record_failure(
                    run_id, item.item_id, stop.code, stop.request_id, **_call_details(stop.err)
                )
        except Exception as ex:  # one bank failing never stops the others
            log.exception("bank %s failed: %s", item.item_id, type(ex).__name__)
            result.result = RunResult.FAILED
            result.error_code = "INTERNAL"
            self._evidence(writer)
            writer.record_failure(run_id, item.item_id, "INTERNAL", None)
        return result

    def _bank_provider(self) -> ConnectionProvider:
        provider: ConnectionProvider = self._local.provider
        return provider

    def _track(self, update: ItemUpdate | None) -> None:
        """The update this bank thread is building; its calls go there."""
        self._local.pending = update
        if update is not None:
            self._local.provider.sink = update.calls

    def _evidence(self, writer: SerialWriter) -> None:
        """A bank that stops keeps its data uncommitted (rolled back), but the Plaid
        calls it made are still recorded with their request_ids (rule 13)."""
        update: ItemUpdate | None = getattr(self._local, "pending", None)
        self._local.pending = None
        if update is None or not update.calls:
            return
        evidence = ItemUpdate(run_id=update.run_id, item_id=update.item_id, phase=update.phase)
        evidence.calls = list(update.calls)
        try:
            writer.commit_item(evidence)
        except Exception as ex:
            log.error(
                "could not record the calls of bank %s: %s", update.item_id, type(ex).__name__
            )

    def _sync_bank(
        self,
        writer: SerialWriter,
        run_id: int,
        item: ItemState,
        trigger: str,
        sync_now: bool,
        refresh: bool,
        cancel: CancelToken,
        progress: ProgressSink,
        result: BankResult,
    ) -> None:
        token = self.secrets.get(self.identity.cred_item(item.item_id))
        if not token:
            raise _BankStopped(RunResult.FAILED, "ACCESS_TOKEN_MISSING", None)
        iid = item.item_id
        fresh = ItemUpdate(run_id=run_id, item_id=iid, phase=Phase.FRESH.value)
        self._track(fresh)

        def check() -> None:
            if cancel.cancelled():
                raise Cancelled

        # Phase 1: health, (refresh), accounts, transactions.
        check()
        with _commit_status_on_stop(self, writer, fresh):
            got = self._required(
                progress,
                cancel,
                fresh,
                iid,
                STEP_ITEM,
                lambda: self._bank_provider().get_item(token),
            )
        fresh.item_fields |= health.item_fields(got)
        with _commit_status_on_stop(self, writer, fresh):
            accounts_raw, consented = self._phase1_calls(
                progress, cancel, fresh, iid, token, refresh, got
            )
        self.lookups.remember(iid, accounts_raw)
        ctx = self._ctx(item, self.accounts, token)
        fresh.batches.append(self.accounts.normalize(ctx, [accounts_raw]))
        returned = account_ids(accounts_raw)
        # Plaid stopped returning it: closed. An excluded account is left alone; update
        # mode's de-selected accounts are excluded, not closed (plan: update mode).
        gone = item.open_account_ids - returned - item.excluded_account_ids
        fresh.closed_account_ids = sorted(gone)
        accounts_changed = bool(returned - item.open_account_ids) and bool(item.open_account_ids)

        states: dict[str, ProductState] = {}
        with _commit_status_on_stop(self, writer, fresh):
            for module in [m for m in self.modules if m.phase is Phase.FRESH]:
                self._run_module(
                    progress,
                    cancel,
                    fresh,
                    item,
                    module,
                    token,
                    consented,
                    trigger,
                    sync_now,
                    accounts_changed,
                    False,
                    states,
                    result,
                )
        new_transactions = result.added + result.modified > 0
        fresh.product_states = {k: v.value for k, v in states.items()}
        fresh.item_fields |= health.synced_at(self.clock())
        check()
        writer.commit_item(fresh)
        self._track(None)

        # Phase 2: liabilities, investments, recurring.
        detail = ItemUpdate(run_id=run_id, item_id=iid, phase=Phase.DETAIL.value)
        self._track(detail)
        states = {}
        with _commit_status_on_stop(self, writer, detail):
            for module in [m for m in self.modules if m.phase is Phase.DETAIL]:
                check()
                self._run_module(
                    progress,
                    cancel,
                    detail,
                    item,
                    module,
                    token,
                    consented,
                    trigger,
                    sync_now,
                    accounts_changed,
                    new_transactions,
                    states,
                    result,
                )
        detail.product_states = {k: v.value for k, v in states.items()}
        if detail.batches or detail.calls:
            detail.item_fields |= health.synced_at(self.clock())
            check()
            writer.commit_item(detail)
        self._track(None)
        if result.result == RunResult.PARTIAL and result.error_code:
            writer.record_failure(
                run_id,
                iid,
                result.error_code,
                result.request_id,
                **_call_details(self._failed_calls.get(iid)),
            )

    def _phase1_calls(
        self,
        progress: ProgressSink,
        cancel: CancelToken,
        fresh: ItemUpdate,
        iid: str,
        token: str,
        refresh: bool,
        got: RawResponse,
    ) -> tuple[RawResponse, frozenset[str]]:
        code = health.item_error(got)
        if code is not None and action_for({}, code) in health.NEEDS_USER:
            raise _BankStopped(RunResult.NEEDS_USER, code, got.request_id)
        if refresh:
            if cancel.cancelled():
                raise Cancelled
            try:
                self._step(
                    progress,
                    cancel,
                    fresh,
                    iid,
                    STEP_REFRESH,
                    lambda: self._bank_provider().refresh_transactions(token),
                )
            except _ProductError as ex:  # e.g. PRODUCTS_NOT_SUPPORTED: no refresh here
                log.info("refresh not available for %s: %s", iid, ex.err.error_code)
        if cancel.cancelled():
            raise Cancelled
        accounts = self._required(
            progress,
            cancel,
            fresh,
            iid,
            STEP_ACCOUNTS,
            lambda: self._bank_provider().get_accounts(token),
        )
        return accounts, health.consented_products(got)

    def _required(
        self,
        progress: ProgressSink,
        cancel: CancelToken,
        update: ItemUpdate,
        item_id: str,
        step: str,
        call: Callable[[], RawResponse],
    ) -> RawResponse:
        """A step the bank can't sync without: its failure fails the bank."""
        try:
            return self._step(progress, cancel, update, item_id, step, call)
        except _ProductError as ex:
            raise _BankStopped(
                RunResult.FAILED, ex.err.error_code, ex.err.request_id, ex.err
            ) from None

    def _run_module(
        self,
        progress: ProgressSink,
        cancel: CancelToken,
        update: ItemUpdate,
        item: ItemState,
        module: ProductModule,
        token: str,
        consented: frozenset[str],
        trigger: str,
        sync_now: bool,
        accounts_changed: bool,
        new_transactions: bool,
        states: dict[str, ProductState],
        result: BankResult,
    ) -> bool:
        """Fetch and normalize one product into `update`. True if it ran."""
        status = item.product(module.name)
        state = status.state
        if accounts_changed and state is ProductState.NOT_APPLICABLE:
            state = ProductState.ACTIVE  # "stop calling until accounts change"
        ctx = ItemContext(
            item_id=item.item_id,
            access_token=token,
            product_state=state,
            cursor=None if item.resync_transactions else item.cursor,
            consented_products=consented,
            last_success=status.last_success,
            first_run=status.last_success is None,
            excluded_account_ids=item.excluded_account_ids,
        )
        due_ctx = DueContext(
            now=self.clock(),
            trigger=trigger,
            sync_now=sync_now,
            last_success=status.last_success,
            new_transactions_this_run=new_transactions,
        )
        if not module.due(ctx, due_ctx):
            progress.step_finished(item.item_id, module.name, 0)
            return False

        def on_page(pages: int, has_more: bool) -> None:
            progress.step_progress(item.item_id, module.name, pages, has_more)

        def fetch() -> list[RawResponse]:
            return module.fetch(self._bank_provider(), ctx, cancel.cancelled, on_page)

        try:
            raw = self._step(
                progress, cancel, update, item.item_id, module.name, fetch, module.errors
            )
        except _ProductError as ex:
            action = action_for(module.errors, ex.err.error_code)
            if action in _PRODUCT_STATE:
                states[module.name] = _PRODUCT_STATE[action]
                return False
            # A transient error that outlived its retries, or a BUG: this product
            # failed this run; the bank's other data still commits.
            log.warning(
                "%s for %s failed: %s request_id=%s",
                module.name,
                item.item_id,
                ex.err.error_code,
                ex.err.request_id,
            )
            result.result = RunResult.PARTIAL
            result.error_code, result.request_id = ex.err.error_code, ex.err.request_id
            self._failed_calls[item.item_id] = ex.err
            return False
        batch: NormalizedBatch = module.normalize(ctx, raw)
        update.batches.append(batch)
        states[module.name] = ProductState.ACTIVE
        hook = getattr(module, "item_fields", None)
        if callable(hook):
            update.item_fields |= hook(ctx, raw)
        counts = getattr(module, "counts", None)
        if callable(counts):
            a, m, r = counts(raw)
            result.added += a
            result.modified += m
            result.removed += r
        return True

    # --- calls, retries and errors ----------------------------------------------------------
    def _step(
        self,
        progress: ProgressSink,
        cancel: CancelToken,
        update: ItemUpdate,
        item_id: str,
        step: str,
        call: Callable[[], T],
        errors: Any = None,
    ) -> T:
        """Run one step with retries (every call is recorded by the bank's _Recording).

        Raises _BankStopped for errors that need the user, _ProductError for the rest."""
        progress.step_started(item_id, step)
        started = time.monotonic()
        attempt = 0
        while True:
            try:
                out = call()
            except ProviderError as err:  # already recorded by _Recording
                action = action_for(errors or {}, err.error_code)
                if action in health.NEEDS_USER:
                    update.item_fields |= health.error_fields(err.error_code, err.request_id)
                    raise _BankStopped(
                        RunResult.NEEDS_USER, err.error_code, err.request_id, err
                    ) from None
                if action is ErrorAction.TRANSIENT and attempt < len(self.backoff_s):
                    self._wait(progress, cancel, item_id, self.backoff_s[attempt])
                    attempt += 1
                    continue
                raise _ProductError(err) from None
            break
        progress.step_finished(item_id, step, int((time.monotonic() - started) * 1000))
        return out

    def _wait(
        self, progress: ProgressSink, cancel: CancelToken, item_id: str, seconds: float
    ) -> None:
        progress.waiting(item_id, REASON_RETRY, int(seconds))
        left = seconds
        while left > 0:
            if cancel.cancelled():
                raise Cancelled
            chunk = min(WAIT_SLICE_S, left)
            self.sleep(chunk)
            left -= chunk


class _commit_status_on_stop:  # used as a context manager
    """When a step needs the user, commit what the update holds (calls, the Item's
    new status) before the bank stops, so the tray shows "Re-login to <bank>"."""

    def __init__(self, engine: Engine, writer: SerialWriter, update: ItemUpdate) -> None:
        self.engine, self.writer, self.update = engine, writer, update

    def __enter__(self) -> None:
        return None

    def __exit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, tb: Any
    ) -> None:
        # The Item's new status is already in item_fields (from /item/get or _step).
        if isinstance(exc, _BankStopped) and exc.result is RunResult.NEEDS_USER:
            self.writer.commit_item(self.update)
            self.engine._track(None)  # committed with its calls


class _Recording:
    """A bank's provider: forwards every call and keeps each response, and each
    error as codes only, in `sink` (the update being built), so every request_id
    is recorded, including pages a pagination restart discards (rule 13)."""

    def __init__(self, provider: ConnectionProvider) -> None:
        self._provider = provider
        self.sink: list[RawResponse] = []

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._provider, name)
        if not callable(attr):
            return attr

        def call(*args: Any, **kwargs: Any) -> Any:
            try:
                out = attr(*args, **kwargs)
            except ProviderError as err:
                self.sink.append(health.error_response(err))
                raise
            if isinstance(out, RawResponse):
                self.sink.append(out)
            return out

        return call


class _ProductError(Exception):
    def __init__(self, err: ProviderError) -> None:
        super().__init__(err.error_code)
        self.err = err


def _run_result(banks: Sequence[BankResult], cancelled: bool) -> RunResult:
    if cancelled:
        return RunResult.CANCELLED
    results = {b.result for b in banks}
    if not results or results == {RunResult.OK}:
        return RunResult.OK
    failed = {RunResult.FAILED, RunResult.PARTIAL}
    if results <= {RunResult.FAILED}:
        return RunResult.FAILED
    if results & failed:
        return RunResult.PARTIAL
    return RunResult.NEEDS_USER


__all__ = ["CANCELLED", "REASON_RETRY", "STEP_ACCOUNTS", "STEP_ITEM", "STEP_REFRESH", "Engine"]
