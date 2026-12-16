<!-- SPDX-License-Identifier: Apache-2.0 -->
<p align="center"><img src="../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Architecture</h1>

For contributors. The full specification is `docs/PLAN.md`. This page shows how the
pieces fit and where each one lives.

## Processes

| Process | Build | Does |
| --- | --- | --- |
| Tray app | windowed | Shows status, the Properties-style window and the progress bar. Writes only user data (nicknames, groups, inclusion, category overrides) and settings. Asks the worker for everything else. |
| Worker | windowed; Task Scheduler runs it | **The only door to Plaid** (rule 5). Commands `sync`, `link`, `relogin`, `update-accounts`, `replace`, `replace-apply`, `remove`, `status`, `check-update`, `rotate-key`, `rebuild`, `import-upstream`, and for the installer `register-task`, `unregister-task`, `uninstall-cleanup`, and `purge-account` for excluded accounts (`contracts/worker.py`). Writes Plaid data, `progress.json` and the sync log. |
| `tallyport-cli` | console | `query`, `describe` and the MCP server over stdio. Reads views only, through the reader. |

The tray and the worker talk through files and exit codes, not sockets:

- The tray starts `worker.exe <command>` with `DEVNULL` pipes and `CREATE_NO_WINDOW` (rule 19), then reads the exit code (`ExitCode`) and the JSON the worker wrote to `--status-file` (`WorkerStatus`).
- The worker writes `progress.json` (`Progress`; only the keys in `PROGRESS_KEYS`, rule 20) by writing a temp file and renaming it over the old one. Its `banks` list gives each bank's step and percent, keyed by connection (item_id).
- Replace a connection (F38) has two phases: `replace` links again and returns suggested `account_matches`; the tray's assign-accounts dialog writes the confirmed matches to a file; `replace-apply` re-points the account keys and archives the old connection.
- Cancel: the tray writes `cancel.request` (`CancelRequest`). The worker checks for it between pages and steps, then rolls back only the bank in flight.
- One sync at a time: the named mutex `Identity.mutex_sync` plus the database lock.

## Data layers

One SQLCipher database (`storage/cipher.py` is the only module that imports SQLCipher):

1. **Raw:** every Plaid row keeps `plaid_json` and `plaid_api_version`, so `rebuild` can re-derive tables without calling Plaid.
2. **Normalized:** STRICT tables. Money is integer minor units plus `currency` and `currency_exponent` (rule 11). Plaid's sign convention is kept as received.
3. **Views (`v_*`):** the public interface. Consumers mirroring data read `v_transaction_changes` plus `v_resync_markers`, which says when an account must be re-read in full. They identify accounts by `account_key`, use the human sign for transactions, give exact decimal text next to every `*_minor` column, and carry a `source` column. Columns change only with a major version (rule 8).

The schema is declared once in `storage/migrations/m0001_initial.py`; the DDL and the catalog both come from that declaration. `docs/schema.md` is generated from the catalog (`python tools/schema_doc.py`), and CI fails if it is out of date.

## Sync, threads and transactions

- The worker begins and finishes each run and builds the engine with its run ID.
- The tray reads the sync log, notices, schema drift and account groups from their tables, read-only, for its own windows; external consumers use views only.
- After `link` returns, the tray opens the assign-accounts dialog from `v_accounts` (link records the accounts but syncs no transactions), and starts the first `sync` only after the user confirms, so excluded accounts are never written (F12).
- Plaid environment: the installer's keys page stores a Sandbox or a Production secret. While `plaid.environment` is at its default, the worker uses the environment whose secret exists when exactly one does; with both stored it uses the setting (default Sandbox) until the user changes it in Options. No code ever switches to Production on its own otherwise.
- Database key: `tallyport.secrets.dbkey` (lane B, rotation-aware) is the one loader; `storage.db.open_database` delegates to it.
- Banks sync in parallel (up to 4 reader threads). Each one calls the provider and builds an `ItemUpdate`.
- All writes go through the single writer thread (`SyncWriter`). One bank's update (data plus cursor) commits in one transaction or not at all (rule 21, N5).
- Product modules (`contracts/products.py`) own fetch, normalize, field maps, error entries and progress weights. The core loop never special-cases a product (rule 23).
- Errors are handled by `error_code` through `ERROR_TABLE` (rule 18). An unknown code is a `BUG`: it is logged with its request_id and is never swallowed.

## Wiring

Each process builds its real pieces in one module, by direct import:

- **Worker:** `worker/wiring.py` (`build_services`). It opens the database (migrating it after an encrypted snapshot in `pre-migration\`), the single writer thread on its own connection, and the settings store. It builds the provider on first use only: `resolve_environment` picks the environment, `secrets.keys` supplies the keys, and Direct gets its own `httpx.Client` with timeouts and pool limits (rule 12). Missing Plaid keys raise `SecretUnavailable`, which means exit 8 (`SECRETS_UNAVAILABLE`) and the recovery screen. It also builds the sync engine with the product registry, `LocalLinkSession` (an account deselected in update mode is excluded through `UserDataStore`), Replace suggestions, the importer, rebuild, the backup service and purge. It translates lane errors into the worker's own: `DatabaseInUse` and `RotationFailed` from key rotation, an unusable plaid-sync file, and a purge refusal. After each sync, the scheduled backup runs if it is due; a failed backup never fails the sync.
- **Migrating:** `open_app_database` takes the migration lock (a byte-range lock on `<database>.migrate-lock`) before it snapshots and migrates, and checks again under the lock whether anything is still pending; the migration runner also re-reads the schema version inside each `BEGIN IMMEDIATE`. So when the tray and a worker open an old database together, one migrates and the other finds nothing to do. A lock held past two minutes raises `MigrationBusy`.
- **Tray:** `ui/wiring.py` opens and migrates the database through the same helper (`worker.wiring.open_app_database`), retrying while another process migrates, and never builds a provider. Its connection is a `TrayConnection`: for **Change database key** the controller closes it and stops AI access (the HTTP child holds a reader), runs `worker rotate-key`, then opens both again with the new key, whatever the outcome. AI access runs `tallyport.mcp.child.HttpChild` in a separate process. The tray never hosts the MCP HTTP server itself.
- **CLI:** `cli/main.py` reads through `reader.open_reader`, which uses the same Credential Manager store and key loader. It never migrates or writes.

Tests build the worker's real services with a temp AppData, `MemorySecretStore` and `FakeProvider` (`tests/worker/test_wiring.py`). With Sandbox keys, `tests/sandbox/test_live_wiring.py` does the same against live Plaid Sandbox.

## Connection providers

All Plaid access goes through `ConnectionProvider` (`contracts/provider.py`). See [providers.md](providers.md).

## Branding

`branding.py` holds the display name and the stable app ID. Every internal identifier comes from `Identity`: credential targets, mutexes, the task name, the AppUserModelID, the installer AppId, executable names and data paths. A test proves that renaming the display name changes none of them (rule 25).

## Contracts and who owns what

`tallyport.contracts.FROZEN_FILES` lists the frozen contracts (`CONTRACT_VERSION` 3; v2 added `rotate-key`; v3 added `rebuild`, `import-upstream`, a retry countdown in progress and run ownership by the worker; v4 added the installer's commands; v5 added `purge-account` and restore's `drop_newer_connections`; v6 made `ProviderError` a normal, non-frozen exception). Only the coordinating session changes them, and every migration.

| Lane | Milestone | Owns |
| --- | --- | --- |
| A Data | M1 | `src/tallyport/storage/` (except `cipher.py` and `migrations/`), `src/tallyport/reader/`, `rebuild`, upstream importer |
| B Secrets | M2 | `src/tallyport/secrets/` (Credential Manager through `win32cred`, key handling, log scrubber, logging set-up), `src/tallyport/config/` (settings store) |
| C Sync | M3 | `src/tallyport/sync/`, `src/tallyport/products/`, `src/tallyport/providers/direct.py`, `src/tallyport/link/` |
| D Worker | M4 | `src/tallyport/worker/`, `src/tallyport/platform/` (Task Scheduler, named mutex), update check |
| E GUI | M5 | `src/tallyport/ui/` (glossary, notifications, tray, power events). All user-visible text lives in `ui/glossary.py`; CI checks it. |
| F Backup/export | M6 | `src/tallyport/backup/`, `src/tallyport/export/` |
| G Docs | M8 | `docs/` (except `PLAN.md`, `schema.md`, `decisions/`), `README.md` |
| H Packaging | M7 | `packaging/`, `installer/`, release workflow |
| I AI access | M11 | `src/tallyport/mcp/`, `src/tallyport/cli/` |

Every lane may add tests under `tests/<lane folder>/`. Fakes for everything another lane builds are in `tallyport.testing.fakes`. The fixture database is `tallyport.testing.fixture_db` (`python -m tallyport.testing.fixture_db out.db`).
