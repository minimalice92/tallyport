# CLAUDE.md — Tallyport

Tallyport (app ID `tallyport`) is a Windows tray app that keeps an encrypted local copy of bank data current through Plaid. It is a fork of mbafford/plaid-sync (MIT). **`docs/PLAN.md` is the source of truth** for scope, requirements (F1–F38, N1–N11), architecture, data model, milestones (M0–M10) and decisions (D1–D13, all settled: D12 the Apache-2.0 license, D13 the name Tallyport and app ID `tallyport`). Read it before starting work, including its **Implementation notes** section: it records exact Plaid API behaviour, library choices and Windows details already checked against the docs, so don't re-derive them; if a note proves wrong, fix the note in the same change. If this file and the plan disagree, the plan wins; flag the conflict.

## Hard rules (never break these)

1. **Sandbox only.** All development, tests and demos use Plaid Sandbox. Never complete a Production Link, never create a Production Item, never store Production keys in a file. The single exception is the M0 check: with keys the owner enters, Trial Link opens on a real OAuth bank and is cancelled at its login screen, which creates no Item. The project owner links real banks personally, in M9 only.
2. **Never request Production access.** Do not open, fill in or suggest the "Get production access" form. It permanently ends the free Trial plan.
3. **The Item budget is 10 for good.** Removing an Item does not free a slot, and a duplicate link of the same bank login counts as another Item. Nothing in the code may create Items automatically, retry a link in a loop, or force a re-link to work around a software bug.
4. **No secret in plain text, ever.** Plaid client ID and secret, access tokens and the database key live only in Windows Credential Manager (from M2; environment variables `PLAID_CLIENT_ID` / `PLAID_SECRET` before that). Never write them to files, logs, test fixtures, exceptions, commit messages or chat output. Every new log path goes through the scrubber.
5. **One door to Plaid.** Only the worker calls Plaid and writes Plaid data; the tray app asks the worker (link, relogin, update-accounts, replace, remove) and writes only user data and settings.
6. **Read-only.** Request only read products (transactions, liabilities, investments, balance). Never add Transfer, Auth-for-payments or anything that moves money.
7. **Link settings.** Every Link session uses `products: ["transactions"]`, `additional_consented_products: ["liabilities", "investments"]` and `transactions.days_requested: 730`, and passes no `redirect_uri` (Plaid allows HTTP redirect URIs only in Sandbox; without one, OAuth banks open in a pop-up). History depth and consent cannot be added later without re-linking. New accounts at an already-linked bank are added through update mode on the existing Item, never a new link.
8. **Don't break consumers.** Views (`v_*`) are the public interface. Change a view's columns only with a major version and a docs update. Tables may change freely through migrations. Every table, view and column has a `catalog` entry, written in the same migration that creates or changes it.
9. **Migrations are forward-only**, run in a transaction, and are preceded by an automatic backup. Keep raw `plaid_json` on every row so `rebuild` can re-derive tables without calling Plaid.
10. **Backups carry the connections.** Every backup holds the database and an encrypted copy of the Plaid access tokens, protected by the backup passphrase, so restoring on a new PC never requires re-linking a bank.
11. **Money is exact and per currency.** Store amounts as integer minor units with Plaid's currency code; never use floats, and convert Plaid's decimal amounts by parsing the exact decimal text (never `round(x * 100)`); views never add amounts in different currencies.
12. **Pinned Plaid API.** `plaid-python` and the Plaid API version are pinned; every stored Plaid row records `plaid_api_version`. Upgrade only on purpose, with the full Sandbox suite run. Use the new SDK (48.x), not `plaid.legacy`. Its client defaults to Production and to no timeout: always pass the environment explicitly and the provider's own `httpx.Client` with timeouts and pool limits; a test enforces it.
13. **Keep the evidence.** Store the Plaid `request_id` of every call in `plaid_calls`. Never drop an account Plaid stops returning; set `closed_at`. Record each change to a recurring stream in `recurring_stream_history`.
14. **Platform code behind interfaces.** Credential Manager, Task Scheduler, the tray, power events and the SQLCipher library are only called from their interface modules.
15. **Installer keys.** The installer's Plaid API keys page writes straight to Credential Manager through the Windows credential API; keys never touch a file, the registry, a command line or the install log.
16. **Versioned backups.** Every backup records its format and schema version; a backup from any earlier release must restore in the current one, and a test proves it.
17. **Exchange first.** A Link `public_token` is single-use and expires in 30 minutes while the Item already exists at Plaid: exchange it the moment it arrives and store the access token before doing anything else, retrying until it expires.
18. **Expected "errors" aren't errors.** `PRODUCT_NOT_READY` means retry next run; `NO_LIABILITY_ACCOUNTS`, `NO_INVESTMENT_ACCOUNTS` and `PRODUCTS_NOT_SUPPORTED` mean not applicable for that bank. Handle by `error_code` per the plan's error table, never by HTTP status.
19. **No console, no streams.** Windowed builds have `sys.stdout`/`sys.stderr` = `None`: set up file logging and a crash `excepthook` first, and launch child processes with `DEVNULL` pipes and `CREATE_NO_WINDOW`.
20. **Progress without data.** `progress.json` carries only run ID, percent, phase, bank nickname, step name, time remaining and the cancel flag: never amounts, balances, account numbers or transactions. The bar never moves backwards and shows 100% only after the final commit.
21. **One writer, parallel readers of Plaid.** Banks sync in parallel (up to 4); all database writes go through the single writer thread; each bank's update commits atomically, and Cancel rolls back only the bank in flight.
22. **Plain, quiet UI.** Follow the plan's User experience section: user-visible text lives only in the glossary file ("bank connection", not "Item"); no notification for a successful sync; every error message says what to do and offers Copy details (error code and request ID only).
23. **Extend through the seams.** A new Plaid product is a new product module; a new field is a field-map line plus a migration plus `rebuild`; a new feature starts behind a flag; a new setting goes in the settings registry with default and description. Never special-case a product inside the core sync loop, and never change an existing view's columns in place.
24. **AI access stays thin and safe.** The MCP server uses only the standard library at runtime (the official MCP SDK is a CI test dependency only), reads through the reader module, offers read-only tools, filters hidden groups inside the server, writes nothing but protocol messages to stdout in stdio mode, and keeps tool definitions under 1,500 tokens and every result under 8,000 characters.
25. **Ready for a paid edition, without locks.** Everything Plaid-facing goes through the connection-provider interface (Direct now, Hosted later). Every internal identifier (credential targets, mutex, AppData folder, task name, notification app ID, installer AppId) derives from the branding module's stable app ID, never from the display name; the name and app ID appear as literals only in the branding module and docs. Views identify accounts by `account_key`, never Plaid's `account_id`, so Replace a connection (F38) keeps history continuous. Never add license keys, activation or disabled features to this open-source code; signing happens in the release workflow only when signing secrets exist.
26. **Licenses stay clean.** Every bundled dependency must be on the plan's license allowlist; check before proposing one, and regenerate `THIRD-PARTY-NOTICES.txt` in the same change (hand-kept entries cover what pip can't see: CPython's bundled libraries, SQLCipher and OpenSSL inside `sqlcipher3-wheels`, wxWidgets, Inno Setup). Every new source file starts with `SPDX-License-Identifier: Apache-2.0`; files from plaid-sync keep their MIT notice. Don't commit or bundle Plaid's taxonomy CSV unless M0 confirmed its terms allow it.
27. **Public repository hygiene.** Everything committed is public. Commit as the owner's GitHub username and no-reply address with a sign-off (`git commit -s`); never a real name or personal email. Never commit editor lock or temp files (`~$*`, `.~lock.*`): they carry the editing user's name, and a repo check refuses them. Screenshots, fixtures and examples come only from Sandbox data. Workflows never expose secrets to pull requests from forks (no `pull_request_target` with fork code), use least-privilege permissions and pin actions by commit.

## Private owner notes

- `docs/private/OWNER.md` holds the owner's own details: which banks to link, in what order, the accounts at each, and notes about the development PC. The folder is git-ignored.
- Read it when a task needs owner specifics (M9 linking, acceptance checks). Never copy its contents into tracked files, code, tests, fixtures, commit messages, pull requests or logs. Tracked files refer to it only as "the private owner notes".
- If it is missing, carry on with the generic plan and ask the owner only when a step truly needs it.

## How to work

- Work one milestone at a time, in order. A milestone is done only when its exit gate and the Definition of Done in the plan are met and the owner has accepted it.
- Tick tasks in `docs/PLAN.md` as they finish; add a `CHANGELOG.md` entry per milestone.
- Before changing sync logic, write or update a test that captures current behaviour (recorded Plaid responses), then change it.
- Update user-facing docs in the same change as the behaviour.
- Ask the owner before: adding a dependency (after checking its license against the allowlist), changing a decision in the plan, changing a view's columns, or anything that touches the owner's real data or Credential Manager entries outside the app's own namespace.
- Keep generic sync bug fixes small and separate so they can be offered upstream (D9).
- Explain decisions to the owner directly and mechanistically, in short answers without hedging.

## Parallel work

The plan's "Parallel execution" section defines nine lanes (A Data, B Secrets, C Sync, D Worker, E GUI, F Backup/export, G Docs, H Packaging, I AI access) that run after M0 and the contracts session.

- **The coordinator runs the lanes.** One coordinating Claude session owns `docs/PLAN.md`, `CLAUDE.md`, the contracts (interfaces, worker commands, first migration) and every later migration. After the contracts are frozen, it dispatches the lane agents itself as sub-agents, each in its own git worktree, three or four at a time, starting the next as one finishes. It reviews every lane pull request against the plan and this file, requires green CI, merges, and then runs the integration gate. The owner is not asked to start, track or merge lanes.
- **Contract changes.** The coordinator decides a lane's requested contract change itself when it stays within the plan; anything that changes a decision, a requirement or a view's columns goes to the owner.
- **Lane agents** own only their lane's folders.
- **Stay in your lane.** Never edit another lane's code or a contract. If a contract needs to change, stop and describe the change for the coordinator.
- **Use fakes, don't wait.** Build against the fixture database and the stubbed interfaces until the integration gate.
- **Work in your own git worktree and branch** (`lane/<letter>-<task>`), one pull request per task, CI green before merge.
- **Sandbox only applies to every lane.** Lanes may run Sandbox tests at the same time; none ever touch Production.
- **Scheduled code reviews (R1–R8).** At each review point in the plan, the coordinator dispatches a fresh reviewer sub-agent that did not write the code, giving it only the plan, this file, the review's focus and the code under review. Findings are ranked critical, important or minor with file, line and failure scenario. No gate passes with an open critical finding; important findings are fixed or accepted by the owner in the changelog; minor ones go to `docs/BACKLOG.md`.
- **Batch the owner's testing.** Lanes never ask the owner to test. Each lane reports its Windows-only checks to the coordinator, which hands the owner one combined checklist at the integration gate and repeats it until everything passes.

## Environment

- Installs per user (no admin rights; data in the user's own AppData; scheduled task under that user). Targets Windows 10 22H2 and 11, Home and Pro. Home has no BitLocker, Hyper-V or Windows Sandbox, so nothing may depend on them; clean-install tests use VirtualBox.
- Python 3.14, 64-bit (3.12 gets no more Windows binary releases). Plaid client: `plaid-python` 48.x, the new SDK. GUI: wxPython (native Win32 controls, one Properties-style tabbed window). Database: SQLCipher via `sqlcipher3-wheels` (raw-key `PRAGMA key`, WAL, 5 s busy timeout). Secrets: the Windows credential API through `pywin32` (`win32cred`), target names `<app-id>/...` exactly as the plan lists them, with `<app-id>` from the branding module, shared with the installer's `credhelper.dll`. Build: PyInstaller one-file, one packed .exe each for the tray app, the worker and `tallyport-cli` (D10); the CLI is a console build because MCP over stdio and `query` need standard input and output, with icon and version info embedded; the worker is built windowed (no console) because Task Scheduler runs it. Installer: Inno Setup. CI: GitHub Actions on a Windows runner.
- Scheduling (D1, D5): Windows Task Scheduler runs `worker.exe sync` at 00:00, 06:00, 12:00 and 18:00 local time by default, plus at logon and on wake, with "run as soon as possible after a missed start". The tray app triggers the same worker; a named mutex plus a database lock allow one sync at a time.

## Commands

Fill these in during M0 and keep them current:

- Set up: `py -3.14 -m venv .venv` then `.venv\Scripts\python -m pip install --require-hashes --no-deps -r requirements/runtime.txt -r requirements/dev.txt`
- Run tests: `.venv\Scripts\coverage run -m pytest -m "not sandbox"` then `coverage report`; lint `ruff check . && ruff format --check .`; types `mypy`; repo checks `python tools/repo_checks.py all`; licenses `python tools/licenses.py check` and `python tools/licenses.py notices --check`
- Run a Sandbox sync: `python -m pytest -m sandbox` (live Sandbox Item, drift check; needs PLAID_CLIENT_ID / PLAID_SECRET), or `python spikes/plaid_sdk_spike.py`
- Build: `TODO` (M7; the M0 spike packs with `pyinstaller --onefile --exclude-module numpy`)

## Credits and license

The project is licensed Apache-2.0 for new code (D12). Keep upstream's MIT notice in `NOTICE` and on files that came from mbafford/plaid-sync, and credit plaid-sync in the README. Every commit carries a DCO sign-off (`git commit -s`). The README, installer and About box say the app is not affiliated with or endorsed by Plaid Inc.; Plaid's name is used only to say what the app connects to, never its logo. MCP is named only descriptively ("works with MCP"), never in the product name. The icon is the violet tally gate in `assets/icons/`; regenerate it only with `make_icons.py`. The full list of repository and documentation files is in the plan's "Documentation and repository files" section.
