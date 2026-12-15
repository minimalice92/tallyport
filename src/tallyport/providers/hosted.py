# SPDX-License-Identifier: Apache-2.0
"""Hosted provider: a documented stub (plan: Seams built into 1.0).

A future service would hold the Plaid keys and access tokens and expose the API
in docs/hosted-api.yaml; the app would keep only a per-install service token
(credential target from branding.Identity.cred_hosted_prefix). Nothing here
talks to a network: every call fails with HOSTED_NOT_AVAILABLE, and the open
build has no licence keys or activation (rule 25).
"""

from __future__ import annotations

from typing import NoReturn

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

HOSTED_API_VERSION = "0.1.0"  # docs/hosted-api.yaml info.version


class HostedProvider:
    contract_version = PROVIDER_CONTRACT_VERSION
    name = "hosted"

    def __init__(self, base_url: str, environment: Environment = Environment.PRODUCTION) -> None:
        self.base_url = base_url
        self.environment = environment

    def _unavailable(self, endpoint: str) -> NoReturn:
        raise ProviderError(endpoint, "HOSTED_NOT_AVAILABLE")

    def capabilities(self) -> Capabilities:
        return Capabilities(hosted_link=True)

    def limits(self) -> Limits:
        return Limits(
            max_connections=None,
            slots_returned_on_removal=True,
            warn_when_remaining=0,
            production_request_is_one_way=False,
        )

    def create_link_token(self, request: LinkRequest) -> LinkToken:
        self._unavailable("/link/token/create")

    def exchange_public_token(self, public_token: str) -> Exchange:
        self._unavailable("/item/public_token/exchange")

    def poll_link(self, token: LinkToken) -> Exchange | None:
        self._unavailable("/link/sessions")

    def get_item(self, access_token: str) -> RawResponse:
        self._unavailable("/item/get")

    def remove_item(self, access_token: str) -> RawResponse:
        self._unavailable("/item/remove")

    def get_accounts(self, access_token: str) -> RawResponse:
        self._unavailable("/accounts/get")

    def sync_transactions(self, access_token: str, page: SyncPageRequest) -> RawResponse:
        self._unavailable("/transactions/sync")

    def refresh_transactions(self, access_token: str) -> RawResponse:
        self._unavailable("/transactions/refresh")

    def get_recurring(self, access_token: str) -> RawResponse:
        self._unavailable("/transactions/recurring/get")

    def get_liabilities(self, access_token: str) -> RawResponse:
        self._unavailable("/liabilities/get")

    def get_holdings(self, access_token: str) -> RawResponse:
        self._unavailable("/investments/holdings/get")

    def get_investment_transactions(
        self, access_token: str, window: InvestmentWindow
    ) -> RawResponse:
        self._unavailable("/investments/transactions/get")

    def sandbox_create_item(self, spec: SandboxItemSpec) -> Exchange:
        raise ProviderError("/sandbox/public_token/create", "SANDBOX_ONLY")

    def sandbox_reset_login(self, access_token: str) -> RawResponse:
        raise ProviderError("/sandbox/item/reset_login", "SANDBOX_ONLY")

    def close(self) -> None:
        pass
