<!-- SPDX-License-Identifier: Apache-2.0 -->
<p align="center"><img src="../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Connection providers</h1>

All Plaid access goes through one interface, `ConnectionProvider` in
`src/tallyport/contracts/provider.py` (`PROVIDER_CONTRACT_VERSION` 1). The sync
engine, data model, progress, UI and MCP server never know which provider is in use.

| Provider | Status | Keys and tokens |
| --- | --- | --- |
| `direct` | 1.0 (lane C) | The user's own Plaid client ID and secret, plus one access token per bank connection, all in Windows Credential Manager |
| `fake` | tests (`tallyport.testing.fakes.FakeProvider`) | None; it replays scripted or recorded responses |
| `hosted` | documented stub (`tallyport.providers.hosted`) | A service would hold the Plaid keys and tokens; see [hosted-api.yaml](hosted-api.yaml) |

## The contract

- **Raw responses.** Every call returns a `RawResponse`: the exact body text (stored as `plaid_json`), the body parsed with `Decimal` for numbers (never float), the `request_id`, the HTTP status, the duration and the Plaid API version.
- **Errors.** A failed call raises `ProviderError` with Plaid's `error_code` and `request_id`. Transport failures use `TRANSPORT_ERROR` or `TIMEOUT`. `str()` of an error holds no body and no token.
- **Link.** `LinkRequest` is built only by the core. Its defaults are rule 7: `products ["transactions"]`, consent for `liabilities` and `investments`, 730 days. It has no `redirect_uri` field. Update mode is the same request with `access_token` set.
- **Capabilities and limits.** Features ask `capabilities()`, never a licence check. The UI's connection budget, reserve warning and "never request Production" warning come from `limits()`.
- **Sandbox helpers** raise `ProviderError("SANDBOX_ONLY")` outside Sandbox.
- **Direct** builds its Plaid client with an explicit environment and its own `httpx.Client` (timeouts `TIMEOUT_CONNECT`/`TIMEOUT_READ`/`TIMEOUT_REFRESH`, pool `POOL_MAX_CONNECTIONS`), and keeps the exact body text with a response hook (plan, Implementation notes).
- **No retries that create Items.** A provider never retries a link or creates an Item on its own (rule 3). The fake counts Items against a budget and fails the test if code creates too many.

## The Direct provider

`DirectProvider` in `src/tallyport/providers/direct.py` is the 1.0 provider: the user's own Plaid keys, calling Plaid straight from the worker. It is the only module that imports the Plaid SDK (`plaid-python` 48.x, the new SDK, pinned; never `plaid.legacy`).

**Building it.** The worker calls `from_secret_store(...)` with the Credential Manager targets from `branding.Identity`: `<app-id>/client-id` and `<app-id>/secret/<environment>`. A missing key raises `LookupError` naming the target, never a value. The environment is always explicit (`Environment.SANDBOX` or `Environment.PRODUCTION`): the SDK defaults to Production, and Direct never relies on that default or on the SDK's `PLAID_CLIENT_ID` / `PLAID_SECRET` environment-variable fallback. Which environment to use follows the rule in [architecture.md](architecture.md) (the stored secret, else the `plaid.environment` setting); no code switches to Production on its own.

**HTTP.** `build_http_client()` makes the provider's own `httpx.Client`: 10 s to connect, 30 s to read (60 s for `/transactions/refresh`), and a pool of at least 8 connections shared by the up-to-4 bank threads. The SDK's own retries are off (`max_retries=0`); the sync engine retries transient errors by `error_code`. A test fails if any Plaid client is created without an explicit environment and this client.

**Exact amounts.** The SDK's response models parse amounts as floats, so Direct never reads them. A response hook on the `httpx.Client` keeps each body's exact text (thread-local, because banks sync in parallel). Every method returns a `RawResponse` with that text (stored as `plaid_json`) and the same body parsed with `json.loads(parse_float=Decimal)`. This is the one path for every endpoint, including `/investments/transactions/get`, whose SDK pager hides the raw response.

**Errors.** SDK `ApiError`s become `ProviderError(endpoint, error_code, request_id)`. Timeouts and connection failures become `TIMEOUT` and `TRANSPORT_ERROR`. No error message carries a body, a key or a token.

**Link.** `create_link_token` checks the request against rule 7 (`products: ["transactions"]`, `additional_consented_products: ["liabilities", "investments"]`, `days_requested: 730`, no `redirect_uri`) or the update-mode shape, uses `client_name` from the branding module's display name and a random per-install `client_user_id`, and records the token's lifetime (4 hours for a new connection, 30 minutes in update mode). `exchange_public_token` is called the moment a public token arrives (rule 17). `poll_link` supports Plaid's Hosted Link fallback through `/link/token/get`; it exchanges the first public token it sees and reports `LINK_ABANDONED` or `LINK_EXPIRED` when the user closed Link or the token ran out.

**Limits and capabilities.** `limits()` reports the Trial's 10 connections, that removing one returns no slot, a reserve warning at 4 remaining, and that a Production request is one-way. The UI's budget counter and warnings come only from here. `capabilities()` says Hosted Link is available.

**Endpoints used:** `/link/token/create`, `/item/public_token/exchange`, `/link/token/get`, `/item/get`, `/item/remove`, `/accounts/get` (never `/accounts/balance/get`, which is billed per call on paid plans), `/transactions/sync`, `/transactions/refresh`, `/transactions/recurring/get`, `/liabilities/get`, `/investments/holdings/get`, `/investments/transactions/get`, and in Sandbox only `/sandbox/public_token/create` and `/sandbox/item/reset_login`.

## Writing another provider

A provider is a class with `name`, `contract_version` and the methods of `ConnectionProvider`. It returns raw responses with exact text, raises `ProviderError` keyed by `error_code`, reports its own limits and capabilities, never retries a link or creates a connection by itself, and passes the contract tests below. A Hosted provider keeps its credentials under the reserved `<app-id>/hosted/` namespace. Nothing outside the provider (the sync engine, product modules, UI, MCP server) may change to accommodate it; if it must, that is a contract change for the coordinator.

## Contract tests

`tests/contracts/test_provider_contract.py` runs against every provider: the fake and the hosted stub now, and Direct once lane C adds it (on recorded responses, and live in the weekly Sandbox job).

## Moving between providers

Plaid access tokens can't be used with another Plaid team's keys, so moving from Direct to Hosted means linking each bank again. Replace a connection (F38) keeps each account's `account_key`, so history, nicknames, groups and overrides carry across.
