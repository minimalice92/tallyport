# Changelog

All notable changes to Tallyport are recorded here, in [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format.

## [Unreleased]

### Contracts (frozen, contract version 1)

- **Migration 1:** 28 STRICT tables and 15 views (`v_accounts`, `v_transactions`, `v_pending`, `v_transaction_changes`, `v_resync_markers`, `v_spending`, `v_monthly_by_category`, `v_balances_latest`, `v_balances_history`, `v_card_due`, `v_loans`, `v_recurring`, `v_recurring_history`, `v_holdings_latest`, `v_status`). Every table, view and column has a catalog entry; `docs/schema.md` is generated from it. Money is integer minor units with currency and exponent, views give exact decimal text, accounts are identified by `account_key`, and Replace a connection gives one continuous history.
- **Interfaces:** connection provider (with a Hosted stub and its OpenAPI description), product modules and the error table, storage, secrets, scheduler, mutex, notifications, power events, sync engine, progress, link sessions, reader, backup, export, update check and the settings registry; the branding module and exact-money helpers.
- **Worker:** commands, exit codes, `status --json`, the `progress.json` schema and the cancel request, each with a format version.
- **Fixture database:** a deterministic encrypted database with Sandbox-style data (three banks, USD and CAD, two groups, a replaced connection, pending and removed transactions, transfers, recurring streams with history, liabilities and holdings), plus fakes for every interface.
- **Review R1:** a fresh reviewer found 2 critical and 10 important issues; all are fixed in this change (sub-cent Plaid amounts round half-to-even, rates as exact text, a fast transfer pairing in `v_spending`, resync markers for the change feed, Replace in two worker phases, per-bank progress keyed by connection, update-mode Link with empty products, a Link poll for Hosted, richer product-module context, token backup by item ID). Minor findings: fixed, or listed in `docs/BACKLOG.md`.
- **CI checks now active:** no schema statement outside migrations, catalog coverage, settings registry consistency, generated docs up to date.

### M0 Foundation

- **License:** Apache-2.0 for new code, with plaid-sync's MIT notice kept in NOTICE and on the files that came from it.
- **Repository files:** TRADEMARKS, CONTRIBUTING (DCO sign-off), CODE_OF_CONDUCT, SECURITY, PRIVACY, issue and pull request templates, CODEOWNERS and Dependabot.
- **Dependencies:** a Python 3.14 project layout, with dependencies locked with hashes, a license allowlist check and a generated THIRD-PARTY-NOTICES.txt.
- **CI:** runs on a Windows runner (lint, strict types, tests with an 85% coverage floor, license and notices checks, repository checks, DCO). A weekly live Sandbox job checks for response drift.
- **Baseline tests:** they capture upstream plaid-sync's sync behaviour on recorded Sandbox responses.
- **Spikes:** the plaid-python 48 SDK on Sandbox, SQLCipher on Windows (packed one-file), wxPython packed without numpy, and a hardened local Link page: an OAuth bank linked in Sandbox through a pop-up with no `redirect_uri`, and a Trial session reached a real bank's login screen and was cancelled, with no Item created. Results are recorded in docs/PLAN.md, Implementation notes.
