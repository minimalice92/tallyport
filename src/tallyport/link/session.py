# SPDX-License-Identifier: Apache-2.0
"""LocalLinkSession: contracts.services.LinkSession for Direct-style providers.

Modes (rule 7, F1, F2, F25, F38):
- new and replace: LinkRequest.new (transactions, consent for liabilities and
  investments, 730 days, no redirect_uri). Refused when the provider's connection
  budget is used up (rule 3). Replace links again; the worker then suggests
  account matches (sync.replace) for the tray's assign-accounts dialog.
- relogin: update mode on the Item's own access token; no new Item.
- update_accounts: update mode with account selection; accounts no longer shared
  are handed to `on_deselected`, which marks them excluded (history kept) and has
  the tray offer to purge it, as Plaid recommends.

Exchange first (rule 17), inside the page's request, before the browser's reply:
the public token is exchanged (transient failures retried until its 30 minutes
are up; nothing else is retried and no link is ever repeated), the access token
stored with a few tries, and a minimal items row committed before any other Plaid
call, so a new connection is never an orphan. Details (/item/get, accounts) are a
second commit. Failures each have their own outcome code (LINK_NOT_SAVED,
LINK_MAY_EXIST, LINK_RECORD_FAILED) telling the user not to link again. The worker
owns the run (trigger "link") and passes its run_id.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import logging
import time
from collections.abc import Callable, Sequence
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
    RawResponse,
)
from tallyport.contracts.services import LinkMode, LinkOutcome
from tallyport.contracts.storage import ItemUpdate, SyncWriter
from tallyport.link.page import LinkPage, PageResult
from tallyport.products.accounts import AccountsModule, account_ids
from tallyport.products.base import Clock, utc_iso
from tallyport.storage.fieldmaps import exact_json
from tallyport.sync import health

log = logging.getLogger(__name__)

PUBLIC_TOKEN_LIFETIME: Final = dt.timedelta(minutes=30)
EXCHANGE_RETRY_S: Final = 5.0
STORE_ATTEMPTS: Final = 3
STORE_RETRY_S: Final = 1.0

# Outcome codes of this session (glossary keys for the tray in comments).
BUDGET_EXHAUSTED: Final = "BUDGET_EXHAUSTED"
ACCESS_TOKEN_MISSING: Final = "ACCESS_TOKEN_MISSING"  # noqa: S105  # an error code
# A bank connection was created but its key could not be saved in Credential
# Manager: don't link again (glossary: error.link_not_saved).
LINK_NOT_SAVED: Final = "LINK_NOT_SAVED"
# The exchange timed out and a retry then failed: the connection may exist at
# Plaid; don't link again (glossary: error.link_may_exist).
LINK_MAY_EXIST: Final = "LINK_MAY_EXIST"
# The key is saved but the connection could not be recorded in the database; the
# outcome carries its item_id (glossary: error.link_record_failed).
LINK_RECORD_FAILED: Final = "LINK_RECORD_FAILED"
# Errors after which an exchange request may have reached Plaid.
_UNCERTAIN: Final = frozenset({"TIMEOUT", "TRANSPORT_ERROR"})


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass
class _Linked:
    """What happened inside the page's request (exchange, store, first record)."""

    exchange: Exchange | None = None
    item_id: str | None = None
    error_code: str | None = None
    request_id: str | None = None


def stripped(resp: RawResponse) -> RawResponse:
    """The exchange response without its access token: what plaid_calls may keep."""
    data = {k: v for k, v in resp.data.items() if k != "access_token"}
    return dataclasses.replace(resp, data=data, text=exact_json(data))


class LocalLinkSession:
    """One Link session for the worker, which owns the run (trigger "link") and
    passes its run_id; this never calls begin_run or finish_run."""

    def __init__(
        self,
        run_id: int,
        provider: ConnectionProvider,
        secrets: SecretStore,
        writer: SyncWriter,
        *,
        client_user_id: str,
        items_used: Callable[[], int],
        open_accounts: Callable[[str], frozenset[str]],
        on_deselected: Callable[[str, Sequence[str]], None],
        identity: branding.Identity | None = None,
        text: Callable[[str], str] | None = None,
        clock: Callable[[], dt.datetime] = _utc_now,
        local_clock: Clock | None = None,
        sleep: Callable[[float], None] = time.sleep,
        exchange_retry_s: float = EXCHANGE_RETRY_S,
        store_retry_s: float = STORE_RETRY_S,
    ) -> None:
        if not client_user_id:
            raise ValueError("client_user_id (a random per-install UUID) is required")
        self.run_id = run_id
        self.provider = provider
        self.secrets = secrets
        self.writer = writer
        self.client_user_id = client_user_id
        self.items_used = items_used
        self.open_accounts = open_accounts
        self.on_deselected = on_deselected
        self.identity = identity or branding.identity()
        self.text = text
        self.clock = clock
        self.sleep = sleep
        self.exchange_retry_s = exchange_retry_s
        self.store_retry_s = store_retry_s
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
            self._link_first(result, linked)  # never raises
            if linked.error_code is not None:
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
        if linked.exchange is None or linked.error_code is not None:
            return LinkOutcome(
                mode,
                linked.item_id,
                error_code=linked.error_code or "EXCHANGE_FAILED",
                request_id=linked.request_id,
            )
        return self._record_details(mode, linked.exchange, result)

    # --- inside the page's request: exchange, store, record (rule 17) -------------------------
    def _link_first(self, result: PageResult, linked: _Linked) -> None:
        try:
            self._exchange(result, linked)
            if linked.exchange is None:
                return
            linked.item_id = linked.exchange.item_id
            if not self._store(linked.exchange):
                linked.error_code = LINK_NOT_SAVED
                return
            self._record_minimal(linked.exchange, result, linked)
        except Exception as ex:  # the page must always reply
            log.error("link: %s while saving the connection", type(ex).__name__)
            linked.error_code = linked.error_code or (
                LINK_NOT_SAVED if linked.exchange is not None else "EXCHANGE_FAILED"
            )

    def _exchange(self, result: PageResult, linked: _Linked) -> None:
        assert result.public_token
        deadline = self.clock() + PUBLIC_TOKEN_LIFETIME
        uncertain = False  # an earlier attempt may have reached Plaid
        while True:
            try:
                linked.exchange = self.provider.exchange_public_token(result.public_token)
                return
            except ProviderError as err:
                if classify(err.error_code) is ErrorAction.TRANSIENT and self.clock() < deadline:
                    uncertain = uncertain or err.error_code in _UNCERTAIN
                    log.warning("exchange retry: %s request_id=%s", err.error_code, err.request_id)
                    self.sleep(self.exchange_retry_s)
                    continue
                log.error("exchange failed: %s request_id=%s", err.error_code, err.request_id)
                transient = classify(err.error_code) is ErrorAction.TRANSIENT
                may_exist = uncertain and not transient
                linked.error_code = LINK_MAY_EXIST if may_exist else err.error_code
                linked.request_id = err.request_id
                return

    def _store(self, exchange: Exchange) -> bool:
        """The Item exists at Plaid now: its token goes into the secret store before
        anything else, with a few tries (Credential Manager can be briefly busy)."""
        target = self.identity.cred_item(exchange.item_id)
        for attempt in range(STORE_ATTEMPTS):
            try:
                self.secrets.set(target, exchange.access_token)
                return True
            except Exception as ex:
                log.error("saving the connection key failed: %s", type(ex).__name__)
                if attempt + 1 < STORE_ATTEMPTS:
                    self.sleep(self.store_retry_s)
        return False

    def _record_minimal(self, exchange: Exchange, page: PageResult, linked: _Linked) -> None:
        """An items row right away, before any other Plaid call, so the connection is
        never an orphan: the first sync fills in the rest if the details fail."""
        update = ItemUpdate(run_id=self.run_id, item_id=exchange.item_id, phase="link")
        update.calls.append(stripped(exchange.response))
        update.item_fields = {
            "provider": self.provider.name,
            "plaid_env": self.provider.environment.value,
            "institution_id": page.institution_id,
            "institution_name": page.institution_name or "",
            "status": "active",
            "linked_at": utc_iso(self.clock()),
            "plaid_json": "{}",
            "plaid_api_version": exchange.response.plaid_api_version,
        }
        try:
            self.writer.commit_item(update)
        except Exception as ex:
            log.error("recording the new connection failed: %s", type(ex).__name__)
            linked.error_code = LINK_RECORD_FAILED

    # --- after the page: details --------------------------------------------------------------
    def _record_details(self, mode: LinkMode, exchange: Exchange, page: PageResult) -> LinkOutcome:
        iid = exchange.item_id
        update = ItemUpdate(run_id=self.run_id, item_id=iid, phase="link")
        error: ProviderError | None = None
        try:
            got = self.provider.get_item(exchange.access_token)
            update.calls.append(got)
            update.item_fields |= health.item_fields(got)
            if page.institution_name and not update.item_fields.get("institution_name"):
                update.item_fields["institution_name"] = page.institution_name
            accounts = self.provider.get_accounts(exchange.access_token)
            update.calls.append(accounts)
            update.batches.append(self.accounts.normalize(self._ctx(iid), [accounts]))
        except ProviderError as err:
            # The connection is recorded; the first sync fills in what is missing here.
            update.calls.append(health.error_response(err))
            update.batches.clear()
            error = err
        if not self._commit(update):
            return LinkOutcome(mode, iid, error_code=LINK_RECORD_FAILED)
        return LinkOutcome(
            mode,
            iid,
            error_code=error.error_code if error else None,
            request_id=error.request_id if error else exchange.response.request_id,
        )

    def _after_update(self, mode: LinkMode, item_id: str, token: str) -> LinkOutcome:
        update = ItemUpdate(run_id=self.run_id, item_id=item_id, phase="link")
        deselected: list[str] = []
        try:
            got = self.provider.get_item(token)
            update.calls.append(got)
            update.item_fields |= health.item_fields(got)
            if mode is LinkMode.UPDATE_ACCOUNTS:
                accounts = self.provider.get_accounts(token)
                update.calls.append(accounts)
                update.batches.append(self.accounts.normalize(self._ctx(item_id), [accounts]))
                # No longer shared: excluded (history kept, purge offered), not closed.
                deselected = sorted(self.open_accounts(item_id) - account_ids(accounts))
        except ProviderError as err:
            update.calls.append(health.error_response(err))
            update.batches.clear()
            self._commit(update)
            return LinkOutcome(mode, item_id, error_code=err.error_code, request_id=err.request_id)
        if not self._commit(update):
            return LinkOutcome(mode, item_id, error_code=LINK_RECORD_FAILED)
        if deselected:
            try:
                self.on_deselected(item_id, deselected)
            except Exception as ex:
                # The Item and its accounts are recorded: never a reason to re-link
                # (rule 3). The accounts stay included; Connections can exclude them.
                log.error(
                    "could not exclude %d accounts no longer shared: %s",
                    len(deselected),
                    type(ex).__name__,
                )
        return LinkOutcome(mode, item_id, error_code=health.item_error(got))

    def _ctx(self, item_id: str) -> ItemContext:
        return ItemContext(
            item_id=item_id,
            access_token="",
            product_state=ProductState.ACTIVE,
            cursor=None,
            consented_products=frozenset(),
        )

    def _commit(self, update: ItemUpdate) -> bool:
        try:
            self.writer.commit_item(update)
        except Exception as ex:
            log.error("recording the link failed: %s", type(ex).__name__)
            return False
        return True


__all__ = [
    "BUDGET_EXHAUSTED",
    "LINK_MAY_EXIST",
    "LINK_NOT_SAVED",
    "LINK_RECORD_FAILED",
    "PUBLIC_TOKEN_LIFETIME",
    "LocalLinkSession",
    "stripped",
]
