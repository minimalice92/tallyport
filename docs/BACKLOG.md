<!-- SPDX-License-Identifier: Apache-2.0 -->
<p align="center"><img src="../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Backlog</h1>

Minor findings from scheduled reviews and other deferred items. Each names its source.

## From R1 (contracts)

Fixed in the contracts change: `v_status` health for an active connection with an error code; per-transaction and merchant overrides mixing codes; the stale `currencies` table reference in `money.py`; the fake provider rewriting response text; nickname and group missing from `v_spending` and `v_balances_history`; a fixture with no re-link overlap; architecture doc mismatches (status file, power events, lane B and D folders); no setting for the Plaid environment; "keys never entered" treated as "unreadable".

Open:

- `v_status.connections_used` counts connections with `plaid_env = 'production'`. The limit shown next to it comes from the provider (`Limits`); if a Hosted provider ever counts connections differently, add a provider-reported count beside this column (additive).

R1 re-check (N1 to N4): all fixed in the contracts change (tray write path for `connection_settings` and `resync_markers`, cutover markers, Link poll error codes, `shared` owner value, out-of-range amounts).

- **Re-adopt a connection after restore (from R4).** Restoring an older backup can drop connections linked after it; their tokens stay in Credential Manager, but nothing can add them back without linking again (one more Item). A worker command could re-create the items row from a kept token through /item/get. Needs a contract change and a UI entry.
- **Faster `v_spending` (from lane I).** The `spending` tool and `sql` over `v_spending` take about 0.65 s at 50,000 transactions whatever the date range (about 7 full table scans), within the 2 s tool limit but the slowest AI call. Look at the view's plan with migration 3's index in place; an index or a narrower date filter pushed into the view may help. `tests/mcp/test_budget.py` allows 10 scans.
- **Link → first-sync hand-over (R5 M2).** A scheduled run can take the sync mutex in the second between the worker's `link` ending and the tray's hold; the assign-accounts dialog still opens, and accounts the user then excludes were already written (the purge offer covers it). Fix: let `link` hand the mutex to the tray, or add a hold flag.
- **Excluded accounts never get `closed_at` (R3, R5).** An excluded account that closes at the bank stays open in the views. Set `closed_at` from `/accounts/get` even for excluded accounts.
- **Options tab feels like everything at once (owner, checklist).** Consider splitting Options into sub-pages (Sync, Notifications, Backups, AI access, Advanced) or collapsing rarely used groups. A UX change: agree the layout with the owner first.
- **Errors logged after the tray closes its database (checklist runs).** On Quit, timers and listeners (notifications, AI access, update check) still read settings once after `services.close()` and log `DatabaseBusy: tray connection closed`. Harmless; stop them before closing, or skip when `data_closed`.
- **R6 M2 MCP HTTP default port can be squatted.** Port 47815 is fixed and the server silently moves to the next free port; another Windows account on a shared PC could bind 47815 first and receive the bearer token from a client set up earlier. Warn in the UI when the port changes.
- **R6 M3 "Allow other devices" warning.** Say that the token and all results cross the network unencrypted (plain HTTP); recommend a trusted network or Tailscale.
- **R6 M4 Copied MCP token stays in clipboard history.** Mark the copy as excluded from clipboard history and cloud clipboard (`ExcludeClipboardContentFromMonitorProcessing`), or say so in the dialog.
- **R6 M5 Branch protection vs the plan.** Settings require 0 approvals and no code-owner review, so CODEOWNERS enforces nothing. Align the plan text or the settings (owner's call; the owner is the only writer today).
- **R6 M6 Enforce SHA pinning of actions in the repository settings.** Every workflow pins by SHA today; the setting would enforce it for future edits (owner's call: a repository setting).
- **R6 M7 Signing secrets on a command line.** Before any signing secret is added, pass the certificate password to signtool without putting it on the command line or in `SIGNTOOL_COMMAND`.
- **R6 M8 Upstream's unpinned root `requirements.txt`.** Not used by the build; delete it or point it at `requirements/runtime.txt`.
- **Investments history rule compares UTC dates (R3, R5).** `products/investments.py` takes the time zone from `last_success` (UTC), while its docstring says local day. Use the local date.
