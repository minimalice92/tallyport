# SPDX-License-Identifier: Apache-2.0
"""LocalLinkSession: contracts.services.LinkSession for Direct-style providers.

Modes (rule 7, F1, F2, F25, F38):
- new and replace: LinkRequest.new (transactions, consent for liabilities and
  investments, 730 days, no redirect_uri). Refused when the provider's connection
  budget is used up (rule 3). Replace links again; the worker then suggests
  account matches (sync.replace) for the tray's assign-accounts dialog.
- relogin: update mode on the Item's own access token; no new Item.
- update_accounts: update mode with account selection; accounts no longer shared
  are closed (closed_at), so their history stays but nothing new is written.

Exchange first (rule 17): the public token is exchanged inside the page's request,
before the browser gets its reply, and the access token goes straight into the
secret store. A transient exchange failure is retried until the public token's
30 minutes are up; nothing else is ever retried, and no link is ever repeated.
Only then is the connection recorded in the database (items row, accounts) through
the writer, as a run with trigger "link".
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from tallyport import branding
from tallyport.contracts.platform import SecretStore
from tallyport.contracts.products import ErrorAction, ItemContext, ProductState, classify
from tallyport.contracts.provider import (
    ConnectionProvider,
    Exchange,
    LinkRequest,
    ProviderError,
)
from tallyport.contracts.services import LinkMode, LinkOutcome
from tallyport.contracts.storage import ItemUpdate, SyncWriter
from tallyport.contracts.worker import RunResult, Trigger
from tallyport.link.page import LinkPage, PageResult
from tallyport.products.accounts import AccountsModule, account_ids
from tallyport.products.base import Clock, utc_iso
from tallyport.sync import health

log = logging.getLogger(__name__)

PUBLIC_TOKEN_LIFETIME: Final = dt.timedelta(minutes=30)
EXCHANGE_RETRY_S: Final = 5.0
BUDGET_EXHAUSTED: Final = "BUDGET_EXHAUSTED"
ACCESS_TOKEN_MISSING: Final = "ACCESS_TOKEN_MISSING"  # noqa: S105  # an error code


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass
class _Linked:
    exchange: Exchange | None = None
    error: ProviderError | None = None


class LocalLinkSession:
    def __init__(
        self,
        provider: ConnectionProvider,
        secrets: SecretStore,
        writer: SyncWriter,
        *,
        client_user_id: str,
        items_used: Callable[[], int],
        open_accounts: Callable[[str], frozenset[str]] = lambda item_id: frozenset(),
        identity: branding.Identity | None = None,
        app_version: str = "0.0.0",
        text: Callable[[str], str] | None = None,
        clock: Callable[[], dt.datetime] = _utc_now,
        local_clock: Clock | None = None,
        sleep: Callable[[float], None] = time.sleep,
        exchange_retry_s: float = EXCHANGE_RETRY_S,
    ) -> None:
        if not client_user_id:
            raise ValueError("client_user_id (a random per-install UUID) is required")
        self.provider = provider
        self.secrets = secrets
        self.writer = writer
        self.client_user_id = client_user_id
        self.items_used = items_used
        self.open_accounts = open_accounts
        self.identity = identity or branding.identity()
        self.app_version = app_version
        self.text = text
        self.clock = clock
        self.sleep = sleep
        self.exchange_retry_s = exchange_retry_s
        self.accounts = AccountsModule(local_clock or (lambda: clock().astimezone()))
        self.page: LinkPage | None = None  # the live page, for the caller and tests

    # --- LinkSession -------------------------------------------------------------------------
    def run(
        self, mode: LinkMode, item_id: str | None, open_browser: Callable[[str], None]
    ) -> LinkOutcome:
        mode = LinkMode(mode)
        update_mode = mode in (LinkMode.RELOGIN, LinkMode.UPDATE_ACCOUNTS)
        token: str | None = None
        if update_mode:
            if not item_id:
                raise ValueError(f"{mode} needs the Item's id")
            token = self.secrets.get(self.identity.cred_item(item_id))
            if not token:
                return LinkOutcome(mode, item_id, error_code=ACCESS_TOKEN_MISSING)
            request = LinkRequest.update(
                self.identity.link_client_name,
                self.client_user_id,
                token,
                account_selection=mode is LinkMode.UPDATE_ACCOUNTS,
            )
        else:
            limits = self.provider.limits()
            if limits.max_connections is not None and self.items_used() >= limits.max_connections:
                return LinkOutcome(mode, None, error_code=BUDGET_EXHAUSTED)
            request = LinkRequest.new(self.identity.link_client_name, self.client_user_id)

        try:
            link_token = self.provider.create_link_token(request)
        except ProviderError as err:
            return LinkOutcome(
                mode,
                item_id if update_mode else None,
                error_code=err.error_code,
                request_id=err.request_id,
            )

        linked = _Linked()

        def on_result(result: PageResult) -> tuple[bool, str]:
            if result.kind != "success":
                return True, "link.closed"
            if update_mode:
                return True, "link.done"
            linked.exchange, linked.error = self._exchange_and_store(result)
            if linked.exchange is None:
                return False, "link.failed"
            return True, "link.done"

        page = LinkPage(link_token.link_token, on_result, text=self.text)
        self.page = page
        timeout = (link_token.expires_at - self.clock()).total_seconds()
        open_browser(page.url)
        result = page.serve(timeout)

        if result.kind != "success":
            return LinkOutcome(
                mode,
                item_id if update_mode else None,
                exit_status=result.exit_status or result.kind,
                error_code=result.error_code,
            )
        if update_mode:
            assert item_id is not None and token is not None
            return self._after_update(mode, item_id, token)
        if linked.exchange is None:
            failed = linked.error
            return LinkOutcome(
                mode,
                None,
                error_code=failed.error_code if failed else "EXCHANGE_FAILED",
                request_id=failed.request_id if failed else None,
            )
        return self._record_new(mode, linked.exchange, result)

    # --- exchange first (rule 17) ---------------------------------------------------------
    def _exchange_and_store(
        self, result: PageResult
    ) -> tuple[Exchange | None, ProviderError | None]:
        assert result.public_token
        deadline = self.clock() + PUBLIC_TOKEN_LIFETIME
        while True:
            try:
                exchange = self.provider.exchange_public_token(result.public_token)
            except ProviderError as err:
                if classify(err.error_code) is ErrorAction.TRANSIENT and self.clock() < deadline:
                    log.warning("exchange retry: %s request_id=%s", err.error_code, err.request_id)
                    self.sleep(self.exchange_retry_s)
                    continue
                log.error("exchange failed: %s request_id=%s", err.error_code, err.request_id)
                return None, err
            break
        # The Item exists at Plaid now: store its token before anything else.
        self.secrets.set(self.identity.cred_item(exchange.item_id), exchange.access_token)
        return exchange, None

    # --- recording ---------------------------------------------------------------------------
    def _record_new(self, mode: LinkMode, exchange: Exchange, page: PageResult) -> LinkOutcome:
        iid = exchange.item_id
        update = ItemUpdate(run_id=0, item_id=iid, phase="link")
        update.calls.append(exchange.response)
        now = self.clock()
        update.item_fields = {
            "provider": self.provider.name,
            "plaid_env": self.provider.environment.value,
            "institution_id": page.institution_id,
            "institution_name": page.institution_name or "",
            "status": "active",
            "linked_at": utc_iso(now),
            "plaid_json": "{}",
            "plaid_api_version": exchange.response.plaid_api_version,
        }
        error: ProviderError | None = None
        try:
            got = self.provider.get_item(exchange.access_token)
            update.calls.append(got)
            update.item_fields |= health.item_fields(got)
            accounts = self.provider.get_accounts(exchange.access_token)
            update.calls.append(accounts)
            update.batches.append(self.accounts.normalize(self._ctx(iid), [accounts]))
        except ProviderError as err:
            # The token is stored; the first sync fills in what is missing here.
            update.calls.append(health.error_response(err))
            error = err
        self._commit(update)
        return LinkOutcome(
            mode,
            iid,
            error_code=error.error_code if error else None,
            request_id=error.request_id if error else exchange.response.request_id,
        )

    def _after_update(self, mode: LinkMode, item_id: str, token: str) -> LinkOutcome:
        update = ItemUpdate(run_id=0, item_id=item_id, phase="link")
        try:
            got = self.provider.get_item(token)
            update.calls.append(got)
            update.item_fields |= health.item_fields(got)
            if mode is LinkMode.UPDATE_ACCOUNTS:
                accounts = self.provider.get_accounts(token)
                update.calls.append(accounts)
                update.batches.append(self.accounts.normalize(self._ctx(item_id), [accounts]))
                deselected = self.open_accounts(item_id) - account_ids(accounts)
                update.closed_account_ids = sorted(deselected)
        except ProviderError as err:
            update.calls.append(health.error_response(err))
            self._commit(update)
            return LinkOutcome(mode, item_id, error_code=err.error_code, request_id=err.request_id)
        self._commit(update)
        return LinkOutcome(mode, item_id, error_code=health.item_error(got))

    def _ctx(self, item_id: str) -> ItemContext:
        return ItemContext(
            item_id=item_id,
            access_token="",
            product_state=ProductState.ACTIVE,
            cursor=None,
            consented_products=frozenset(),
        )

    def _commit(self, update: ItemUpdate) -> None:
        run_id = self.writer.begin_run(Trigger.LINK, self.app_version)
        update.run_id = run_id
        try:
            self.writer.commit_item(update)
        except Exception:
            self.writer.finish_run(run_id, RunResult.FAILED, "LINK_RECORD_FAILED")
            raise
        self.writer.finish_run(run_id, RunResult.OK, None)


__all__ = ["BUDGET_EXHAUSTED", "PUBLIC_TOKEN_LIFETIME", "LocalLinkSession"]
