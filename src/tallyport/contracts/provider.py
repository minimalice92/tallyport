# SPDX-License-Identifier: Apache-2.0
"""Connection provider: the only door to Plaid (rules 5, 7, 12, 25; F37).

1.0 ships one implementation, Direct (lane C, `tallyport.providers.direct`),
which calls Plaid with the user's own keys through plaid-python 48 on the
provider's own httpx.Client. A Hosted provider later implements the same
Protocol against the service described in docs/hosted-api.yaml. One contract
test suite (tests/contracts/test_provider_contract.py) runs against every
provider, including the fake in `tallyport.testing.fake_provider`.

Every method returns RawResponse: the exact JSON text Plaid sent (amounts are
never read from float models, plan Implementation notes) plus the same body
parsed with Decimal, and the request_id for `plaid_calls` (rule 13). Failures
raise ProviderError carrying Plaid's error_code; callers act on error_code only
(rule 18). Providers never retry on their own and never create an Item except in
`exchange_public_token` (rule 3).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final, Protocol, runtime_checkable

PROVIDER_CONTRACT_VERSION: Final = 1

# Rule 7, exact. The core builds every LinkRequest from these; providers must not alter them.
LINK_PRODUCTS: Final = ("transactions",)
LINK_ADDITIONAL_CONSENTED_PRODUCTS: Final = ("liabilities", "investments")
LINK_DAYS_REQUESTED: Final = 730
LINK_COUNTRY_CODES: Final = ("US", "CA")
LINK_LANGUAGE: Final = "en"

# Read products only (rule 6). A provider refuses anything else.
READ_PRODUCTS: Final = frozenset({"transactions", "liabilities", "investments", "balance"})

# Pinned Plaid API version, stamped on every stored row (rule 12).
PLAID_API_VERSION: Final = "2020-09-14"

# Timeouts in seconds (plan: Sync performance, item 6).
TIMEOUT_CONNECT: Final = 10.0
TIMEOUT_READ: Final = 30.0
TIMEOUT_REFRESH: Final = 60.0
POOL_MAX_CONNECTIONS: Final = 8


class Environment(StrEnum):
    SANDBOX = "sandbox"
    PRODUCTION = "production"


@dataclass(frozen=True)
class RawResponse:
    """One Plaid response, kept whole."""

    endpoint: str  # e.g. "/transactions/sync"
    text: str  # exact body as received; stored as plaid_json
    data: Mapping[str, Any]  # `text` parsed with json.loads(parse_float=Decimal)
    request_id: str | None
    http_status: int
    duration_ms: int
    plaid_api_version: str = PLAID_API_VERSION


# Not frozen: contextlib and the traceback machinery set attributes such as
# __traceback__ on exceptions, and a frozen dataclass turns that into FrozenInstanceError
# (losing error_code). eq=False keeps identity equality and hashing, like any exception.
@dataclass(eq=False)
class ProviderError(Exception):
    """A Plaid error (or a transport failure, error_code TRANSPORT_ERROR/TIMEOUT)."""

    endpoint: str
    error_code: str
    error_type: str | None = None
    request_id: str | None = None
    http_status: int | None = None
    display_message: str | None = None  # Plaid's user-safe text, never secrets
    duration_ms: int = 0

    def __str__(self) -> str:  # safe for logs: no body, no tokens
        return f"{self.endpoint}: {self.error_code} (request_id={self.request_id})"


@dataclass(frozen=True)
class Capabilities:
    """What a provider offers; features ask this, never a licence check (plan: Seams)."""

    manual_refresh: bool = True
    recurring: bool = True
    liabilities: bool = True
    investments: bool = True
    update_mode_account_selection: bool = True
    hosted_link: bool = False


@dataclass(frozen=True)
class Limits:
    """Connection budget the UI shows; from the provider, so Hosted can differ."""

    max_connections: int | None  # 10 for the Plaid Trial; None = no fixed limit
    slots_returned_on_removal: bool  # False on the Trial
    warn_when_remaining: int  # reserve warning threshold
    production_request_is_one_way: bool  # show the "never request Production" warning


@dataclass(frozen=True)
class LinkRequest:
    """Built only by the core (rule 7). access_token set means update mode."""

    client_name: str
    client_user_id: str  # random per-install UUID, never personal data
    access_token: str | None = None
    account_selection: bool = False  # update mode: add or remove accounts (F25)
    products: tuple[str, ...] = LINK_PRODUCTS
    additional_consented_products: tuple[str, ...] = LINK_ADDITIONAL_CONSENTED_PRODUCTS
    days_requested: int = LINK_DAYS_REQUESTED
    country_codes: tuple[str, ...] = LINK_COUNTRY_CODES
    language: str = LINK_LANGUAGE
    # There is deliberately no redirect_uri field (rule 7).

    @classmethod
    def new(cls, client_name: str, client_user_id: str) -> LinkRequest:
        """A new bank connection: rule 7 products, consent and 730 days."""
        return cls(client_name, client_user_id)

    @classmethod
    def update(
        cls, client_name: str, client_user_id: str, access_token: str, *, account_selection: bool
    ) -> LinkRequest:
        """Update mode (re-login, or add/remove accounts): products stay empty
        (plan: Implementation notes); consent and history were fixed at link time."""
        return cls(
            client_name,
            client_user_id,
            access_token=access_token,
            account_selection=account_selection,
            products=(),
            additional_consented_products=(),
        )

    def check(self) -> None:
        """Raise ValueError unless this request is exactly one of the two shapes."""
        if self.access_token is None:
            ok = (
                self.products == LINK_PRODUCTS
                and self.additional_consented_products == LINK_ADDITIONAL_CONSENTED_PRODUCTS
                and self.days_requested == LINK_DAYS_REQUESTED
                and not self.account_selection
            )
        else:
            ok = self.products == () and self.additional_consented_products == ()
        if not ok:
            raise ValueError("Link request breaks rule 7 or the update-mode shape")


@dataclass(frozen=True)
class LinkToken:
    link_token: str
    expires_at: dt.datetime
    response: RawResponse
    hosted_link_url: str | None = None


@dataclass(frozen=True)
class Exchange:
    access_token: str  # goes straight to the secret store; never logged
    item_id: str
    response: RawResponse


@dataclass(frozen=True)
class SandboxItemSpec:
    """Sandbox-only test Items (/sandbox/public_token/create); refused in Production."""

    institution_id: str
    initial_products: tuple[str, ...] = ("transactions",)
    username: str = "user_good"
    password: str = "pass_good"  # noqa: S105  # Plaid's published Sandbox test credential
    days_requested: int = LINK_DAYS_REQUESTED


@dataclass(frozen=True)
class InvestmentWindow:
    start_date: dt.date
    end_date: dt.date
    count: int = 500
    offset: int = 0


@dataclass
class SyncPageRequest:
    """One /transactions/sync call: count 500, original description, PFC v2."""

    cursor: str | None
    count: int = 500
    include_original_description: bool = True
    personal_finance_category_version: str = "v2"
    extra: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class ConnectionProvider(Protocol):
    """All Plaid access. Implementations: Direct (lane C), FakeProvider (tests), Hosted (later).

    `access_token` is an opaque per-connection credential the provider issued at
    exchange time: a Plaid access token for Direct, a service handle for Hosted. The
    core stores it in the secret store under Identity.cred_item(item_id) and never
    looks inside it.
    """

    contract_version: int
    name: str  # "direct", "fake", "hosted"
    environment: Environment

    def capabilities(self) -> Capabilities: ...
    def limits(self) -> Limits: ...

    # Link and Items
    def create_link_token(self, request: LinkRequest) -> LinkToken: ...
    def exchange_public_token(self, public_token: str) -> Exchange: ...
    def poll_link(self, token: LinkToken) -> Exchange | None:
        """Hosted Link (and the Hosted provider): None until the user finishes; then
        the exchanged connection. Direct polls /link/token/get and exchanges at once
        (rule 17). Raises ProviderError LINK_ABANDONED or LINK_EXPIRED when it ends
        without one."""
        ...

    def get_item(self, access_token: str) -> RawResponse: ...
    def remove_item(self, access_token: str) -> RawResponse: ...

    # Read products
    def get_accounts(self, access_token: str) -> RawResponse: ...
    def sync_transactions(self, access_token: str, page: SyncPageRequest) -> RawResponse: ...
    def refresh_transactions(self, access_token: str) -> RawResponse: ...
    def get_recurring(self, access_token: str) -> RawResponse: ...
    def get_liabilities(self, access_token: str) -> RawResponse: ...
    def get_holdings(self, access_token: str) -> RawResponse: ...
    def get_investment_transactions(
        self, access_token: str, window: InvestmentWindow
    ) -> RawResponse: ...

    # Sandbox helpers (raise ProviderError("SANDBOX_ONLY") outside Sandbox)
    def sandbox_create_item(self, spec: SandboxItemSpec) -> Exchange: ...
    def sandbox_reset_login(self, access_token: str) -> RawResponse: ...

    def close(self) -> None: ...


def decimal_fields_ok(data: Mapping[str, Any]) -> bool:
    """True if no float slipped into a parsed body (contract tests use this)."""

    def walk(v: Any) -> bool:
        if isinstance(v, float):
            return False
        if isinstance(v, Mapping):
            return all(walk(x) for x in v.values())
        if isinstance(v, Sequence) and not isinstance(v, str | bytes):
            return all(walk(x) for x in v)
        return True

    return walk(data)


__all__ = [
    "LINK_ADDITIONAL_CONSENTED_PRODUCTS",
    "LINK_COUNTRY_CODES",
    "LINK_DAYS_REQUESTED",
    "LINK_LANGUAGE",
    "LINK_PRODUCTS",
    "PLAID_API_VERSION",
    "POOL_MAX_CONNECTIONS",
    "PROVIDER_CONTRACT_VERSION",
    "READ_PRODUCTS",
    "TIMEOUT_CONNECT",
    "TIMEOUT_READ",
    "TIMEOUT_REFRESH",
    "Capabilities",
    "ConnectionProvider",
    "Environment",
    "Exchange",
    "InvestmentWindow",
    "Limits",
    "LinkRequest",
    "LinkToken",
    "ProviderError",
    "RawResponse",
    "SandboxItemSpec",
    "SyncPageRequest",
    "decimal_fields_ok",
]
