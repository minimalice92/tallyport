<!-- SPDX-License-Identifier: Apache-2.0 -->
# Connection providers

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

## Contract tests

`tests/contracts/test_provider_contract.py` runs against every provider: the fake and the hosted stub now, and Direct once lane C adds it (on recorded responses, and live in the weekly Sandbox job).

## Moving between providers

Plaid access tokens can't be used with another Plaid team's keys, so moving from Direct to Hosted means linking each bank again. Replace a connection (F38) keeps each account's `account_key`, so history, nicknames, groups and overrides carry across.
