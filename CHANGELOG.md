<p align="center"><img src="assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Changelog</h1>

All notable changes to Tallyport are recorded here, in [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format.

## [Unreleased]

- **Release workflow:** the release job reads the title and notes of the annotated tag through the API. `gh release create --notes-from-tag` refuses `--repo`, and the job has no checkout, so 0.9.1's publish step failed and the release was published by hand from that run's verified artifacts and attestations.
- **README:** the status note links to the 0.9 beta.

## [0.9.1] - 2026-12-17

The first public beta (0.9.0 was tagged but never published).

- **Release workflow:** the release job and the live Sandbox job checked `repository.fork == false`, but GitHub marks this repository as a fork of mbafford/plaid-sync, so neither ever ran. Both now check the repository name.

## [0.9.0] - 2026-12-17

Tagged but never published (the release job did not run; see 0.9.1). Everything in M1–M8 and M11, after the integration gate and reviews R1–R6. Unsigned (Windows SmartScreen warns). Real-bank use (M9) starts with this build; 1.0 follows after 30 days and review R7.

### Review R6 (security, before M9)

No critical findings. Fixed:

- **I1 Verified update download:** Download now fetches the installer, checks its SHA-256 against the digest GitHub recorded for the release asset, and runs it only if they match (redirects only to GitHub's download hosts; size capped). Before, it only opened the link in the browser, while the plan and docs promised the check.
- **I2 Dependency audit:** `tools/audit_deps.py` checks every pinned package against OSV.dev in CI and in a monthly workflow, which also flags a new sqlcipher3-wheels release (its SQLCipher and OpenSSL are invisible to advisory feeds). Standard library only.
- **M1 Link page port:** the Link page's server binds its port exclusively, like the MCP server, so no other process can share it and race for the public token.

Minor findings M2–M8 are in docs/BACKLOG.md.

### Integration gate: fixes from the owner's checklist

- **"Busy with a sync" for no reason:** the background update check asked the controller whether it was busy in a way that also showed that message, so it appeared every few minutes during a sync. Background checks now ask quietly.
- **"Last sync: running since" for good:** a worker that was killed mid-run left its run marked running. The next worker that holds the sync locks records such runs as failed ("interrupted").
- **Connections:** right-click a bank or an account for its actions as a menu.
- **Window:** a Help button (and F1) opens Help and About without the tray menu.
- **Credential Manager write:** the first launch after install crashed with "Objects of type 'bytes' can not be converted to Unicode" while storing the new database key. pywin32's `CredWrite` takes the credential blob as text and stores it as UTF-16-LE, so the store now passes the text form; the stored bytes are unchanged and still match `credhelper.dll`. The test fake now rejects bytes as pywin32 does, and CI runs the live Credential Manager and Windows tests (throwaway `<app-id>-test-*` entries only).
- **Built executables:** every Credential Manager read failed with `No module named 'win32timezone'`, which pywin32 imports from C, so PyInstaller never saw it. It is now a hidden import, and the packaging workflow checks that every hidden import is inside each built executable.
- **Upgrade over a running tray:** the installer's `--quit` left the tray running when a modal dialog (such as the first-run wizard) was open, so a silent upgrade stopped at "Tallyport is currently running". Quit now ends open modal dialogs and keeps asking the main loop to end; if the process is still alive 2 s after the database is closed, it ends itself.

### Integration gate: wiring

- **Worker, tray and CLI** now run on the real pieces through direct imports: `worker/wiring.py` and `ui/wiring.py`. The `ServicesNotWired` stubs are gone.
- **Database:** the worker and the tray migrate the database on open, after an encrypted pre-migration snapshot.
- **Link:** the per-install Link `client_user_id` is created on first open.
- **Backups:** the scheduled backup runs after a sync when it is due.
- **Remove:** removing a connection records the `/item/remove` request ID and archives the connection. Without "keep data" it purges the connection's accounts, and it deletes the connection's token.
- **Tests:** an in-process end-to-end test of the real worker wiring (link, sync, remove, Replace, maintenance, uninstall). A live Sandbox test of the same wiring (`-m sandbox`).
- **Review R5:** the tray and a worker opening an old database together no longer both migrate (migration lock plus a re-check under the write lock; the tray retries instead of crashing); Change database key works while the tray runs (it closes its connection and AI access for the job); a skipped sync never fails on a locked database; a failed Plaid call is recorded once, with its error code; a failure to exclude deselected accounts no longer fails an update-mode link; a line of credit is stored as loan type `other`, not `home_equity`.

### M11 AI access (merged; owner acceptance at the integration gate)

- **MCP server** on the standard library only: version negotiation, ten read-only tools, resources, ping and JSON-RPC errors. Results are compact text capped at 8,000 characters, with paging and a 2 s query limit. Hidden groups are filtered inside the server.
- **Transports:** stdio in `tallyport-cli mcp`, and Streamable HTTP in `tallyport-cli mcp-http`, a child process the tray starts and supervises (loopback by default, bearer token).
- **Options → AI access:** turn it on, hide groups, show or rotate the token, and copy the set-up text for Claude Desktop, Claude Code, LM Studio and Open WebUI.
- **Tests:** conformance with the official MCP SDK (test-only, owner-approved), a token budget, and the 50,000-transaction speed and size test.
- **Review R8:** one critical finding (hidden-group rows could be inferred through SQL error messages) and three important ones (malformed input ending the session, oversized results, unlimited connections and memory), all fixed. Its re-check moved HTTP out of the tray, because the SQLite memory cap applies to the whole process.

### M8 Documentation (merged; owner acceptance at the integration gate)

- README, Plaid setup, user guide, integration guide, schema reference, security notes, troubleshooting, "Adding a product", development, releasing and the decision records.
- Every document opens with the centred Tallyport logo.

### M7 Packaging (builds and installer merged; release workflow pending)

- PyInstaller one-file builds for the tray, worker and CLI, with the icon and version info embedded.
- Per-user Inno Setup installer, with the Plaid API keys page writing straight to Credential Manager through `credhelper.dll`, and an uninstaller with keep-or-delete choices.
- Still to do: the release workflow (pinned actions, pinned Inno Setup, checksums, SBOM, provenance).

### M5 Tray app (merged; owner acceptance at the integration gate)

- Tray icon states with sync percent and Cancel; General, Connections, Activity, Options and Help tabs.
- Link, re-login, assign accounts before the first sync, Replace, and add or remove accounts.
- First-run wizard, recovery screen, notifications, diagnostics export, update notice, CSV export, and deleting an excluded account's history.
- Every user-visible string lives in the glossary.

### M3 Sync (merged; owner acceptance at the integration gate)

- Parallel two-phase sync with a single writer thread, per-bank isolation, retries with backoff, and the error table handled by error code.
- Transactions, balances, liabilities, investments (with a rolling 30-day re-fetch) and recurring streams with history.
- Direct provider on plaid-python 48 with an explicit environment and its own HTTP client; Replace keeps account history continuous.
- **Review R3:** five important findings, all fixed.

### M6 Backup and export (merged; owner acceptance at the integration gate)

- **Backup:**
  - Scheduled encrypted backups with folder and retention options.
  - Each backup holds the database and every bank connection's access token, under keys derived from the backup passphrase (scrypt, SQLCipher).
  - It is fully verified before it gets its final name.
  - It refuses to run if any active connection's token is missing.
- **Restore:**
  - Checks everything before changing anything.
  - Works on another PC, including the recovery case.
  - Refuses newer formats and warns before it drops connections linked after the backup.
  - Warns when the Plaid keys differ from the ones the backup was made with.
  - A checked-in format-1 backup proves old backups still restore.
- **Export:** CSV export of any view with a date range, with exact amounts and spreadsheet formula guarding.
- **Review R4:** no critical findings. Four important ones were fixed: scrypt parameter bounds, crafted or damaged backup files, backups missing a token, and restore dropping newer connections. The minor findings are fixed too.
- **Contracts v4:** the installer's worker commands.
- **Contracts v5:** a `purge-account` worker command for excluded accounts, and restore's `drop_newer_connections` option.
- **Contracts v6:** `ProviderError` is no longer frozen, so it keeps its error code when it passes through a context manager.
- **Migration 2:** catalog examples now agree with each money column's sign convention (`v_spending`, `v_monthly_by_category`, `v_balances_latest`). Catalog text only; no view columns change.
- **Migration 3:** a partial index on live transactions by account and date, so reading `v_transactions` no longer scans every transaction (about 0.4 s to 0.02 s at 50,000 rows). Index only; no view columns change.
- **Build tools:** cyclonedx-bom added, build-only and owner-approved, for the release SBOM.

### M4 Worker (merged; owner acceptance at the integration gate)

- **Worker:** headless worker with every command (sync, link, relogin, update-accounts, replace, replace-apply, remove, status, check-update, rotate-key, rebuild, import-upstream), exit codes and `--status-file`.
- **Scheduling:** Task Scheduler registration (00:00, 06:00, 12:00 and 18:00, logon, wake, missed-start catch-up), Pause, a 0 to 5 minute random delay for automatic runs.
- **One sync at a time:** a named mutex plus a database lock.
- **Progress:** `progress.json` with per-bank lines and a retry countdown, learned step timings, and Cancel.
- **Updates:** a daily release check against GitHub (ETag, HTTPS to GitHub only, nothing downloaded).

### M2 Secrets (merged; owner acceptance at the integration gate)

- **Credential Manager:** stores the Plaid keys, access tokens, the database key and the backup passphrase, under `<app-id>/` targets only.
- **Settings:** a settings store backed by the settings registry.
- **Log scrubber:** covers every process (record-level scrubbing, crash and unraisable hooks, no stderr output on logging errors).
- **Database key rotation:** survives a crash at any point.
- **Review R2:** no critical findings. Three important ones were fixed: unscrubbed logging-error output in console builds, prefixed string values, and the rekey-failure path. The minor findings are fixed too.

### M1 Data layer (merged; owner acceptance at the integration gate)

- **Database:** SQLCipher connection layer with key loading, a migration runner that backs up first, and declarative field maps with drift detection.
- **Sync writer:** a single writer thread, with each bank's update atomic and the cursor saved in the same transaction.
- **Replace a connection:** cutover and override carry-over.
- **Tray-side writes:** a user-data store with resync markers.
- **Read access:** a read-only reader limited to the views, with the `query`, `describe` and `views` commands.
- **Rebuild:** `rebuild` re-derives tables from stored Plaid JSON.
- **Import:** an upstream plaid-sync importer.
- **Contracts v4:** the installer's worker commands `register-task`, `unregister-task` and `uninstall-cleanup`.
- **Contracts v2 and v3:** new worker commands, a retry countdown in progress, and a lock now reported as busy rather than as a wrong key.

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
