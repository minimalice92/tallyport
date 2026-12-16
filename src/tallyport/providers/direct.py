# SPDX-License-Identifier: Apache-2.0
"""Direct connection provider: the user's own Plaid keys through plaid-python 48.

The only module that imports the Plaid SDK (rules 5, 12, 14, 25). It builds the
SDK client with an explicit environment and its own httpx.Client (timeouts and
pool limits from the contract), never relies on the SDK's environment-variable
fallback, and turns off the SDK's own retries: the sync engine owns retries.

Amounts are never read from the SDK's float models. A response hook on the
httpx.Client keeps the exact body text (thread-local, since banks sync in
parallel); every method returns that text plus the same body parsed with
`json.loads(parse_float=Decimal)` (plan: Implementation notes, Dependencies).

Errors become ProviderError with Plaid's error_code and request_id; the message
never carries the body, a key or a token.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import time
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any, Final, TypeVar

import httpx
from plaid import Plaid
from plaid.core.api_error import ApiError
from plaid.environment import PlaidEnvironment

from tallyport.contracts.provider import (
    PLAID_API_VERSION,
    POOL_MAX_CONNECTIONS,
    PROVIDER_CONTRACT_VERSION,
    READ_PRODUCTS,
    TIMEOUT_CONNECT,
    TIMEOUT_READ,
    TIMEOUT_REFRESH,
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

_ENVIRONMENTS: Final = {
    Environment.SANDBOX: PlaidEnvironment.SANDBOX,
    Environment.PRODUCTION: PlaidEnvironment.PRODUCTION,
}

# Plaid Trial: 10 Items for good; removing one never returns the slot (rule 3).
TRIAL_MAX_CONNECTIONS: Final = 10
RESERVE_WARNING: Final = 4

# Link tokens: 4 hours for a new Item, 30 minutes in update mode (plan: Link notes).
NEW_LINK_TOKEN_LIFETIME: Final = dt.timedelta(hours=4)
UPDATE_LINK_TOKEN_LIFETIME: Final = dt.timedelta(minutes=30)

T = TypeVar("T")


def build_http_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """The provider's own httpx.Client: explicit timeouts and pool limits (rule 12).

    `transport` exists for tests (httpx.MockTransport with recorded responses)."""
    return httpx.Client(
        timeout=httpx.Timeout(TIMEOUT_READ, connect=TIMEOUT_CONNECT),
        limits=httpx.Limits(
            max_connections=POOL_MAX_CONNECTIONS,
            max_keepalive_connections=POOL_MAX_CONNECTIONS,
        ),
        transport=transport,
        follow_redirects=False,
    )


class _Capture(threading.local):
    """The last response body seen on this thread."""

    text: str | None = None
    status: int | None = None


def _parse(text: str) -> dict[str, Any]:
    data = json.loads(text, parse_float=Decimal)
    if not isinstance(data, dict):
        raise ValueError("Plaid response is not a JSON object")
    return data


def _iso_utc(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


class DirectProvider:
    """ConnectionProvider for the user's own Plaid keys (Direct, 1.0)."""

    contract_version = PROVIDER_CONTRACT_VERSION
    name = "direct"

    def __init__(
        self,
        client_id: str,
        secret: str,
        environment: Environment,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], dt.datetime] | None = None,
    ) -> None:
        if not client_id or not secret:
            raise ValueError("Plaid client ID and secret are required")
        self.environment = Environment(environment)
        self._clock = clock or (lambda: dt.datetime.now(dt.UTC))
        self._capture = _Capture()
        self._http = build_http_client(transport)
        self._http.event_hooks["response"] = [self._on_response]
        self._client = Plaid(
            environment=_ENVIRONMENTS[self.environment],  # never the SDK's Production default
            client_id=client_id,  # explicit: never the PLAID_* environment fallback
            secret=secret,
            version=PLAID_API_VERSION,
            max_retries=0,  # the engine owns retries
            httpx_client=self._http,
        )

    # --- plumbing ------------------------------------------------------------------------
    def _on_response(self, response: httpx.Response) -> None:
        response.read()
        self._capture.text = response.text
        self._capture.status = response.status_code

    def _call(
        self, endpoint: str, fn: Callable[..., Any], timeout: float | None = None, **kwargs: Any
    ) -> RawResponse:
        self._capture.text = None
        self._capture.status = None
        options: dict[str, Any] = {"max_retries": 0}
        if timeout is not None:
            options["timeout"] = httpx.Timeout(timeout, connect=TIMEOUT_CONNECT)
        t0 = time.perf_counter()
        try:
            fn(request_options=options, **kwargs)
        except ApiError as ex:
            raise self._api_error(endpoint, ex, t0) from None
        except httpx.TimeoutException:
            raise ProviderError(endpoint, "TIMEOUT", duration_ms=self._ms(t0)) from None
        except httpx.HTTPError:
            raise ProviderError(endpoint, "TRANSPORT_ERROR", duration_ms=self._ms(t0)) from None
        except Exception:  # the SDK's own model parsing failed
            # Direct never reads the SDK's models; the hook already holds the body, which
            # is parsed (or refused) below exactly as for any other response.
            if self._capture.text is None:
                raise ProviderError(endpoint, "TRANSPORT_ERROR", duration_ms=self._ms(t0)) from None
        text, status = self._capture.text, self._capture.status
        if text is None:  # the hook always runs; this would be an SDK change
            raise ProviderError(endpoint, "NO_RESPONSE_BODY", duration_ms=self._ms(t0))
        try:
            data = _parse(text)
        except ValueError:
            raise ProviderError(
                endpoint, "INVALID_RESPONSE_BODY", http_status=status, duration_ms=self._ms(t0)
            ) from None
        if (status is not None and status >= 400) or data.get("error_code"):
            # An error the SDK didn't raise (its parsing failed first): same handling.
            raise self._error(endpoint, data, status or 0, t0) from None
        request_id = data.get("request_id")
        return RawResponse(
            endpoint=endpoint,
            text=text,
            data=data,
            request_id=str(request_id) if request_id else None,
            http_status=status or 200,
            duration_ms=self._ms(t0),
        )

    @staticmethod
    def _ms(t0: float) -> int:
        return int((time.perf_counter() - t0) * 1000)

    def _api_error(self, endpoint: str, ex: ApiError, t0: float) -> ProviderError:
        """Plaid's error body, by error_code (rule 18); never the raw body in the message."""
        body: Mapping[str, Any] = {}
        text = self._capture.text
        if text:
            try:
                body = _parse(text)
            except ValueError:
                body = {}
        if not body and isinstance(ex.body, Mapping):
            body = ex.body
        elif not body and ex.body is not None:
            body = {
                k: getattr(ex.body, k, None)
                for k in ("error_code", "error_type", "request_id", "display_message")
            }
        return self._error(endpoint, body, ex.status_code, t0)

    def _error(
        self, endpoint: str, body: Mapping[str, Any], status: int | None, t0: float
    ) -> ProviderError:
        code = body.get("error_code")
        request_id = body.get("request_id")
        display = body.get("display_message")
        error_type = body.get("error_type")
        return ProviderError(
            endpoint=endpoint,
            # A body with no error_code (a proxy page, an empty 502) is a transport failure.
            error_code=str(code) if code else "TRANSPORT_ERROR",
            error_type=str(error_type) if error_type else None,
            request_id=str(request_id) if request_id else None,
            http_status=status,
            display_message=str(display) if display else None,
            duration_ms=self._ms(t0),
        )

    def _sandbox_only(self, endpoint: str) -> None:
        if self.environment is not Environment.SANDBOX:
            raise ProviderError(endpoint, "SANDBOX_ONLY")

    def _exchange(self, public_token: str) -> Exchange:
        resp = self._call(
            "/item/public_token/exchange",
            self._client.item.exchange_public_token,
            public_token=public_token,
        )
        access_token = resp.data.get("access_token")
        item_id = resp.data.get("item_id")
        if not access_token or not item_id:
            raise ProviderError(resp.endpoint, "INVALID_RESPONSE_BODY", request_id=resp.request_id)
        return Exchange(str(access_token), str(item_id), resp)

    # --- ConnectionProvider: identity ------------------------------------------------------
    def capabilities(self) -> Capabilities:
        return Capabilities(hosted_link=True)

    def limits(self) -> Limits:
        return Limits(
            max_connections=TRIAL_MAX_CONNECTIONS,
            slots_returned_on_removal=False,
            warn_when_remaining=RESERVE_WARNING,
            production_request_is_one_way=True,
        )

    # --- Link and Items --------------------------------------------------------------------
    def create_link_token(self, request: LinkRequest) -> LinkToken:
        request.check()  # rule 7, or the update-mode shape
        products = tuple(request.products) + tuple(request.additional_consented_products)
        if not set(products) <= READ_PRODUCTS:
            raise ValueError("only read products may be requested (rule 6)")
        kwargs: dict[str, Any] = {
            "client_name": request.client_name,
            "language": request.language,
            "country_codes": list(request.country_codes),
            "user": {"client_user_id": request.client_user_id},
            # No redirect_uri, ever (rule 7): OAuth banks open in a pop-up.
        }
        if request.access_token is None:
            kwargs["products"] = list(request.products)
            kwargs["additional_consented_products"] = list(request.additional_consented_products)
            kwargs["transactions"] = {"days_requested": request.days_requested}
            lifetime = NEW_LINK_TOKEN_LIFETIME
        else:
            kwargs["access_token"] = request.access_token
            if request.account_selection:
                kwargs["update"] = {"account_selection_enabled": True}
            lifetime = UPDATE_LINK_TOKEN_LIFETIME
        resp = self._call("/link/token/create", self._client.link.create_token, **kwargs)
        token = resp.data.get("link_token")
        if not token:
            raise ProviderError(resp.endpoint, "INVALID_RESPONSE_BODY", request_id=resp.request_id)
        expires = _iso_utc(resp.data.get("expiration")) or (self._clock() + lifetime)
        hosted = resp.data.get("hosted_link_url")
        return LinkToken(str(token), expires, resp, str(hosted) if hosted else None)

    def exchange_public_token(self, public_token: str) -> Exchange:
        return self._exchange(public_token)

    def poll_link(self, token: LinkToken) -> Exchange | None:
        """/link/token/get: exchange the public token the moment it appears (rule 17)."""
        resp = self._call(
            "/link/token/get", self._client.link.get_token, link_token=token.link_token
        )
        sessions = resp.data.get("link_sessions") or []
        exited = False
        for session in sessions:
            results = session.get("results") or {}
            for added in results.get("item_add_results") or []:
                public_token = added.get("public_token")
                if public_token:
                    return self._exchange(str(public_token))
            if session.get("exit") or session.get("on_exit"):
                exited = True
        if exited:
            raise ProviderError(resp.endpoint, "LINK_ABANDONED", request_id=resp.request_id)
        if self._clock() >= token.expires_at:
            raise ProviderError(resp.endpoint, "LINK_EXPIRED", request_id=resp.request_id)
        return None

    def get_item(self, access_token: str) -> RawResponse:
        return self._call("/item/get", self._client.item.get, access_token=access_token)

    def remove_item(self, access_token: str) -> RawResponse:
        return self._call("/item/remove", self._client.item.remove, access_token=access_token)

    # --- Read products ---------------------------------------------------------------------
    def get_accounts(self, access_token: str) -> RawResponse:
        # /accounts/get (cached), never /accounts/balance/get (billed per call).
        return self._call("/accounts/get", self._client.accounts.get, access_token=access_token)

    def sync_transactions(self, access_token: str, page: SyncPageRequest) -> RawResponse:
        options: dict[str, Any] = {
            "include_original_description": page.include_original_description,
            "personal_finance_category_version": page.personal_finance_category_version,
        }
        options.update(page.extra)
        kwargs: dict[str, Any] = {
            "access_token": access_token,
            "count": page.count,
            "options": options,
        }
        if page.cursor:
            kwargs["cursor"] = page.cursor
        return self._call("/transactions/sync", self._client.transactions.sync, **kwargs)

    def refresh_transactions(self, access_token: str) -> RawResponse:
        return self._call(
            "/transactions/refresh",
            self._client.transactions.refresh,
            timeout=TIMEOUT_REFRESH,
            access_token=access_token,
        )

    def get_recurring(self, access_token: str) -> RawResponse:
        return self._call(
            "/transactions/recurring/get",
            self._client.transactions.get_recurring,
            access_token=access_token,
        )

    def get_liabilities(self, access_token: str) -> RawResponse:
        return self._call(
            "/liabilities/get", self._client.liabilities.get, access_token=access_token
        )

    def get_holdings(self, access_token: str) -> RawResponse:
        return self._call(
            "/investments/holdings/get",
            self._client.investments.get_holdings,
            access_token=access_token,
        )

    def get_investment_transactions(
        self, access_token: str, window: InvestmentWindow
    ) -> RawResponse:
        # Not cursor-based; the SDK's SyncPager is lazy, so this is exactly one call and
        # the response hook holds its body. Plaid may hold this call while it extracts
        # history, so it gets the long read timeout.
        return self._call(
            "/investments/transactions/get",
            self._client.investments.get_transactions,
            timeout=TIMEOUT_REFRESH,
            access_token=access_token,
            start_date=window.start_date,
            end_date=window.end_date,
            options={"count": window.count, "offset": window.offset},
        )

    # --- Sandbox helpers -------------------------------------------------------------------
    def sandbox_create_item(self, spec: SandboxItemSpec) -> Exchange:
        self._sandbox_only("/sandbox/public_token/create")
        if not set(spec.initial_products) <= READ_PRODUCTS:
            raise ValueError("only read products may be requested (rule 6)")
        created = self._call(
            "/sandbox/public_token/create",
            self._client.sandbox.create_public_token,
            institution_id=spec.institution_id,
            initial_products=list(spec.initial_products),
            options={
                "override_username": spec.username,
                "override_password": spec.password,
                "transactions": {"days_requested": spec.days_requested},
            },
        )
        public_token = created.data.get("public_token")
        if not public_token:
            raise ProviderError(
                created.endpoint, "INVALID_RESPONSE_BODY", request_id=created.request_id
            )
        return self._exchange(str(public_token))  # rule 17: exchange at once

    def sandbox_reset_login(self, access_token: str) -> RawResponse:
        self._sandbox_only("/sandbox/item/reset_login")
        return self._call(
            "/sandbox/item/reset_login",
            self._client.sandbox.reset_item_login,
            access_token=access_token,
        )

    def close(self) -> None:
        self._http.close()


def from_secret_store(
    get_secret: Callable[[str], str | None],
    client_id_target: str,
    secret_target: Callable[[str], str],
    environment: Environment,
) -> DirectProvider:
    """Build Direct from the secret store (targets from branding.Identity). Raises
    LookupError naming the missing target, never a value."""
    client_id = get_secret(client_id_target)
    if not client_id:
        raise LookupError(client_id_target)
    target = secret_target(environment.value)
    secret = get_secret(target)
    if not secret:
        raise LookupError(target)
    return DirectProvider(client_id, secret, environment)


__all__ = ["DirectProvider", "build_http_client", "from_secret_store"]
