# Tallyport — Project Plan

Dec 14, 2026 · Tallyport project

The tray app is a Windows background service that keeps an encrypted local copy of the owner's bank data current with no manual work, and exposes it cleanly to anything built later. Tallyport is a fork of [mbafford/plaid-sync](https://github.com/mbafford/plaid-sync) (MIT), keeping its sync engine and replacing its storage, secrets, scheduling and interface. It is released as open source under the license in D12, and is not affiliated with Plaid Inc.

## Overview

**Purpose.** Pull transactions, balances, credit card and loan details, investments and recurring-charge detection from Plaid on a schedule, into a local database that a forecast app, an AI tool or a spreadsheet can read without touching Plaid.

**In scope**

- Fork of plaid-sync with its cursor-based sync, re-login flow and account filtering kept
- Encrypted SQLite (SQLCipher) holding raw Plaid JSON plus normalized tables and views
- Secrets in Windows Credential Manager; no secret ever written to a plain file
- Recurring detection, card and loan liabilities, investments, re-login and stale-data warnings, sync now, sync log, CSV export, encrypted backup that carries the bank connections, diagnostics export
- Scheduling with catch-up after sleep, and in-app update notices
- Tray icon and app identity; one Properties-style window (General, Connections, Activity, Options); first-run wizard and built-in help; account nicknames and groups; adding accounts at a linked bank without a new link; per-user installer with shortcut, Start menu and startup options; close to tray
- Read-only reader module and query command, a self-describing catalog, change tracking, README, schema reference and an integration guide for other consumers
- Automated tests against Plaid Sandbox
- Open-source release: license and notice files, third-party notices bundled with every build, the documentation set, contributor and security policies, and checksums, an SBOM and provenance attestations on every release
- Edition seams: the connection-provider interface (Direct only), the branding module with a stable app ID, and Replace a connection

**Out of scope for this project**

- The forecast app, recurring-bill planner UI and bill matching
- AI features beyond the read-only MCP server (no chat window or model inside the app)
- Mobile access, web UI, webhooks, cloud hosting, multiple people as owners (account groups cover Personal versus Family, and can become owners later by migration), converting between currencies (amounts are kept and totalled per currency)
- Moving money or any write access to bank accounts
- The paid edition itself: the hosted service, user accounts, billing and Plaid Production access. 1.0 builds only the seams (see Open source now, paid edition later)

**Success criteria**

1. Runs for 30 days on the development PC with no manual action except re-logins the bank forces.
2. A missed sync (sleep, reboot, outage) is caught up within 5 minutes of the PC being available.
3. No Plaid secret, access token or database key exists in plain text anywhere on disk, logs included.
4. A stranger can install it on a clean Windows PC, link a Sandbox bank and see data using only the README.
5. Uninstall removes the app, its scheduled task and its startup entry, and asks before deleting data and secrets.
6. Every release carries complete license notices for everything inside it, and CI fails on any dependency whose license isn't on the allowlist.

## Roles and constraints

| Role | Who | Responsibilities |
| --- | --- | --- |
| Product owner and tester | The project owner | Priorities, decisions, acceptance testing, all real bank linking |
| Developer | Claude | A coordinating session plus lane agents and independent reviewer agents: design, code, tests, docs, packaging |
| Upstream | mbafford/plaid-sync maintainer | License source; generic fixes offered back as pull requests |
| Outside contributors | Anyone, once the repository is public | Pull requests with a DCO sign-off; reviewed by the coordinator, approved by the owner |

**Hard constraints**

- **Plaid Trial: 10 Items, for good.** Each bank login uses one; removing an Item does not return the slot. All development and automated tests run in Sandbox; the one exception is the owner-run M0 check that opens Trial Link and cancels at the bank's login screen, which creates no Item. Real banks are linked only by the project owner, only in milestone 9.
- **Never submit a Production access request.** It ends Trial permanently. The app shows a warning wherever it links to Plaid's dashboard.
- **Windows Home: no BitLocker.** Windows Home editions are a first-class target, so the database is protected by SQLCipher alone. On a Home PC, check whether it supports Windows Device Encryption (Settings → Privacy & security → Device encryption); if it does, turn it on.
- **Windows Home: no Windows Sandbox or Hyper-V.** Clean-install tests use a VirtualBox VM.
- **One machine, sometimes asleep.** Design for missed schedules, not continuous uptime.
- **Public use.** Nothing hard-coded to the owner's banks, accounts or paths; everything personal is configuration. Owner-specific details live only in docs/private/, which is git-ignored and never quoted in tracked files, commits or pull requests.
- **Public from the first commit. **Every file, commit and pull request is public: commits use the GitHub no-reply address, screenshots and examples come only from the Sandbox fixture, and every bundled dependency's license must allow redistribution inside a packed executable (Dependencies and licenses).

## Getting started

Do steps 1 to 5 once on the development PC (about an hour), then paste the step 6 prompt into Claude Code. After that a coordinating Claude session runs the work, including all parallel agents, and stops only at the gates for the owner's approval. Linking real banks waits until step 9.

### 1. Accounts

- [ ] A Claude plan that includes Claude Code (Pro or higher). Running several lane agents at once uses the plan's limits faster.
- [ ] A GitHub account.
- [ ] A Plaid Dashboard account: sign up at dashboard.plaid.com and verify the email address. On the Dashboard's Keys page, note the client ID and the **Sandbox** secret. Also apply for the free Trial at dashboard.plaid.com/trial-plan: it costs nothing, uses no connection until a bank is actually linked, and the M0 Link test needs it. The application asks you to accept Plaid's Master Services Agreement and security attestations and to verify your identity; most are approved automatically, and a manual review takes 2 to 3 business days by email. Almost all OAuth banks, including the large US ones, work on the Trial without separate OAuth registration. Never click "Get production access".

### 2. Install the tools on the development PC

Run these in PowerShell (no Administrator needed except where Windows asks):

```powershell
winget install Git.Git
winget install Python.Python.3.14
winget install GitHub.cli
irm https://claude.ai/install.ps1 | iex
```

Then open a **new** PowerShell window and check each one:

```powershell
git --version
python --version
gh auth login
claude --version
```

Run `claude` once and follow the browser prompt to sign in. Git for Windows matters: it gives Claude Code its Bash tool. VirtualBox (for clean-install tests) and Inno Setup are installed later, in M7, when the agent asks.

### 3. Fork the repository

The repository is public from the first push, and its first commit already carries the Apache-2.0 license (D12). The fork takes the app's name, tallyport (D13).

```powershell
mkdir $env:USERPROFILE\Projects -Force
cd $env:USERPROFILE\Projects
gh repo fork mbafford/plaid-sync --clone --fork-name tallyport
cd tallyport
```

A fork of a public repository is public. That's fine: no secret or bank data ever goes in the repo, and a fork is what lets fixes go upstream (D9). Then open the fork on github.com, go to the **Actions** tab and enable workflows (GitHub turns them off on new forks).

Keep your name and email out of the public history. On github.com, open Settings → Emails, tick **Keep my email addresses private** and **Block command line pushes that expose my email**, and copy the no-reply address shown there. Then:

```powershell
git config --global user.name "<your GitHub username>"
git config --global user.email "<the no-reply address>"
```

Every commit carries a sign-off line (D12), and with these settings it shows only your username and the no-reply address. M0 turns on the repository's protections (branch protection, secret scanning, private vulnerability reporting) and asks you to confirm them.

### 4. Set the Sandbox keys

On the development PC, as user environment variables (replace the placeholders):

```powershell
[Environment]::SetEnvironmentVariable("PLAID_CLIENT_ID", "<client id>", "User")
[Environment]::SetEnvironmentVariable("PLAID_SECRET", "<sandbox secret>", "User")
```

For the Windows CI runner, as repository secrets (each command prompts for the value):

```powershell
gh secret set PLAID_CLIENT_ID
gh secret set PLAID_SECRET
```

Open a new terminal afterwards so the variables load. Never paste keys into a chat, a file or a commit. M2 moves the keys into Credential Manager.

### 5. Put the files in place

| File | Goes in | Where it comes from |
| --- | --- | --- |
| This plan | `docs\PLAN.md` | Export this doc as Markdown from the doc's menu |
| `CLAUDE.md` | Repository root | From the project chat |
| Icon set | `assets\icons\` | Unzip tallyport-icons.zip from the project chat |
| Private owner notes | `docs\private\OWNER.md` | From the project chat; git-ignored, never committed |

Diagrams may not survive the Markdown export; the text around them carries everything an agent needs. Then commit:

Before the first commit, add the private-file rules to `.gitignore` (upstream already ignores its INI, backup and database files):

```powershell
Add-Content .gitignore "`n# tallyport: never commit`ndocs/private/`n*.sqlite`n*.sqlcipher`nbackups/`ndiagnostics-*.zip`n.env"
git status   # docs/private must not appear in the list
```

```powershell
mkdir docs\private -Force
# move the plan, CLAUDE.md and the unzipped icons into place, then:
git add .gitignore CLAUDE.md docs/PLAN.md assets/icons
git commit -m "Add project plan, agent rules and icon set"
git push
```

The folder now looks like this:

```
Projects\
  tallyport\            ← coordinator works here
    CLAUDE.md
    docs\PLAN.md
    docs\private\OWNER.md   ← git-ignored
    assets\icons\
    plaid-sync.py, plaidapi.py, … (upstream code)
  tallyport-lanes\      ← created in step 7, one folder per lane
```

### 6. Start the coordinator: M0

In `Projects\tallyport`, run `claude` and paste:

```
You are the coordinator for Tallyport. Read CLAUDE.md and docs/PLAN.md in full before doing anything.

Run milestone M0 exactly as the plan lists it: project layout, pinned dependencies, CI on a Windows runner, baseline tests of the upstream sync behaviour, and the two spikes (SQLCipher packaging on Windows, and an OAuth bank linking from the 127.0.0.1 Link page with no redirect_uri: fully in Sandbox, then with the Trial keys only up to the bank's login screen and cancelled there. Ask me to enter the Trial keys when you reach that step; never store them in a file). Fill in the Commands section of CLAUDE.md as you go.

Sandbox only. Ask me before adding any dependency the plan doesn't name. When M0's exit gate is met, stop and give me a short report: what passed, what I need to check on this PC, and anything that changes the plan. Don't start the contracts step until I approve.
```

### 7. Contracts and lanes, run by the coordinator

After M0 is approved, paste this into the same coordinator session. From here the coordinator dispatches, reviews and merges the lane agents itself; the owner only answers at the gates.

```
M0 is approved. Do the contracts step from the plan's Parallel execution section: schema and catalog as the first migration, module interfaces, worker commands with exit codes and status format, and the fixture database generator. Commit and freeze them.

Then run the lanes yourself. For each lane, A through I as the plan lists them, dispatch a sub-agent in its own git worktree on a branch named lane/<letter>-<task>, with the lane brief below. Run three or four lanes at a time and start the next as one finishes. Review every lane pull request against the plan and CLAUDE.md, require green CI, and merge it. Run each scheduled code review (R1 to R8 in the plan) with a fresh reviewer sub-agent at the point the plan names, and don't pass a gate with an open critical finding. If a lane asks for a contract change, decide it yourself when it stays within the plan; otherwise stop and ask me.

Lane brief: "You are lane <letter> (<name>, milestone <M>) for Tallyport. Read CLAUDE.md and docs/PLAN.md. Build only your lane's tasks, against the frozen contracts and the fixture database. Stay in your lane's folders; if a contract must change, stop and report what and why. One pull request per task, CI green before merge. Finish with a list of checks that need hands-on Windows testing."

When every lane is merged, continue straight into the integration step and stop only when you have the acceptance checklist for me.
```

Lane letters: A Data (M1), B Secrets (M2), C Sync (M3), D Worker (M4), E GUI (M5), F Backup/export (M6), G Docs (M8), H Packaging skeleton (M7), I AI access (M11).

### 8. Integration and acceptance

The coordinator runs the integration gate on its own: it replaces every fake with the real piece, runs the full live Sandbox suite on the Windows runner, finishes M7 (installer, upgrade, uninstall) and M8 (docs), then hands the owner one checklist covering every lane's Windows checks. Work through it on the development PC and reply with what failed; the coordinator fixes it and re-issues the checklist until everything passes.

If a session ends partway, start a new one in the repository folder with:

```
Read CLAUDE.md and docs/PLAN.md, check the repository, worktrees and open pull requests, and continue the coordinator role from where it stopped.
```

### 9. Real banks: M9

- [ ] Confirm the Trial applied for in step 1 is active. Never click "Get production access".
- [ ] Once approved, run the Tallyport installer. On its Plaid API keys page, enter the client ID and the **Production** secret from the Dashboard's Keys page (the Trial uses Production keys); they go straight into Credential Manager. Then finish the first-run wizard.
- [ ] Link the owner's banks one at a time, in the order the private owner notes list them (D6), following the linking rules below.
- [ ] Let it run for 30 days; report anything odd to the coordinator.

### Linking rules for real banks

- Every Item is linked with `transactions` as the product, `liabilities` and investments as additional consented products, and `days_requested: 730`. Consent and history depth can't be added later without re-linking.
- On a bank's own sharing screen, select every account to track, including closed cards that still carry a balance. If a closed account doesn't appear afterwards, note it; Plaid may not return it.
- Recurring detection is part of Transactions and needs no extra consent.
- Never link the same bank login twice: a duplicate Item also counts against the 10. Never re-link to fix a software problem; fix the software. Re-link only for a bank-side failure, and only from the reserve.

## Requirements

**Functional**

| ID | Requirement | Acceptance check |
| --- | --- | --- |
| F1 | Link a bank through Plaid Link in the default browser | Sandbox bank links; Item appears in Connections |
| F2 | Re-login (update mode) for an Item that needs it | Sandbox `reset_login` → warning → re-login clears it |
| F3 | Scheduled sync of transactions and balances, cursor-based | New Sandbox transactions appear after the next run |
| F4 | Catch-up sync after sleep, reboot or missed runs | Sleep through a run → sync within 5 min of wake |
| F5 | Sync now, with an optional bank refresh | Button triggers a run; refresh is a separate option |
| F6 | Recurring detection stored per Item | Streams table filled; new and changed streams flagged; if the plan lacks Recurring, the app says so and keeps syncing |
| F7 | Credit card liabilities: statement balance, minimum, due date | Values stored per card account per sync |
| F8 | Re-login warnings from consent expiry and Item errors | Tray alert at 14 and 3 days before expiry and on error |
| F9 | Sync log of every run | Start, end, result, counts, error code per Item |
| F10 | CSV export of any view, chosen date range | File opens correctly in Excel and Google Sheets |
| F11 | Encrypted backup of the database and the bank connection tokens: folder, schedule and retention chosen by the user | A backup restored on a second PC syncs without re-linking any bank; each backup carries its format and schema version, and a backup from an older release restores in a newer one |
| F12 | Per-account include/exclude, nickname and group (e.g. Personal, Family), set in a dialog right after linking and editable in Connections | Excluded accounts never written; nickname and group appear in every view |
| F13 | Tray icon with status colour and menu | Green, syncing, warning and error states visible |
| F14 | One Properties-style window with General, Connections, Activity and Options tabs and OK, Cancel, Apply | Opens from the tray; each tab reachable in one click from the tray menu |
| F15 | Start with Windows and close to tray options | Both toggles take effect without restart |
| F16 | Installer and uninstaller; the installer offers three optional checkboxes: desktop shortcut, Start menu entry, start automatically with Windows | Clean VM install and uninstall leave no stray files, tasks or keys; each checkbox choice is honored and its shortcut or startup entry is removed on uninstall |
| F17 | In-app update notice for new releases | New GitHub release shows a notice; no silent install |
| F18 | One-time import from an upstream plaid-sync INI and database | Tokens move to Credential Manager; INI and .bkp files offered for secure deletion |
| F19 | Read-only access module and query command: gets the key from Credential Manager and opens the database read-only | A script running as the same Windows user reads v\_spending without handling the key |
| F20 | Catalog of every table, view and column: description, type, unit, sign convention, example | describe v\_spending prints it; CI fails if any view column lacks a description |
| F21 | Change tracking: every row records the sync run that added or last changed it | A consumer fetches everything changed since a given run, removals and pending-to-posted included |
| F22 | Stale-data alert and data age | Tray turns yellow after 24 h without a successful sync; data\_as\_of exposed to consumers |
| F23 | App identity: one icon set used by the tray (four states), taskbar, Explorer, desktop shortcut, Start menu, installer and Task Manager | Every surface shows the icon; Task Manager lists both processes as Tallyport with the icon, from the version info embedded in each executable |
| F24 | Investments: holdings, investment transactions and securities for brokerage and retirement accounts | A Sandbox brokerage Item syncs holdings and trades into their tables and v\_holdings\_latest |
| F25 | Add or remove accounts at an already-linked bank through Plaid update mode, without a new Item | A new Sandbox account appears under the same Item; the Items-used counter does not change |
| F26 | Per-user install: no admin rights, data in the user's own AppData, scheduled task under that user | Two Windows users on one PC each install and sync independently without seeing each other's data |
| F27 | Currency safety: every amount stored exactly with its currency code; views never add across currencies | A fixture with USD and CAD accounts totals each currency separately; no float rounding errors |
| F28 | Help → Export diagnostics: one zip of scrubbed logs, sync log and versions | The zip contains no token, secret, key, account number or transaction detail |
| F29 | First-run wizard (Plaid keys if the installer step was skipped, backup passphrase and folder, schedule, first link) and built-in Help: How to use (what each tray colour means and what to do) and What's next (example queries, CSV export, AI setup) | A new user reaches a green tray icon with one linked Sandbox bank using only the wizard; Help opens offline |
| F30 | Installer "Plaid API keys" page: explains the free Trial and its 10-connection limit, links to the Plaid Dashboard sign-up and Trial pages with a warning never to request Production access, and takes the client ID and secret (masked), or Skip to enter them later in the app | Keys entered there appear in Credential Manager and the app starts without asking again; they never touch disk, the registry, a command line or a log |
| F31 | Recovery screen when the database key or bank tokens can't be read (for example after an administrator resets the Windows password): restore from a backup with the backup passphrase, or re-enter the Plaid keys | With the credentials deleted, the app opens the recovery screen instead of crashing, and a restore brings back every bank without re-linking |
| F32 | Fast parallel sync with accurate progress: banks in parallel, fresh data first, a progress bar in the General tab, percent in the tray tooltip and menu, and Cancel sync | The acceptance checks in Sync performance and progress |
| F33 | User experience as specified in User experience: tray menu, tabs, grouped Options with Restore defaults and settings export/import, per-kind notification choices, Pause syncing, installer and uninstaller pages | Owner usability pass: every task in How to use is reachable in two clicks or fewer from the tray, and no successful sync produces a notification |
| F34 | Extension safeguards as specified in Extending without debt: product modules, declarative field maps, drift detection, feature flags, versioned settings and formats | A dummy product module added in a test runs through sync, progress, Connections and the catalog with no core change; an injected unknown field lands in schema\_drift |
| F35 | Built-in read-only MCP server, on by default, over stdio and Streamable HTTP, as specified in AI access | The acceptance checks in AI access |
| F36 | Open-source release package: LICENSE, NOTICE, generated THIRD-PARTY-NOTICES, an SPDX header on every source file, and Help → About with version, license, notices, source link and the not-affiliated-with-Plaid line | CI regenerates the notices with no diff and finds every header; the installer, About box and each release carry the notices |
| F37 | Edition seams: every Plaid call goes through the connection-provider interface, and every internal identifier derives from the branding module's app ID | A fake provider passes the provider contract tests with no core change; changing the display name in a test build changes no credential target, folder, task, mutex, notification ID or installer AppId |
| F38 | Replace a bank connection: a new link to the same bank takes over an old connection's accounts, keeping one continuous history, as specified in Data model | Sandbox: link, sync, link the same bank again, replace; each account shows one history with no duplicates in the overlap, keeps its nickname, group and overrides, and the old connection is archived |

**Non-functional**

| ID | Requirement |
| --- | --- |
| N1 | No secret, token or key in plain text on disk or in logs |
| N2 | Database encrypted at rest (SQLCipher, AES-256) |
| N3 | Read-only by design: only Plaid read products are ever requested |
| N4 | No telemetry; the only network calls are to Plaid and the GitHub releases API |
| N5 | A failed or interrupted sync never corrupts data or loses the cursor |
| N6 | Idle use under 60 MB RAM and no CPU between runs |
| N7 | Runs on Windows 10 22H2 and Windows 11, Home and Pro |
| N8 | Schema changes migrate forward automatically, with a backup first |
| N9 | Plaid's raw JSON kept, so normalized tables can be rebuilt without refetching |
| N10 | Accessible: keyboard navigation, readable at 150% scaling, screen readers and high-contrast themes work through native controls |
| N11 | Supply chain: every bundled dependency on the license allowlist and locked with hashes; each release carries SHA-256 checksums, a CycloneDX SBOM and GitHub build-provenance attestations |

## Architecture

*Diagram: One worker writes; everything else reads views (architecture · 7 components, 1 encrypted database)*

Only the sync worker calls Plaid, always through the connection provider, and writes Plaid data; the tray app asks the worker to link, re-login, add accounts or remove a bank. The tray app writes only user data and settings (nicknames, groups, category overrides, options) and reads the sync log for status. The worker's daily update check is the only other network call (GitHub Releases).

**Stack**

| Part | Choice | Why |
| --- | --- | --- |
| Language | Python 3.14 (64-bit) | `Binary security releases until October 2027 (3.12 now gets source-only fixes); every native dependency has 3.14 wheels` |
| Sync engine | Upstream `plaidapi.py` and sync logic, refactored into a package | Proven cursor sync and re-login flow |
| Database | SQLCipher via `sqlcipher3`-wheels | Drop-in encrypted SQLite |
| Secrets | `Windows credential API through pywin32 (win32cred), fixed target names` | DPAPI-protected, no plain files |
| GUI and tray | wxPython | Wraps real Windows controls, so it looks and behaves like Windows itself (D2) |
| Scheduling | Windows Task Scheduler + worker executable | Survives tray crashes, catches missed runs (D1) |
| Link page | Local HTTP server on 127.0.0.1, one-time token, no redirect\_uri: Plaid allows HTTP redirects only in Sandbox, and without one, OAuth banks open in a pop-up | Upstream approach, hardened |
| Build | PyInstaller | Three single packed executables: tray and worker (windowed), and tallyport-cli (console, for query, describe and MCP over stdio) (D10) |
| Installer | Inno Setup | Install, uninstall, task and startup registration (D3) |
| CI | GitHub Actions, Windows runner | Tests, lint, dependency audit, release builds |
| Plaid API | plaid-python (the new SDK, 48.x) and the Plaid API version both pinned; the version is stamped on every stored row | Each library release is pinned to an API version, so a library upgrade is what changes behaviour; upgrades happen on purpose, with the Sandbox suite run |
| Connection provider | One interface; Direct (the user's own Plaid keys) in 1.0, Hosted later | A paid edition is a new provider, not a rewrite (F37) |
| Branding | One module: display name, stable app ID, publisher, icons, update feed | A rename (D13) or branded build is configuration |
| License | Apache-2.0 for new code, plaid-sync's MIT notice kept (D12) | Open source now, a paid edition possible later |

**Identity**

The icon is the "tally gate": a violet rounded square (#5B21B6) holding a white arch, a doorway or port, with two bold lavender tally marks (#C4B5FD) inside. It is flat and built in two layers (background and symbol), so the same art can feed iOS-style layered icons with light, dark and tinted variants later. Tray icons add a status dot in the bottom-right corner, each with its own glyph so state never relies on colour alone: green check when all is well, blue arc while syncing, amber "!" when a bank needs attention, red "×" on error. Large art covers 32 px and up; separate hand-tuned art keeps the 16 to 24 px sizes crisp in the tray. The icon uses no Plaid name, logo or colours.

&#91;image: Tallyport icon at every size, its dark variant, and the four tray states on light and dark taskbars\]

| File | Sizes | Used by |
| --- | --- | --- |
| `assets/icons/tallyport.ico` | 16 to 256 px | Both executables (taskbar, Explorer, Task Manager), desktop shortcut, Start menu entry, installer and uninstaller |
| `assets/icons/tray-ok.ico`, `tray-syncing.ico`, `tray-warning.ico`, `tray-error.ico` | 16, 20, 24, 32 px | Tray icon states (F13) |
| `assets/icons/wizard-small-55.bmp`, `wizard-small-110.bmp` | 55, 110 px | Inno Setup wizard header at 100% and 200% scaling |
| `assets/icons/tallyport.svg`, `tallyport-16.svg`, tallyport-dark.svg, 1024 px PNG masters (light and dark), `make_icons.py` | Source | Regenerates every file above |

## User experience

Day to day the app asks for nothing: it stays in the tray, syncs on schedule, and speaks up only when the user has something to do. Everything it shows fits on one screen and uses plain words.

### Principles

- **Silent when healthy.** No notification for a successful sync. A notification appears only when the user must act (re-login, error, recovery) or opted in (new recurring charge, weekly summary).
- **One place for everything.** One Properties-style window with four tabs; every tray action opens the tab it concerns.
- **Plain words.** The UI says "bank connection", never "Item"; "re-login", never "update mode"; "data as of 9:14 AM", never a timestamp format. A glossary in the code keeps the wording consistent.
- **Defaults that work.** A user who clicks Next through the installer and OK in the wizard ends up with a correct, safe setup. Every option has a sensible default and a one-line explanation under it.
- **Windows conventions.** Double-click the tray icon opens the window; right-click opens the menu; Esc closes dialogs; OK, Cancel and Apply behave as in any Properties dialog (Apply greyed out until something changes); every control has a keyboard access key.
- **Every error is actionable.** Each message says what happened, what to do, and has a Copy details button that copies the error code and Plaid request ID, never secrets or amounts.

### Tray

Hover: "Tallyport — Up to date · data as of 9:14 AM", or the syncing and warning texts from the progress section.

```
Sync now
Syncing… 42%            (only while syncing; disabled line)
Cancel sync             (only while syncing)
────────────────
Re-login to <bank>…     (only when a bank needs it)
────────────────
Open Tallyport
Connections
Activity
Options
Help
────────────────
Pause syncing  ▸  1 hour / Until tomorrow / Until I resume
Exit
```

### Window tabs

| Tab | Shows | Main actions |
| --- | --- | --- |
| General | Overall status, data as of, next sync, the progress bar while syncing, one line per bank (nickname, health, last sync), bank connections used out of 10 | Sync now (with an optional "ask banks for the newest data" tick box) |
| Connections | Banks, and under each its accounts with nickname, group, included, closed | Add bank, Re-login, Add or remove accounts, Rename, Change group, Disconnect |
| Activity | The sync log, newest first, filterable by bank and result, plus notices such as new recurring charges and data changes from Plaid | Copy details, Export diagnostics |
| Options | Grouped settings (below) | Restore defaults, Export and import settings |

**Options, grouped:**

- **Schedule:** sync times (default 00:00, 06:00, 12:00, 18:00), sync at logon, sync after sleep.
- **Startup and window:** start with Windows, close to tray.
- **Notifications:** one tick box per kind: needs action (always on, cannot be turned off), errors, new or changed recurring charges, weekly summary (off by default).
- **Backup:** folder, schedule, how many to keep, change backup passphrase, Back up now, Restore.
- **Export:** default folder and date range for CSV.
- **Advanced:** log detail level, open data folder, rotate database key, Plaid keys, features in preview (below).

* **AI access:** on or off, which groups the AI can see, allow SQL, HTTP server and port, regenerate token, and one-click set-up for Claude Desktop, Claude Code, LM Studio and Open WebUI (see AI access).

### Installer

1. Welcome (what the app does in two lines, and that it is not affiliated with Plaid Inc.).
2. License: the project license and the third-party notices, on one scrollable page.
3. Plaid API keys (F30), with Skip.
4. Options: desktop shortcut (off), Start menu entry (on; notifications need it), start with Windows (on).
5. Ready to install.
6. Finish: "Launch Tallyport" ticked.

No install-folder page: per-user installs go to the user's AppData, which is right for everyone. An upgrade shows only Ready and Finish, keeping every earlier choice.

### Uninstaller

One page, three tick boxes, each with one line of explanation: delete my synced data, delete my backups, delete my Plaid keys and bank connection tokens. All unticked by default, so a reinstall picks up where it left off. A fourth, also unticked, disconnects every bank at Plaid first, with the note that this does not give back Trial connection slots.

### First-run wizard

Four short steps: Plaid keys (skipped if the installer stored them), backup passphrase and folder, schedule (defaults shown, Next to accept), and Add your first bank. It ends on the General tab with the first sync running.

### Help and About

Help opens the built-in pages (How to use, What's next), rendered offline from the same Markdown files as `docs/user-guide.md`, so the two never drift. Help → About shows the version, the connection provider, the license, the third-party notices, a link to the source code, and "Not affiliated with or endorsed by Plaid Inc."

## Scheduling and updates

Decided: a headless sync worker that Windows Task Scheduler runs, with the tray app as its controller. Syncs then keep running when the tray is closed or has crashed, and Windows itself handles missed runs.

**Options compared**

| Option | How it runs | Strength | Weakness |
| --- | --- | --- | --- |
| A. Timer inside the tray app | A scheduler thread in the GUI process | Simplest; one process | Tray closed or crashed = no syncs; must detect wake itself |
| B. Task Scheduler + worker (recommended) | Scheduled task runs `worker.exe sync`; tray triggers the same worker | Survives tray crashes; built-in "run as soon as possible after a missed start" and wake/logon triggers | Two executables; task registered by installer |
| C. Windows service | Always-on service process | Runs before logon | Runs as a system account, so it can't read the user's Credential Manager; much more complex install |

**Option B in detail**

- **Triggers:** at 00:00, 06:00, 12:00 and 18:00 in the Windows local time zone by default, at logon, and on wake; times and frequency are set in the Options tab. "Run as soon as possible after a missed start" covers everything else.
- **One sync at a time:** a named Windows mutex plus a database lock. A second run that finds a sync in progress exits as "skipped" in the log.
- **Jitter:** each scheduled run waits 0 to 5 minutes at random so wake, logon and interval triggers don't pile up.
- **Retries:** network and Plaid 5xx errors retry 3 times with backoff (1, 4, 15 minutes). Errors that need the user (`ITEM_LOGIN_REQUIRED`, consent expired) never retry; they raise a warning.
- **Per-Item isolation:** one bank failing does not stop the others.
- **Atomic writes:** each Item's sync is one database transaction, and its cursor is saved in that same transaction. An interruption rolls back cleanly and the next run resumes from the last good cursor.
- **Tray as controller:** it reads status from the sync log, starts runs through the same worker, and edits the task's interval from Options.
- **Cost guard:** the bank refresh (F5) is never scheduled, only manual, because it is billed per call on paid plans.

**App updates**

- The worker checks the release feed named in the branding module (GitHub Releases for community builds) once a day for a newer version and the tray shows a notice with the changelog.
- Installing is a click on the notice that downloads the installer, verifies its SHA-256 against the release and, on a signed channel, its Authenticode signature and publisher, then runs it. Every release also carries build-provenance attestations that anyone can check with gh attestation verify. No silent updates.
- Every update backs up the database before running schema migrations (N8).

## Sync performance and progress

A run takes about as long as its slowest bank, not the sum of all banks, and the progress bar is driven by learned step timings so it moves steadily and reaches 100% only when the run is done. Nothing here comes near a Trial or rate limit: calls to linked Items are unlimited on the Trial, and each Item gets at most one call per product per run.

### How a run is made fast

1. **Plan first.** The worker builds the run's step list before any call: for each bank, the steps that are due (see the schedule below), skipping banks in an error state and products marked not applicable.
2. **Banks in parallel.** One thread per bank, up to 4 at once, sharing one `plaid-python` client on one httpx.Client whose pool allows at least 8 connections (httpx.Limits), so TLS handshakes are reused. Within a bank, transaction pages stay sequential (each needs the previous cursor), but the bank's other calls run alongside them.
3. **Fresh data first.** Phase 1 does `/item/get`, `/accounts/get` and the transactions sync for every bank; phase 2 does liabilities, holdings, investment transactions and recurring. Each bank's phase 1 commits as soon as it finishes, so new transactions reach the views before phase 2 starts.
4. **One writer.** Network threads hand finished batches to a single database-writer thread, which commits each bank's update in one transaction. Network calls never wait on the database and the database never sees two writers.
5. **Skip what can't have changed.** Due-schedule per product:

| Step | When it runs | Why |
| --- | --- | --- |
| `/item/get`, `/accounts/get`, transactions sync | Every run | Health, balances and transactions change often |
| Liabilities | First run each day, and on Sync now | Plaid refreshes it about once a day |
| Holdings | First run each day, and on Sync now | Prices are previous-close |
| Investment transactions | First run each day (rolling 30 days) | Not cursor-based; a window re-fetch is the cost |
| Recurring | First run each day, and after new transactions on a bank | Streams change only when transactions do |
| Bank refresh | Sync now only, if the user ticks it | Slow (up to 30 s or more) and rate-limited |

6. **Timeouts sized per call.** 10 s to connect; 30 s to read for normal calls; 60 s for the bank refresh.
7. **Measure the fixed cost.** *M0 result: a one-file build that imports plaid, httpx, sqlcipher3 and win32cred takes 1.3 to 1.8 s per launch (0.36 s from source), under the threshold, so scheduled runs and Sync now both use the one-file worker.* A packed one-file .exe unpacks itself on every launch. M0 measures the worker's start-up time; if it adds more than 3 seconds a run, the tray runs Sync now through a worker it keeps warm while the window is open, and scheduled runs keep the one-file worker.

### How progress stays accurate

- **Weights from history.** Each step's expected duration is learned per bank: an exponentially weighted average of that step's past durations, stored in `sync_run_items`. Percent complete = finished expected time ÷ total expected time for the run.
- **First runs have no history.** Initial syncs estimate transaction pages from the history requested and the bank's account count, then correct as pages arrive.
- **Unknown page counts.** While `has_more` is true, the step adds its average page time per extra page. When the estimate grows, only the remaining share of the bar is rescaled, so the bar never moves backwards.
- **Waiting is visible.** If Plaid answers "not ready" or a call is retrying, the label says so ("Example Bank: waiting for Plaid, retry in 15 s") instead of the bar sitting still with no reason.
- **Honest ends.** The bar stops at 99% until the final commit and the status write, then shows 100% and "Synced 3 banks, 42 new transactions".

### How progress reaches the screen

- **Progress file.** The worker writes `%LOCALAPPDATA%\<app-id>\progress.json` up to 4 times a second by writing a temp file and renaming it over the old one: run ID, percent, phase, current bank's nickname and step, seconds remaining, and whether a cancel was requested. It holds no amounts, balances or transactions. A file rather than a pipe means the tray can start mid-run, crash or restart and still pick the run up.
- **Tray.** While the worker's sync mutex is held, the tray reads the file every 250 ms. The icon switches to the blue syncing state; the hover tooltip reads "Tallyport — Syncing 42% · Example Bank: transactions" (Windows caps tray tooltips at 128 characters, so labels are trimmed); the right-click menu's first line becomes a disabled "Syncing… 42%" followed by "Cancel sync". Tooltip text updates at most once a second to avoid flicker.
- **General tab.** A determinate `wx.Gauge` (range 1000, for smooth movement), a line with percent, phase and about how long is left, and the per-bank list shows each bank's current step and its own small progress. While the window is open, `wx.AppProgressIndicator` mirrors the percent on the taskbar button.
- **Cancel.** Cancel sets a flag the worker checks between pages and between steps. Banks already committed stay committed; the bank in flight is rolled back and its cursor unchanged, so the next run resumes cleanly.

### Acceptance

- A run over three Sandbox banks takes no more than the slowest bank's time plus 2 seconds.
- In a test with a fake clock and scripted Plaid responses, the bar never decreases, never shows 100% before the run ends, and after three runs its time-remaining estimate is within 15% of the actual time.
- Killing the tray mid-run and restarting it shows the same run's progress within one second.

## AI access (MCP server)

Tallyport ships its own MCP server in 1.0, on by default, so Claude and local AI apps can answer questions about the user's money from the synced data. It is read-only, has no runtime dependencies beyond the app itself, spends as few tokens as possible, and recovers from problems on its own.

### Shape

- **Built in, no extra packages.** A small MCP server written on the standard library (JSON-RPC over stdio, and Streamable HTTP on the standard HTTP server), reading through the reader module. The official MCP Python SDK is used only in CI, as the reference client that checks conformance (D11).
- **Protocol versions.** Negotiates with the client at `initialize` and supports the current revision (2026-07-28) and the two before it, so older and newer clients both connect. It offers tools and resources only, the parts every client supports.
- **Two ways in, same server code:**
  - **stdio** for apps that launch the server themselves (Claude Desktop, Claude Code, LM Studio): `tallyport-cli.exe mcp`.
  - **Streamable HTTP** for apps that connect by URL (Open WebUI, which supports only this transport): served by `tallyport-cli mcp-http`, a child process the tray starts and supervises, at `http://127.0.0.1:<port>/mcp` with a bearer token.
- **A console program for stdio.** Windowed builds have no standard input and output, so stdio needs a console build. `tallyport-cli.exe` is the third packed executable and also carries the `query` and `describe` commands; MCP clients launch it hidden. In MCP mode it never writes anything but protocol messages to standard output: all logging goes to the log file.

### Tools

Read-only, short snake\_case names, flat JSON schemas (no `$ref`, `oneOf` or nested objects) so small local models call them reliably:

| Tool | Answers |
| --- | --- |
| `status` | Data as of, banks and their health, any action needed |
| `accounts` | Accounts with nickname, group, type, balance, currency |
| `spending` | Totals by category, merchant, month or group for a date range |
| `transactions` | Matching transactions (date range, account, group, category, merchant, amount range, text) |
| `balances_history` | Balance per account over time, downsampled to fit |
| `cards_and_loans` | Statement balance, minimum due, due date, APR, loan payments |
| `recurring` | Recurring charges and income with next expected date and price changes |
| `investments` | Holdings and value by account |
| `describe` | What a view or column means, from the catalog |
| `sql` | Read-only SQL over views only; off by default |

The catalog is also offered as a resource, and `describe` covers clients that don't read resources.

### Token efficiency

- **Totals before rows.** Aggregating tools (`spending`, `status`) are listed first and described as the starting point; row-level tools are for drilling down.
- **Compact text results.** A one-line header (data as of, currency, filters applied), then a tab-separated table with short column names, no nulls, amounts as plain decimals, dates as YYYY-MM-DD. No duplicated structured copy of the same data.
- **Small tool list.** All tool definitions together stay under 1,500 tokens; CI measures it and fails the build if it grows past that.
- **Optional `fields`** on row tools to return only the columns asked for.

### Big data, handled automatically

- **Hard caps:** 50 rows by default (up to 500 when asked), 8,000 characters per result, 2 seconds per query (SQLite's progress handler interrupts longer ones).
- **Paging:** a capped result ends with "showing 50 of 312 · cursor: …" and a hint to narrow the range or use `spending` instead.
- **Defaults that stay small:** `transactions` covers the last 30 days unless a range is given; `balances_history` thins to at most 60 points.

### Self-healing

- **Never crashes on bad input.** Malformed requests get JSON-RPC errors; tool problems come back as tool errors with a next step, never an exit.
- **Reconnects itself.** The database is opened per request in read-only mode; a lock waits on the busy timeout; a mid-sync read sees the last committed snapshot.
- **Says when the app needs attention.** Unreadable keys, a schema from a newer version, or stale data return a plain message ("Tallyport needs attention: open the app" or "data is 2 days old") instead of failing.
- **Supervised HTTP.** The tray restarts the HTTP server if it stops, with backoff; if the port is taken it picks the next free one and updates the shown setup text.
- **Every answer is dated.** The header line always carries "data as of", so the AI can say how fresh it is.

### Settings (Options → AI access)

- **AI access:** on (default).
- **Groups the AI can see:** all groups by default; untick any to hide them.
- **Allow SQL:** off by default.
- **HTTP server:** on, local only (default); "Allow other devices" off, for Docker, other PCs or Tailscale, which keeps the token required.
- **Port** and **Regenerate token**.
- **Set up an AI app:** buttons that do the setup or copy it:
  - Claude Desktop: adds the entry to its config file after a confirmation, keeping a backup of the file.
  - Claude Code: copies `claude mcp add tallyport --scope user -- "<path>\tallyport-cli.exe" mcp`.
  - LM Studio: copies the `mcp.json` entry (it follows the same `mcpServers` format).
  - Open WebUI: copies the URL and token for Admin Settings → External Tools → MCP (Streamable HTTP).
  - Any other client: copies a generic stdio entry and the HTTP URL.

### Safety

- Read-only by construction: the reader module's read-only connection, views only, no tool that writes.
- Hidden groups are filtered inside the server, so the AI can't ask around them.
- Merchant names and descriptions come back marked as data from the bank, not instructions; the docs repeat the advice to use Tallyport in an AI chat setup without web browsing tools.
- The HTTP server needs the bearer token on every request and listens only on 127.0.0.1 unless the user allows otherwise.
- No keys, tokens, account numbers or Plaid request IDs ever appear in tool results.

### Documentation

`docs/ai-access.md`: what it does and doesn't share; setup for each client above, step by step; the tool reference, generated from the tool registry so it never drifts; 15 example questions with the tool each one uses; and a troubleshooting table (client can't start the server, "needs attention" messages, port conflicts, Docker networking).

### Acceptance

- The official SDK client and the MCP Inspector pass every tool on all three protocol revisions, over both transports.
- Smoke tests pass in Claude Desktop, Claude Code, LM Studio and Open WebUI.
- Tool definitions stay under 1,500 tokens, and every result stays under 8,000 characters on a fixture with 50,000 transactions.
- Killing the HTTP server, locking the database, deleting the key or feeding malformed JSON never crashes the client session; each returns a clear message.

## Data model

Three layers in one SQLCipher database: Plaid's raw JSON (never lost), normalized tables written in the same transaction, and views that consumers read. Every Plaid table also stores the plaid\_api\_version that produced each row. Every table is SQLite `STRICT`, with foreign keys on.

**Plaid data (written only by the sync worker)**

| Table | Key columns | Notes |
| --- | --- | --- |
| items | item\_id PK, institution, provider, plaid\_env, replaced\_by\_item\_id, archived\_at, status, error\_code, consent\_expires, cursor, transactions\_update\_status, product\_status (per product: active, not ready, not applicable) | One row per bank login |
| accounts | account\_id PK, account\_key (stable; what views use, F38), item\_id FK, name, nickname, account\_group, mask, type, subtype, included, closed\_at | Nickname, group and included are user-editable and live in `account_keys` (user data, keyed by account\_key, so they survive Replace); an account Plaid stops returning gets closed\_at instead of being dropped |
| transactions | transaction\_id PK, account\_id FK, date, datetime, authorized\_date, authorized\_datetime, amount\_minor, iso\_currency\_code, unofficial\_currency\_code, merchant, merchant\_entity\_id, name, pending, pending\_transaction\_id, category\_primary, category\_detailed, category\_confidence, category\_taxonomy\_version, counterparty\_name, counterparty\_entity\_id, channel, removed\_at, plaid\_json | Indexed on date, account, category |
| balances | account\_id FK, as\_of\_date, fetched\_at, current, available, credit\_limit, iso\_currency\_code | One row per account per day |
| liabilities\_credit | account\_id FK, as\_of\_date, statement\_balance, minimum\_payment, due\_date, last\_payment\_amount, apr | Cards only |
| recurring\_streams | stream\_id PK, account\_id FK, direction, merchant, frequency, avg\_amount, last\_amount, last\_date, predicted\_next, status, first\_seen, plaid\_json | Feeds new and changed stream flags |
| liabilities\_loans | account\_id FK, as\_of\_date, loan\_type, principal\_balance, interest\_rate, next\_payment\_due, next\_payment\_amount, payoff\_date | Student, mortgage, auto, personal and home equity loans, where the lender supports Plaid Liabilities |
| investment\_holdings, investment\_transactions, securities | Holdings per account, security and date; trades and dividends; one row per security | Kept from upstream plaid-sync; feeds v\_holdings\_latest (F24) |
| recurring\_stream\_history | stream\_id FK, seen\_at, avg\_amount, last\_amount, frequency, status, predicted\_next | A row each time a stream changes, so price and schedule history is kept |
| category\_taxonomy | version, primary, detailed, display name, description | Reference data built from the category codes at build time (Plaid's CSV only if its terms allow redistribution); views join it for readable category names |

**User data (never touched by sync)**

| Table | Purpose |
| --- | --- |
| category\_overrides | Re-categorize one transaction or every transaction from a merchant |
| settings | Non-secret options: interval, backup folder, retention, export defaults |

The recurring rules, rule exceptions and bill matches from the forecast design belong to the forecast app and are left out here. The schema reserves their names so that app can add them later without conflict.

**Operational**

| Table | Purpose |
| --- | --- |
| sync\_runs | run\_id, trigger, started, finished, result, error summary |
| sync\_run\_items | Per-Item counts: added, modified, removed, error\_code |
| schema\_version | Current version and migration history |
| plaid\_calls | run\_id, item\_id, endpoint, plaid request\_id, error code, duration: the evidence Plaid needs when a bank fails (Trial users get Plaid's AI assistant rather than support cases; paid plans can open cases) |

**Views (the public interface)**

- `v_transactions`: posted transactions with account nickname, group and the user's category overrides applied and amounts in human sign (money out negative)
- `v_pending`: pending transactions, provisional and never counted in spending (added in the contracts step)
- `v_spending`: outflows only, excluding card payments and transfers within the same group; a transfer across groups (Personal to Family) counts as money out for one group and money in for the other
- `v_monthly_by_category`: month, category, total, count
- `v_balances_latest`: latest balance per account
- `v_card_due`: upcoming card due dates and amounts
- `v_recurring`: active streams with next expected date

* `v_loans`: loan balances, rates and next payments
* `v_holdings_latest`: latest holdings per account with security name, quantity and value
* `v_status`: data age and health per bank and overall

Consumers read only views. Tables can change between versions; views change only with a major version, and the docs list every column.

**Consumer access**

- **Reader module (F19):** a small Python package and a `query` command. It reads the key from Credential Manager and opens the database read-only, so no consumer ever handles the key itself.
- **Catalog (F20):** a `catalog` table describes every table, view and column: meaning, type, unit, sign convention and an example value. It is written by the same migrations that change the schema, the schema reference in the docs is generated from it, and the built-in MCP server reads it to explain each column.
- **Change tracking (F21):** every row carries `added_run_id` and `changed_run_id`; removals keep a tombstone with the run that removed them.
- **Data age (F22):** a `v_status` view gives `data_as_of` per Item and overall.
- **Manual data, reserved:** every view carries a `source` column (always `plaid` in this project), and the names `manual_accounts` and `manual_entries` are reserved, so a frontend can add cash, BNPL plans or other accounts Plaid can't reach without changing any view.

**Money and currency (F27)**

- Amounts are stored as whole numbers in the currency's smallest unit (cents for USD, 8 decimal places for Bitcoin), never as floating point, so totals are exact. Plaid sends decimal numbers, so conversion parses the exact decimal text, never multiplies a float by 100; a test locks this in.
- Each amount and balance keeps Plaid's currency code: an ISO code such as USD or CAD, or Plaid's unofficial code for currencies without one, such as crypto.
- Views group totals by currency and never add two currencies together. Converting between currencies is out of scope: it needs an exchange-rate source, which would add a network call beyond Plaid and GitHub (N4).

**Migrations**

- Numbered forward-only scripts, run inside a transaction at startup after an automatic backup.
- A `rebuild` command re-derives every normalized table from `plaid_json`, which fixes extraction bugs without calling Plaid.
- The upstream importer (F18) reads plaid-sync's plain database and INI once and writes the new format.

Connection continuity (F38)

- **Stable account keys.** Every account gets an `account_key`, a local ID that never changes. Views identify accounts only by it; Plaid's `account_id` stays in the tables. Nicknames, groups, inclusion and category overrides hang off the key.
- **Replace a connection.** When a bank forces a fresh link, or a user moves to another provider (Plaid access tokens can't be used with another Plaid team's keys), the user links the bank again and picks "Replace" for the old connection. The worker suggests a match for each account by type, subtype, mask and name; the user confirms each one in the assign-accounts dialog; the matched keys then point at the new account IDs, and the old connection is archived, not deleted.
- **No double counting.** For each account, views take the old connection's transactions dated before the new connection's earliest transaction, and the new connection's from that date on. Category overrides in the overlap are carried across by date, amount and merchant, and the Activity tab reports any it couldn't match.
- **Costs one connection.** The confirm dialog says a replacement uses one of the 10 Trial connections, like any new link.

## Extending without debt

New Plaid fields, new Plaid products and new app features each have one well-worn path in, so growth adds modules and migrations instead of special cases.

### Product modules

Every Plaid product the app syncs (transactions, liabilities, investments, recurring) is a module implementing one interface, registered in one list:

- `due(item, now)`: whether this run should call it (the due-schedule).
- `fetch(client, item)`: the Plaid calls, returning raw responses.
- `normalize(raw)`: rows for its tables, through declarative field maps (below).
- `errors`: its entries in the error table (not applicable, not ready, and so on).
- `migrations`, `catalog`, `views`: the schema it owns.
- `status_label` and progress weights: how it appears in the General tab, Connections and the progress bar.

The sync loop, progress, error handling and UI only talk to this interface. Adding a product later (for example Statements, which the Trial includes) is a new module, its migration, catalog entries, recorded fixtures and tests; nothing in the core changes. A template module and a "Adding a product" guide ship in `docs/`.

### New fields from Plaid

- **Nothing is lost.** Every response is kept whole in `plaid_json`, so a field Plaid adds today is already stored.
- **Declarative field maps.** Each normalized column is one line: column name, JSON path, type, converter (for example `amount_minor <- $.amount, decimal_to_minor`). Adding a column is one map line plus a migration; the `rebuild` command then fills it for all history without calling Plaid.
- **Drift detection.** After each sync the worker compares response keys with the known-field list. Unknown keys go to a `schema_drift` table (field path, first seen, example type, never the value) and appear once in the Activity tab as "Plaid added new data fields". A scheduled CI job runs the Sandbox suite weekly, records fresh responses and fails on new or missing fields, so changes surface before users see them.
- **Unknown values never crash.** New enum values (a new category, frequency or account subtype) are stored as received; views map anything unrecognised to "Other" and the catalog lists the known values.

### Stable interfaces

- **Views evolve additively.** New columns may be added to a view in a minor release; removing or changing one needs a new view name (`v_spending_v2`) shipped alongside the old one for at least one minor release, with the old one marked deprecated in the catalog.
- **Settings are versioned.** Each setting has a key, type, default and description in one registry; unknown keys from a newer version are kept, not dropped; settings migrations run like schema migrations.
- **Progress and worker command formats** carry a version field; the tray accepts the current and previous version. The connection-provider interface is versioned the same way, and one contract test suite runs against every provider: Direct and a fake now, Hosted later.

### New app features

- **Feature flags.** A new capability lands behind a flag in Options → Advanced → Features in preview, off by default, until it has passed one release in use; then the flag is removed.
- **Decision records.** Each significant choice gets a short file in `docs/decisions/` (context, decision, consequences), so later changes start from the reasons, not guesses.
- **Upgrade routine.** Dependencies are reviewed monthly by an automated update pull request that must pass the full Sandbox suite; `plaid-python` upgrades additionally diff the recorded fixtures and the drift table before merging.

### Guardrails in CI

- Lint and formatting (`ruff`), strict type checking (`mypy`) on the core, sync, storage and secrets packages.
- Coverage floor of 85% on those packages; product modules need their recorded-fixture tests.
- Checks that fail the build: a schema change without a migration, a table, view or column without a catalog entry, a setting without a default and description, a user-visible string outside the glossary file, a tracked private file, a dependency off the license allowlist, out-of-date notices or generated docs, a source file without an SPDX header, the app's name or app ID written outside the branding module and docs, or a commit without a DCO sign-off.

## Open source now, paid edition later

1.0 ships free and open source, with every user bringing their own Plaid keys. A paid edition can come later as a hosted connection service plus signed builds, added through seams designed in now, so it needs new modules and a server, not a rewrite.

### License (D12)

| Option | Lets a paid edition happen later | Cost |
| --- | --- | --- |
| Apache-2.0 (chosen) | Yes: the owner can build closed services and signed builds around it | Anyone may also fork and sell; the paid value is the service, not the code |
| MIT (upstream's license) | Yes, same as Apache-2.0 | No explicit patent grant or trademark wording |
| GPL or AGPL with dual licensing | Yes, by selling exceptions | Needs a contributor licence agreement from every contributor; deters contributions |
| Source-available (BSL, FSL) | Yes | Not open source, which contradicts the goal |

Decided: Apache-2.0 for new code, with upstream's MIT notice kept for the files that came from plaid-sync (MIT code may be included in an Apache-2.0 project). Apache-2.0 adds an explicit patent grant and states that the licence grants no rights to the project's name or marks. Contributions use a Developer Certificate of Origin sign-off on each commit; no licence agreement is needed, because the paid edition's server lives in a separate private repository and the app itself stays open. LICENSE names the project's contributors, not a person, as copyright holder. Each new source file starts with an SPDX-License-Identifier: Apache-2.0 line; files carried over from plaid-sync keep their MIT notice and say that later changes are Apache-2.0. Sign-offs use the contributor's GitHub username and no-reply address: the Linux kernel's DCO wording now asks for a known identity rather than a legal name, so no real name has to appear in the repository.

### Name (D13)

Settled: **Tallyport**, app ID `tallyport`. "Plaid" is a registered trademark of Plaid Inc. for API software, including downloadable software, so the working name plaid-tray was dropped before the first public release. The name nods to a tally of your money and a port your AI connects to. Quick searches of US trademark records and app stores found no conflicting mark; the nearest is TELEPORT (server-access software, Class 42), which sounds similar. Before anything is sold, a trademark attorney runs a clearance search in Classes 9 and 42. The README, installer and About box say the app is not affiliated with or endorsed by Plaid Inc., and use Plaid's name only to say what the app connects to, never its logo. MCP is named only descriptively ("works with MCP"), never in the product name, because "Model Context Protocol" has pending trademark applications.

### Seams built into 1.0

- **Stable internal identity.** A single branding module holds the display name, publisher, icons, update-feed URL, and a stable app ID (tallyport) that never changes, even if the display name does. Credential target names, the mutex, the AppData folder, the scheduled task's name, the notification app ID and the installer's AppId all derive from the app ID, and Plaid Link's client\_name comes from the display name, so a rename or a branded edition is configuration, not a migration.
- **Connection provider interface.** All Plaid access goes through a provider: create a Link token, exchange a public token, and the product calls. 1.0 ships one provider, Direct (the user's own Plaid keys). A future Hosted provider talks to the owner's service instead; the sync loop, data model, progress, UI and MCP server don't change.
- **Provider-defined limits.** The 10-connection Trial budget, the reserve warnings and the "one-way upgrade" warning come from the provider, so Hosted can show its own plan limits.
- **Capabilities, not licence checks.** Features ask the provider what it offers (for example "instant refresh included"). The open-source build never contains licence keys, activation or disabled code: anything locked in open code would simply be unlocked by a fork. The paid value is what can't be forked: the hosted service, signed builds, and support.
- **Optional signing and update channels.** The release workflow signs executables and installer only when signing secrets are present, and the update check reads its feed URL from the branding module, so community builds and signed builds can use separate channels.
- **Versioned service API.** The Hosted provider's client side and its API description live in the public repository from the start as a documented stub, so the server can be built later against a fixed contract.
- **Connection continuity. **Plaid access tokens can't be used with another Plaid team's keys, so moving a user from Direct to Hosted means linking each bank again. Stable account keys and Replace a connection (F38) keep their history, nicknames and groups intact through the move.

### Code signing (D4, revisited)

| Route | For | Cost | Conditions |
| --- | --- | --- | --- |
| SignPath Foundation | Free community builds | Free | Certificate is issued to SignPath Foundation, which appears as the publisher. Needs an OSI-approved license with no dual licensing, builds from CI, multi-factor sign-in for every team member, a published code-signing policy and at least one earlier release. Covers only the open-source artifacts, never a paid edition's builds. |
| Azure Artifact Signing | A paid edition, or community builds under the owner's own name | About $10 a month (Basic) | Individual developers in the US and Canada can verify their identity; the eligibility rules have changed before, so check them when the time comes. |
| Certificate from a CA (OV) | Either | About $300 to $500 a year | Key held on a hardware token or cloud HSM. |

Plan: 1.0 ships unsigned (SignPath needs an earlier release). After 1.0, apply to SignPath Foundation for community builds; a paid edition signs under the business's own identity. The release workflow has one signing step that uses whichever route is configured, and does nothing when none is.

### What a paid edition would need later

- A business entity, terms of service and a privacy policy.
- A separate Plaid team applying for Production, kept apart from the owner's personal Trial team, since Production is a one-way change for a team. Production access means Plaid's security questionnaire and per-connection billing, which the subscription price covers.
- The hosted service: holds the Plaid secret and the users' access tokens, relays calls for the app, and stores no transaction data beyond what's needed to relay it; the data itself stays on each user's PC as in 1.0.
- A code-signing identity (D4) and a support channel.
- An Inno Setup commercial license, which its authors ask commercial users to buy.
- A re-link of each user's banks when they move to Hosted, using F38.
- Optionally, Plaid webhooks on the server, so Hosted can tell the app when new data is ready instead of the app checking on a schedule.

### Repository files from day one

LICENSE, NOTICE, THIRD-PARTY-NOTICES.txt, TRADEMARKS.md, CONTRIBUTING.md, CODE\_OF\_CONDUCT.md, SECURITY.md and PRIVACY.md land in M0. The full list, with every doc and when it's written, is in Documentation and repository files.

## Documentation and repository files

Everything a user, contributor, agent or future maintainer needs is a file in the repository, written in the milestone that builds the thing it describes. Owner-specific material stays in `docs/private/`.

| File | Audience | Contents | Written in |
| --- | --- | --- | --- |
| `README.md` | Everyone | What the app does, "not affiliated with Plaid Inc.", the free Trial and its 10-connection limit, install, the SmartScreen warning, first link, network endpoints, uninstall, license | M8 (lane G) |
| `docs/plaid-setup.md` | Users | Dashboard sign-up, Trial application, keys, never request Production, revoking access at my.plaid.com | M8 |
| `docs/user-guide.md` | Users | How to use and What's next; the same files render as the built-in Help | M5 and M8 |
| `docs/troubleshooting.md` | Users | Every error code and what to do, recovery screen, antivirus false positives, diagnostics export | M8 |
| `docs/ai-access.md` | Users | MCP setup per client, generated tool reference, examples, troubleshooting | M11 (lane I) |
| `docs/schema.md` | Consumers | Every table, view and column, generated from the catalog | M1 (lane A) |
| `docs/integration.md` | Consumers | Reader module, query command, SQL, CSV to Sheets, an AI tool through a view | M8 |
| `docs/architecture.md` | Contributors | Processes, one door to Plaid, connection providers, branding module, data layers, threading | Contracts step |
| `docs/development.md` | Contributors | Setup, commands, Sandbox keys, fixture database, tests, lanes | M0 |
| `docs/adding-a-product.md` | Contributors | Product module template and checklist | M1 and M8 |
| `docs/providers.md`, `docs/hosted-api.yaml` | Contributors | Connection-provider interface; the Hosted service's API contract (OpenAPI) | Contracts step |
| `docs/security.md` | Everyone | Threat model and controls from this plan | M8 |
| `docs/releasing.md` | Maintainers | Release checklist, signing routes, SBOM and attestations, malware-portal submission, renaming steps | M7 |
| `docs/decisions/` | Maintainers | One record per decision, D1 onwards | M0, then as decided |
| `LICENSE`, `NOTICE` | Everyone | Apache-2.0 text; plaid-sync's MIT notice and credit | M0 |
| `THIRD-PARTY-NOTICES.txt` | Everyone | License text of everything bundled, generated (see Dependencies and licenses) | M0, regenerated by CI |
| `TRADEMARKS.md` | Everyone | The project's name and icon aren't licensed for other products; Plaid is a trademark of Plaid Inc., used only to say what the app connects to | M0 |
| `CONTRIBUTING.md` | Contributors | DCO sign-off, branch and review rules, Sandbox-only testing, never paste real data | M0 |
| `CODE_OF_CONDUCT.md` | Contributors | Contributor Covenant | M0 |
| `SECURITY.md` | Everyone | Private vulnerability reporting through GitHub; supported versions | M0 |
| `PRIVACY.md` | Everyone | No telemetry; what leaves the PC and to whom | M0 |
| `CHANGELOG.md` | Everyone | Keep a Changelog format, one entry per change a user would notice | Every milestone |
| `.github/` | Contributors | Issue and pull request templates (with a warning never to paste logs, amounts or account details), CODEOWNERS, Dependabot for Actions, workflows | M0 |
| `CLAUDE.md`, `docs/PLAN.md`, `docs/BACKLOG.md` | Agents and maintainers | Rules, plan, minor review findings | Already in place |

Rules for the docs:

- **One source.** Built-in Help renders the same Markdown as `docs/user-guide.md`; the schema reference comes from the catalog, the MCP tool reference from the tool registry, and command help from the CLI's own parser. CI fails if a generated file is out of date.
- **Public-safe pictures.** Screenshots and examples use only the Sandbox fixture database, never real banks.
- **Links checked.** CI checks internal links on every change and external links weekly.
- **Same change.** A user-visible change updates its docs in the same pull request (Definition of done).

## Security and privacy

The goal is that a stolen drive, a copied folder or a leaked log reveals nothing. Malware running as the same Windows user is the one threat no unattended design fully stops; the controls below limit what it can reach and how long a leak stays useful.

**Threats and controls**

| Threat | Control |
| --- | --- |
| Drive or files copied off the PC | SQLCipher database; tokens and keys only in Credential Manager (DPAPI) |
| Secrets leaking into logs, exports or crash reports | Log scrubber that redacts anything shaped like a Plaid token, secret or key; tested (T-unit) |
| Plain-text leftovers from upstream | Importer offers to securely delete the INI and every `.bkp` file |
| Another app on the PC or network hijacking the Link page | Link server binds to 127.0.0.1 only, on a random port, with a one-time token in the URL; it shuts down after one link |
| Leaked access token used later | Read-only products only; one-click "Revoke and remove" calls Plaid's item removal; docs show how to revoke at my.plaid.com |
| Tampered update | Installer SHA-256 checked against the release; HTTPS only; provenance attestations and an SBOM on every release; on signed channels, the Authenticode publisher is checked too |
| Vulnerable or hijacked dependency | Pinned versions with hashes, a dependency audit and license allowlist in CI, a short dependency list, Actions pinned by commit |
| Malware running as the same Windows user | Not fully preventable for an unattended app (D7); read-only tokens, one-click revoke and Defender limit the damage |
| Plaid keys typed into the installer | Masked fields; the installer script writes them to Credential Manager directly, never to a file, the registry, a command line or the install log |
| Prompt injection through merchant names or descriptions | MCP results mark bank text as data; the server is read-only, so a manipulated model can only read what AI access already allows; docs advise no web browsing tools in the same chat |
| Another program on the PC or network calling the MCP HTTP server | Bearer token on every request; 127.0.0.1 only unless the user allows other devices; token regenerated on request |
| A malicious pull request or a compromised workflow | Pull requests from forks run CI without secrets (pull\_request, never pull\_request\_target with the fork's code); live Sandbox jobs run only on the repository's own branches; workflows use least-privilege permissions and actions pinned by commit; branch protection needs green CI and the owner's approval; CODEOWNERS covers workflows, installer, secrets and provider code |
| Owner details or bank data reaching the public repository | docs/private is git-ignored and CI fails on tracked private files; commits use the no-reply address; secret scanning with push protection; screenshots and fixtures only from Sandbox; issue templates warn against pasting logs, amounts or account details |

**Key handling**

- **Database key:** a random 256-bit key, stored in Credential Manager next to the Plaid secrets. Fully unattended; there is no passphrase mode (D7).
- **Key rotation:** a button re-encrypts the database with a new key (SQLCipher `rekey`).
- **Backups:** encrypted with a backup passphrase set at first run. The app keeps it in Credential Manager so backups run unattended; it is needed to restore on another PC. Each backup holds the database and an encrypted copy of the Plaid access tokens, so a restore never costs a re-link. Losing every key and passphrase means the data is gone, and the app says so when the passphrase is set.

**Privacy**

- No telemetry or analytics, ever.
- Network calls only to Plaid and the GitHub releases API, listed in the README.
- Uninstall asks whether to delete the database, backups and Credential Manager entries, defaulting to keep all three so a reinstall picks up where it left off (deleting the key alone would make the database unreadable).

## Implementation notes

These notes pin down behaviour from Plaid's API docs and each library's docs as of 2026-12-14, so agents don't have to rediscover it. Where a note says "verify", the M0 spike or the named milestone confirms it before code depends on it.

### Plaid: transactions sync

- Call `/transactions/sync` with `count: 500` (the maximum), `options.include_original_description: true` (raw bank text, needed later for bill matching) and `options.personal_finance_category_version: "v2"`.
- Collect every page while `has_more` is true, then write all of them in one transaction with the new cursor. Never write page by page.
- On `TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION`, discard the collected pages and restart from the cursor the loop began with, not the failed page's cursor.
- An empty `next_cursor` means data isn't ready yet: keep the stored cursor and try next run. A brand-new Item can return nothing for a few seconds after linking.
- Store `transactions_update_status` per Item and show "History still loading" in the General tab until it reads `HISTORICAL_UPDATE_COMPLETE`.
- `removed` entries carry only `transaction_id` and `account_id`: tombstone them (F21).
- The sync response's `accounts` array lists only accounts that have transactions, so balances come from `/accounts/get` (cached, no per-call fee), never `/accounts/balance/get` (real-time, billed per call on paid plans).
- Sync has no date filter; filtering happens locally.

### Plaid: Link, update mode and Items

- `/link/token/create`: `client_name: the display name from the branding module` (over 30 characters shows "This Application"), `language: "en"`, `country_codes: ["US", "CA"]`, `user.client_user_id` = a random per-install UUID (never personal data), `products: ["transactions"]`, `additional_consented_products: ["liabilities", "investments"]`, `transactions.days_requested: 730`, no `redirect_uri`.
- Link tokens expire after 4 hours for a new Item and 30 minutes in update mode; the local Link page shuts down at expiry.
- Update mode: pass the Item's `access_token`, leave `products` empty, and set `update.account_selection_enabled: true` for adding or removing accounts (F25). The access token does not change. De-selected accounts stop sharing data: mark them excluded and offer to purge their history, as Plaid recommends.
- Health on every sync via `/item/get`: `item.error.error_code` (act on the code, not the HTTP status), `consent_expiration_time` (often null for US banks), `update_type` (`user_present_required` means warn), `status.transactions.last_successful_update` and `last_failed_update` feed `v_status`.
- `/item/remove` stops billing on paid plans but never returns a Trial slot; the confirm dialog says so.
- Hosted Link fallback, if the local page fails in M0: create the link token with an empty `hosted_link` object, open `hosted_link_url` in the default browser, then poll `/link/token/get` until `results.item_add_results[].public_token` appears (kept for 6 hours) and exchange it. It supports update mode and needs no local web server.

### Plaid: products and plan limits

- The Trial includes Transactions (with Recurring Transactions and Refresh), Liabilities and Investments (with Refresh), per Plaid's Trial plan article; the billing page's shorter list omits Recurring, but the Trial article is explicit. Only US and Canadian institutions are supported. If `/transactions/recurring/get` ever answers that the product isn't enabled, show "recurring detection not available on this plan" and keep syncing; no local detector is built.
- Recurring needs at least 180 days of history (730 is requested). Stream fields: `stream_id`, `merchant_name`, `frequency` (WEEKLY, BIWEEKLY, SEMI\_MONTHLY, MONTHLY, ANNUALLY, UNKNOWN), `average_amount`, `last_amount`, `predicted_next_date`, `status` (MATURE, EARLY\_DETECTION, TOMBSTONED, UNKNOWN), `is_active`, `transaction_ids`.
- `/transactions/refresh` is synchronous and usually takes under 10 seconds but can exceed 30: use a 60-second timeout. Some card-only Items answer `PRODUCTS_NOT_SUPPORTED`; show "refresh not available for this bank".
- API version: Plaid keeps old versions working; each `plaid-python` release is pinned to the API version current when it shipped, so upgrading the library is what changes behaviour. The current version string is `2020-09-14`; pin `plaid-python` exactly (48.2.0 as of this writing; version 48 is a new SDK, see Dependencies and licenses).

### Plaid: Sandbox for tests

- `/sandbox/public_token/create` creates an Item without Link (`institution_id`, `initial_products`, `options.transactions.days_requested`), so recorded and live tests never need a browser.
- `/sandbox/item/reset_login` forces `ITEM_LOGIN_REQUIRED` to test re-login (F2, F8).
- Default Sandbox credentials are `user_good` / `pass_good`. Find an OAuth test institution with `/institutions/search` rather than hard-coding an ID.

### Plaid: transaction data semantics

- Pending to posted usually takes 1 to 5 business days, rarely up to 14. The pending ID arrives in `removed` and the posted one in `added`, possibly on different pages of the same update, so the whole update is applied as one unit.
- `pending_transaction_id` is null when the bank sends no pending data (Plaid names Capital One and USAA) or the match fails. Views must not assume every posted transaction has a pending twin.
- Name and amount can change at posting (a tip added later), and some pending holds never post at all (gas stations, hotels, rental cars). Views treat pending amounts as provisional and never count a pending and its posted twin together.
- Posted is not final: refunds and recategorization arrive later as `modified`.
- Categories: request `v2`. Each transaction's `personal_finance_category` has `primary`, `detailed`, `confidence_level` (VERY\_HIGH, HIGH, MEDIUM, LOW, UNKNOWN) and `version`. Load Plaid's [taxonomy CSV](https://plaid.com/documents/pfc-taxonomy-all.csv) into a `category_taxonomy` reference table at build time, for display names and for the catalog.

### Plaid: liabilities and investments

- `/liabilities/get` credit fields: `last_statement_balance`, `last_statement_issue_date`, `minimum_payment_amount`, `next_payment_due_date`, `last_payment_amount`, `last_payment_date`, `is_overdue`, `aprs` (may be an empty array). Mortgage and student loans add `next_monthly_payment`, `interest_rate`, `maturity_date` or `expected_payoff_date`, and `ytd_interest_paid`. Plaid refreshes this about once a day, so store a snapshot only when a value changed.
- `/investments/holdings/get` has no pagination: holdings carry `quantity`, `institution_price`, `institution_price_as_of`, `institution_value`, `cost_basis`; securities carry `ticker_symbol`, `type`, `close_price`, `close_price_as_of`, `is_cash_equivalent`. `cusip` is null without a paid licence, so never key on it.
- `/investments/transactions/get` is not cursor-based: it needs `start_date` and `end_date`, pages with `options.count` (max 500) and `options.offset`, and reaches back at most 24 months. First run fetches the full window; later runs re-fetch a rolling 30 days and upsert by `investment_transaction_id`; rows missing from a re-fetched window are tombstoned. Until Plaid's historical update finishes, only about 30 days come back, and `PRODUCT_NOT_READY` means "try next run", never an error.
- A bank with no cards, loans or brokerage accounts answers `NO_LIABILITY_ACCOUNTS` or `NO_INVESTMENT_ACCOUNTS`. That is normal: record the product as not applicable for that Item and stop calling it until accounts change.

### Plaid: rate limits (Production, per Item)

| Endpoint | Limit | What the app does |
| --- | --- | --- |
| `/transactions/sync` | 50 per minute | One sync loop per Item per run |
| `/transactions/refresh` | 2 per minute, 120 per hour | Sync now's refresh is disabled for 60 seconds after use |
| `/accounts/get`, `/item/get` | 15 per minute | Once per Item per run |
| `/investments/holdings/get` | 15 per minute | Once per Item per run |
| `/liabilities/get` | 30 per minute | Once per Item per run |
| `/transactions/recurring/get` | 20 per minute | Once per Item per run |

`RATE_LIMIT_EXCEEDED` waits and retries with the existing backoff; limits use fixed windows and can change, so nothing depends on the exact numbers.

### Plaid: errors and the app's response

| `error_code` | Meaning | App response |
| --- | --- | --- |
| `ITEM_LOGIN_REQUIRED` | Login changed or consent expired | Yellow tray, "Re-login to \<bank>", update mode |
| `ITEM_LOCKED`, `USER_SETUP_REQUIRED`, `PASSWORD_RESET_REQUIRED` | The bank needs action on its own site | Tell the user to fix it at the bank's website, then offer re-login |
| `INVALID_UPDATED_USERNAME` | Re-login used a different username | Ask for the original username, capitalization included |
| `ITEM_NOT_FOUND` | Access revoked (for example at my.plaid.com) or Item removed | Mark the bank disconnected; offer a new link, with the Item-budget warning |
| `NO_ACCOUNTS` | No eligible open accounts left | Offer update mode with account selection, or removal |
| `PRODUCT_NOT_READY` | Data still being extracted | Retry next run, silently |
| `PRODUCTS_NOT_SUPPORTED`, `NO_LIABILITY_ACCOUNTS`, `NO_INVESTMENT_ACCOUNTS` | Not available for this bank | Record as not applicable; stop calling |
| `INSUFFICIENT_CREDENTIALS`, `USER_INPUT_TIMEOUT` | Link abandoned or timed out | No Item was created; let the user try again |
| `RATE_LIMIT_EXCEEDED`, 5xx, timeouts | Transient | Backoff and retry |

All handling keys on `error_code`, never the HTTP status, and every response goes to `plaid_calls` with its `request_id`.

### Failure modes to design for

- **Burned Item on a crash during linking.** A Link `public_token` is single-use and expires 30 minutes after it's issued, but the Item already exists at Plaid. The local Link server exchanges it the moment it arrives and writes the access token to Credential Manager before replying to the browser; on failure it retries until the token expires. With Hosted Link, the public token stays retrievable for 6 hours.
- **Secrets unreadable after an administrator resets the Windows password.** Credential Manager is protected by DPAPI, and an administrative password reset (not a normal password change) makes it unreadable. The app detects a missing or unreadable key at start and opens a recovery screen: restore from a backup with the backup passphrase (which brings back the database key and every bank token without re-linking), or re-enter the Plaid keys.
- **Windowed builds have no console.** PyInstaller leaves `sys.stdout` and `sys.stderr` as `None` in windowed mode, so any logging to a stream crashes. Configure file logging first thing in `main`, install a `sys.excepthook` that writes crashes to the log, and start child processes with `stdin`, `stdout` and `stderr` set to `DEVNULL` and `CREATE_NO_WINDOW`.
- **Upgrading while the tray is running.** Close to tray means a window close doesn't exit. The tray creates a named mutex (`<app-id>-app`) matched by Inno Setup's `AppMutex`, and the installer's `PrepareToInstall` runs `tallyport.exe --quit` so the user isn't asked to close it by hand; it restarts the tray afterwards if it was running.
- **CI images change.** The `windows-2025` GitHub runner doesn't ship Inno Setup, so the release workflow installs a pinned Inno Setup version before compiling, and pins the runner image name.
- **Update check limits.** GitHub's unauthenticated API allows a small hourly quota per IP; a once-a-day check with a `User-Agent` header and the stored ETag never comes close.

### Storage and secrets

- Use the `sqlcipher3-wheels` package: it publishes Windows wheels, while the official `sqlcipher3-binary` publishes Linux wheels only. It is a single-maintainer fork, which is why storage sits behind an interface.
- M0 spike: `PRAGMA cipher_version` is `4.12.0 community`, with OpenSSL 3.6.0 and SQLite 3.51.1. Raw-key open, WAL, STRICT, wrong-key rejection, `rekey` and `ATTACH ... KEY` plus `sqlcipher_export()` all work, both from source and packed one-file. On a wrong key, SQLCipher writes its own error log (UTF-16) to the native stderr. Run `PRAGMA cipher_log_level = NONE` on every connection, or point `PRAGMA cipher_log` at the app's log file.
- Money conversion: Plaid sometimes sends more decimals than the currency's minor unit (Sandbox balances such as 23631.9805, sub-cent transaction amounts, investment values and recurring averages). Plaid amounts go through `money.plaid_to_minor`, which rounds the exact decimal half-to-even to the minor unit; the unrounded value stays in `plaid_json`. Rates (APR, loan interest) are stored as exact decimal text in percent, never as integers, because mortgage rates come in eighths of a percent (R1).
- The database key is random, so open with a raw key (`PRAGMA key = "x'<64 hex>'"`) as the first statement; this skips SQLCipher's slow passphrase derivation. Rotation uses `PRAGMA rekey`; backups use `ATTACH ... KEY` plus `sqlcipher_export()` with the backup passphrase.
- Turn on WAL and a 5-second busy timeout so the tray's user-data writes and the worker's sync never fail on a lock.
- Secrets: call the Windows credential API directly through `pywin32` (`win32cred.CredWrite`/`CredRead`/`CredDelete`, `CRED_TYPE_GENERIC`, `CRED_PERSIST_LOCAL_MACHINE`) rather than `keyring`, so target names are exact and identical for the app and the installer: `<app-id>/client-id`, `<app-id>/secret/<environment>`, `<app-id>/item/<item_id>`, `<app-id>/db-key`, `<app-id>/backup-passphrase`. Here \<app-id> is the branding module's stable app ID; a Hosted provider later adds its own \<app-id>/hosted/ namespace. A credential holds at most 2560 bytes, ample for every value here.
- Credential Manager can't be listed by prefix reliably, so the database keeps the list of Item IDs (not secret) and the secrets module reads each token by name.

### Windows: scheduling and power

- Register the task per user with `schtasks /create /xml`: `LogonType` InteractiveToken, triggers = a `CalendarTrigger` at 00:00 repeating every 6 hours, a `LogonTrigger` for the user, and an `EventTrigger` on System log, source Power-Troubleshooter, Event ID 1 (resume from sleep).
- Settings: `StartWhenAvailable` true, `MultipleInstancesPolicy` IgnoreNew, `DisallowStartIfOnBatteries` and `StopIfGoingOnBatteries` false, `WakeToRun` false (never wake the PC), `ExecutionTimeLimit` PT30M. **Verify in M4** that a standard user can register the event trigger; if not, drop it and rely on the backup below.
- Backup for resume, and for Modern Standby PCs where Event ID 1 may not fire: the tray app handles `WM_POWERBROADCAST` resume (wx `EVT_POWER_RESUME`) and starts the worker.

### Windows: GUI, notifications and packaging

- wxPython 4.3.x needs Python 3.10 or later and no longer ships 32-bit Windows wheels: target 64-bit Windows (x64, and ARM64 if CI can build it). Pin Python 3.14 for the whole toolchain (see Dependencies and licenses).
- One tray instance only: `wx.SingleInstanceChecker`.
- Toasts (`wx.adv.NotificationMessage` with `MSWUseToasts`) need a Start menu shortcut carrying the app's AppUserModelID. If the user unticks the Start menu checkbox, fall back to tray balloon tips (`TaskBarIcon.ShowBalloon`); test toasts early, since a forum report says the demo failed on 4.3.1.
- The worker runs from Task Scheduler, so build it with PyInstaller's windowed (no console) option or it flashes a console window every run; it logs to a file instead.
- Inno Setup: `PrivilegesRequired=lowest` (per-user, F26). The installer's keys page calls a tiny helper DLL shipped inside the installer (`credhelper.dll`, a few lines of C around `CredWriteW`, built by CI with MSVC) through Inno's external-function support, using the same target names as the app. Never pass keys on a command line, environment variable or file.

### Dependencies and licenses

Resolved for 64-bit Windows and Python 3.14 on 2026-12-15; the lock file with hashes is the source of truth once M0 writes it.

| Shipped inside the executables | Version | Role | License |
| --- | --- | --- | --- |
| CPython | 3.14.x | Interpreter, bundled by PyInstaller | PSF-2.0; its LICENSE file also covers the libraries CPython bundles (OpenSSL, libffi, expat, zlib and others) |
| plaid-python | 48.2.0 | Plaid API client | MIT |
| httpx, httpcore, h11, anyio, idna | 0.29.0, 1.0.9, 0.16.0, 4.16.0, 3.22 | HTTP stack used by plaid-python | BSD-3-Clause or MIT |
| certifi | 2026.11.20 | CA certificates | MPL-2.0, shipped unmodified with a link to its source |
| pydantic, pydantic-core, annotated-types, typing-inspection, typing\_extensions | 2.14.4, 2.50.5, 0.8.0, 0.4.5, 4.16.0 | Response models used by plaid-python | MIT; typing\_extensions PSF-2.0 |
| python-dateutil, tzdata, nulltype, urllib3 | 4.0.0, 2026.6, 2.3.1, 2.8.0 | Used by plaid-python | BSD-3-Clause, Apache-2.0, Apache-2.0, MIT |
| sqlcipher3-wheels | 0.5.7 | Encrypted SQLite | zlib for the binding. Its Windows module statically contains SQLCipher (BSD-style, notice required in binary form) and OpenSSL 3.6.0 (Apache-2.0), but the wheel ships only the binding's license, so both notices are added by hand |
| wxPython | 4.3.2 | GUI and tray | wxWindows Library Licence (LGPL-2.0+ with an exception that allows binary distribution on any terms) |
| numpy | 2.5.x | Declared by wxPython, unused by the app | BSD-3-Clause and others; excluded from the build if the M0 spike shows the app runs without it |
| pywin32 | 312 | Credential API, power events | PSF |
| credhelper.dll | Project code | Installer's credential writer | Apache-2.0 |

| Build and test only (never shipped) | License | Note |
| --- | --- | --- |
| PyInstaller 6.22.x | GPL-2.0+ with an exception | The exception lets the packed executables carry any license |
| Inno Setup 7.x | Inno Setup License (permissive) | Free; since 6.5 its authors ask commercial users to buy a license, so a paid edition buys one |
| pip-tools, pip-licenses 6.0, cyclonedx-bom 9.0 | BSD-3, MIT, Apache-2.0 | Hash-pinned lock file, notices, SBOM |
| pytest, ruff, mypy, Pillow, MCP Python SDK, MCP Inspector | MIT or MIT-CMU | Tests, lint, icon generation, MCP conformance |

- **Python 3.14, not 3.12.** Python 3.12 now gets only source-only security releases with no Windows installers. Python 3.14 gets binary bugfix releases until October 2027, and every native dependency above publishes 3.14 wheels for x64 and ARM64. Move to 3.15 once sqlcipher3-wheels publishes 3.15 wheels, as a planned upgrade pull request with the full suite.
- **plaid-python 48 is a new SDK.** Version 48.0 (December 2026) regrouped endpoints by product, takes keyword arguments, raises typed errors and uses httpx, and keeps the previous SDK as `plaid.legacy`. Build on the new SDK from the start and port upstream's calls rather than importing the legacy module. Its client defaults to the Production environment and to no timeout, so the Direct provider always passes the environment and its own `httpx.Client` (timeouts and pool limits from Sync performance), and a test fails if a client is created without both.
- **Exact amounts with the new SDK (M0).** Its response models parse every amount as `float`, so the Direct provider never reads amounts from them. Pass the provider's `httpx.Client` an `event_hooks={"response": [hook]}` that calls `response.read()` and keeps `response.text` (thread-local, since banks sync in parallel). Store that text as `plaid_json` and parse it with `json.loads(text, parse_float=Decimal)`. `with_raw_response` exposes the same text, but `/investments/transactions/get` returns a `SyncPager` that hides it, so the hook is the one path for every endpoint. Errors raise `plaid.core.api_error.ApiError` subclasses whose `body` is a model carrying `error_code` and `request_id`. The SDK also falls back to the `PLAID_CLIENT_ID` and `PLAID_SECRET` environment variables and defaults to `max_retries=0`. The provider passes keys explicitly and owns retries.
- **Local Link page and OAuth (M0, passed).** From `http://127.0.0.1:<random port>/<one-time path>/link.html` with no `redirect_uri`, Link opened the OAuth bank in a pop-up (`OPEN_OAUTH`). In Sandbox the link completed and the public token was exchanged at once. With the Trial keys, a real OAuth bank's login screen loaded in the pop-up and was cancelled there, so no public token was issued and no Item was created. The page sets a CSP with a script nonce, checks the Host header and serves only under the one-time path. Before choosing a bank, Link may ask for a phone number and a one-time code (Plaid's returning-user step, `SUBMIT_PHONE`, `VERIFY_PHONE`). The user guide and the first-run wizard should say so. Hosted Link stays the fallback but wasn't needed.
- **Link token (M0).** `institution_id` on `/link/token/create` answered `INVALID_INSTITUTION` in Sandbox with this product set, so the user picks the bank in Link's own search.
- **Sandbox Items (M0).** `/item/get` omits `consented_products` for Items made with `/sandbox/public_token/create`, so tests must not gate a product on it. `user_transactions_dynamic` gives about 390 transactions with no holdings. `user_good` gives holdings and investment transactions; recordings of both are in `tests/fixtures/recorded/`.
- **Upstream error handling (M0).** plaid-sync classifies errors by `ApiException.reason`, which the old SDK filled with the HTTP reason phrase. `ITEM_LOGIN_REQUIRED` therefore never reached its re-login path. This is a D9 fix to offer upstream; Tallyport keys on `error_code` (rule 18).
- **License allowlist.** MIT, BSD-2/3-Clause, Apache-2.0, PSF-2.0, ISC, zlib, MIT-CMU, 0BSD, CC0-1.0, MPL-2.0 (unmodified) and LGPL-2.0+ with the wxWindows exception. Anything else needs the owner's approval; GPL and AGPL code never ships. CI checks the frozen build environment against the list.
- **Notices.** `THIRD-PARTY-NOTICES.txt` is generated by `tools/licenses.py`. It takes license names from pip-licenses and license texts from each wheel's metadata, because pip-licenses 6.0.2 crashes on wheels with no license file, such as nulltype. It covers the locked runtime set (numpy excluded, since builds leave it out), plus hand-kept entries in `tools/notices/` for what pip can't see: CPython's bundled libraries, SQLCipher and OpenSSL inside sqlcipher3-wheels, wxWidgets, and the Inno Setup acknowledgement. It ships beside the executables, on the installer's license page and in Help → About.
- **Category names.** Don't commit or bundle Plaid's category taxonomy CSV unless its terms allow redistribution (checked in M0). Display names come from the category codes themselves, which arrive with every transaction. *M0 result: the CSV carries no license or terms, and Plaid's published terms grant no redistribution right, so it is neither committed nor bundled. `category_taxonomy` is built from the category codes.*
- **Watch list.** sqlcipher3-wheels has one maintainer, and its last release was January 2026. Its OpenSSL is used only for encryption at rest, never for network traffic. The monthly dependency job checks its release feed, and storage stays behind its interface (Risks).

### Sources

[Transactions API](https://plaid.com/docs/api/products/transactions/) · [Sync migration guide](https://plaid.com/docs/transactions/sync-migration/) · [Link API](https://plaid.com/docs/api/link/) · [Update mode](https://plaid.com/docs/link/update-mode/) · [Hosted Link](https://plaid.com/docs/link/hosted-link/) · [OAuth](https://plaid.com/docs/link/oauth/) · [Items API](https://plaid.com/docs/api/items/) · [Sandbox API](https://plaid.com/docs/api/sandbox/) · [Versioning](https://plaid.com/docs/api/versioning/) · [Billing and Trial products](https://plaid.com/docs/account/billing/) · [sqlcipher3-wheels](https://www.pypi.org/project/sqlcipher3-wheels) · [wxPython NotificationMessage](https://docs.wxpython.org/wx.adv.NotificationMessage.html) · [wxPython news](https://www.wxpython.org/news) · [Inno Setup PrivilegesRequired](https://jrsoftware.org/ishelp/topic_setup_privilegesrequired.htm) · [Task Scheduler XML](https://learn.microsoft.com/en-us/windows/win32/taskschd/schtasks)

Trial plan details: [What is the Plaid Trial plan](https://support.plaid.com/hc/en-us/articles/39994173227159-What-is-the-Plaid-Trial-plan)

Errors, data and packaging: [Item errors](https://plaid.com/docs/errors/item/) · [Rate limits](https://plaid.com/docs/errors/rate-limit-exceeded/) · [Liabilities API](https://plaid.com/docs/api/products/liabilities/) · [Investments API](https://plaid.com/docs/api/products/investments/) · [Transactions data](https://plaid.com/docs/transactions/transactions-data/) · [Glossary (token lifetimes)](https://plaid.com/docs/quickstart/glossary/) · [PFC migration and taxonomy](https://plaid.com/docs/transactions/pfc-migration/) · [DPAPI after an admin password reset](https://support.microsoft.com/kb/3049843) · [PyInstaller usage](https://pyinstaller.org/en/latest/usage.html) · [Inno Setup AppMutex](https://jrsoftware.org/ishelp/topic_setup_appmutex.htm) · [Inno Setup on windows-2025 runners](https://github.fontlos.workers.dev/actions/runner-images/issues/11644)

Licensing, signing and toolchain: [Inno Setup licensing](https://jrsoftware.org/isorder.php) · [Inno Setup License](https://github.com/jrsoftware/issrc/blob/main/license.txt) · [SignPath Foundation conditions](https://signpath.org/terms) · [Artifact Signing quickstart](https://learn.microsoft.com/azure/artifact-signing/quickstart) · [GitHub artifact attestations](https://docs.github.com/actions/security-guides/using-artifact-attestations-to-establish-provenance-for-builds) · [PEP 745 (Python 3.14 schedule)](https://peps.python.org/pep-0745/) · [PEP 693 (Python 3.12 schedule)](https://peps.python.org/pep-0693/) · [plaid-python](https://github.com/plaid/plaid-python) · [Developer Certificate of Origin](https://developercertificate.org) · [USPTO trademark search](https://tmsearch.uspto.gov)

## Milestones and work breakdown

*Diagram: Real banks come last, after nine Sandbox-only milestones (roadmap · 11 milestones, each with an exit gate)*

Everything through M8 runs on Sandbox data, so no real bank connection is spent until the app is finished and tested. Sizes are rough estimates in working sessions: S is 1 to 2, M is 3 to 5, L is 6 to 10.

M11 AI access is part of 1.0 and runs in lane I alongside M1 to M8, so it does not add a step to the sequence above.

**M0 Foundation (S)**

- [x] Fork as tallyport (D8, D13)
- [x] Python 3.14 project layout; dependencies locked with hashes (pip-tools) and checked against the license allowlist; THIRD-PARTY-NOTICES generator
- [x] Repository files and settings: LICENSE, NOTICE, THIRD-PARTY-NOTICES, TRADEMARKS, CONTRIBUTING, CODE\_OF\_CONDUCT, SECURITY, PRIVACY, .github templates and CODEOWNERS; branch protection with required CI, a DCO check, secret scanning with push protection, private vulnerability reporting, least-privilege workflows, no secrets for fork pull requests; docs/decisions back-filled with D1 to D13
- [x] Spikes on the dependency list: the new plaid-python SDK creates and syncs a Sandbox Item with an explicit environment and its own httpx client; wxPython runs and packages without numpy; record SQLCipher's PRAGMA cipher\_version; check whether Plaid's taxonomy CSV may be redistributed
- [x] LICENSE (Apache-2.0, D12) and NOTICE committed first; the app ID is tallyport (D13)
- [x] CI on GitHub Actions (Windows runner): ruff, strict mypy on core packages, tests with an 85% coverage floor, the build-failing checks from Extending without debt, a weekly Sandbox drift job, monthly dependency update pull requests
- [x] Spike: SQLCipher bindings build and package on Windows
- [x] Spike: an OAuth bank links in Sandbox from the 127.0.0.1 Link page with no redirect\_uri (the bank login opens in a pop-up). Then, with the Trial keys entered by the owner, Link opens on a real OAuth bank, reaches its login screen and is cancelled there, which creates no Item
- [x] Confirm /transactions/recurring/get answers on a Sandbox Item. Baseline tests that capture upstream sync behaviour before changes; a CI check that fails if anything under docs/private, a database, a backup or a diagnostics zip is tracked

**M1 Data layer (L)**

- [x] SQLCipher connection layer and key loading; product-module interface and registry, declarative field maps, schema\_drift table, settings registry (F34)
- [x] STRICT schema: items, accounts, transactions, balances, liabilities\_credit, recurring\_streams
- [x] Normalization in the same transaction as raw JSON writes
- [x] Views: transactions, spending, monthly by category, balances, card due, recurring, status; source column on every view; change-tracking columns; liabilities\_loans table; investment tables and v\_holdings\_latest (F24); amounts as integer minor units with currency codes (F27)
- [x] Migration runner with pre-migration backup; `rebuild` from raw JSON
- [x] Upstream importer (F18); catalog table with docs generator (F20); reader module and query command (F19)
- [x] account\_key on accounts and in every view; provider, environment and replacement links on items; the replace-connection cutover rule and override carry-over (F38)

**M2 Secrets and config (M)**

- [x] Credential Manager store for Plaid secret, access tokens, database key
- [x] Settings table replaces the INI file
- [x] Log scrubber and tests
- [x] Database key rotation

**M3 Sync features (L)**

- [x] Per-Item isolation, retries with backoff, error classification; parallel two-phase pipeline with a single writer thread and the product due-schedule (F32)
- [x] Sync log tables (sync\_runs, sync\_run\_items)
- [x] Liabilities for cards; recurring streams with new and changed flags
- [x] Manual bank refresh; consent-expiry tracking; stale-data alert (F22)
- [x] Account include/exclude and nicknames; investments sync (F24) with the rolling 30-day re-fetch window; per-product not-applicable tracking; the error table from the implementation notes; add or remove accounts at a linked bank through update mode (F25)
- [x] Direct connection provider on the new plaid-python SDK (explicit environment, own httpx client with timeouts and pool limits); provider contract tests against Direct and a fake; replace-connection account matching (F38)

**M4 Scheduling (M)**

- [x] Headless worker executable with `sync`, `link, relogin, update-accounts, replace, remove, status and` `check-update` commands
- [x] Task registration: interval, logon, wake, missed-start catch-up; the worker honours Pause syncing (logs "skipped: paused") and Options changes re-register the task
- [x] Mutex and database lock; random start delay; progress.json writer, learned step timings and cancel handling (F32); start-up time measured
- [x] Daily release check against GitHub

**M5 Tray and window (L)**

- [x] Tray icon with OK, syncing, warning and error states; menu with "Syncing… n%" and Cancel sync; tooltip percent; General tab gauge and taskbar progress (F32)
- [x] General tab: last sync, next sync, per-bank health, Items used
- [x] Connections tab: link, re-login, assign-accounts dialog after linking (include, nickname, group), edit groups later, Add or remove accounts per bank, revoke and remove
- [x] Activity tab: sync log with filters and notices; Pause syncing; Options groups with Restore defaults and settings export/import; per-kind notification choices; UI glossary file (F33)
- [x] Options tab: interval, start with Windows, close to tray, backup, export
- [x] First-run wizard and Help → How to use / What's next (F29); recovery screen (F31); toast notifications for re-login, errors, new or changed recurring charges; Help → Export diagnostics (F28)
- [x] Help → About (version, provider, license, third-party notices, source link, not-affiliated line), rendered from the same Markdown as the docs; Replace in the Connections tab with the match-confirm dialog (F36, F38)

**M6 Backup and export (S)**

- [x] Scheduled encrypted backup with folder and retention options, carrying encrypted access tokens
- [x] Restore flow, including to another PC with the backup passphrase
- [x] CSV export of any view with a date range

**M11 AI access (M), part of 1.0, built in lane I**

- [x] Minimal MCP server on the standard library: initialize with version negotiation, tools, resources, ping, JSON-RPC errors (D11)
- [x] stdio transport in tallyport-cli.exe (console build, nothing but protocol on stdout)
- [x] Streamable HTTP transport in its own process (`tallyport-cli mcp-http`) started and supervised by the tray, loopback and bearer token (R8: the SQLite heap cap is process-wide, so it never runs inside the tray)
- [x] The ten tools, compact text results, caps, paging, query timeout, group filtering
- [x] Options → AI access, including the set-up buttons for each client
- [ ] Conformance tests with the official SDK client and MCP Inspector; token-budget and 50,000-transaction tests; client smoke tests
- [x] docs/ai-access.md with the generated tool reference

**M7 Packaging (M)**

- [x] PyInstaller builds for tray app and worker, each with the app icon and Windows version info (product name, file description, version) embedded
- [x] Per-user Inno Setup installer (F26: no admin rights, data in the user's own AppData, scheduled task under that user): install, task registration, and optional checkboxes for desktop shortcut, Start menu entry and start with Windows (the last sets the same option as the Options tab); installer and wizard use the app icon
- [x] Installer "Plaid API keys" page (F30): Dashboard and Trial links, masked key fields and Skip; keys written straight to Credential Manager by the installer script through the Windows credential API. Uninstaller with keep-or-delete choices for data and secrets
- [ ] Upgrade from the previous version with migration; AppMutex plus a --quit command so upgrades close the tray cleanly; release workflow installs a pinned Inno Setup on the pinned Windows runner
- [x] Branding module drives every name, icon, version-info field and the Inno Setup AppId; LICENSE and THIRD-PARTY-NOTICES ship beside the executables and on the installer's license page
- [ ] Release workflow: SHA-256 checksums, a CycloneDX SBOM, build-provenance attestations for each executable, the installer and the SBOM, and a signing step that runs only when signing secrets exist; docs/releasing.md

**M8 Documentation (M)**

- [x] The documentation set in Documentation and repository files, starting with the README: what it is, not affiliated with Plaid, Plaid Trial setup, install, first link, Item budget warning
- [x] Schema and view reference with every column
- [x] Integration guide: SQL, Python, CSV to Sheets, an AI tool through a read-only view
- [x] Security notes and troubleshooting; "Adding a product" guide with the template module; docs/decisions/ records

**M9 Real banks and soak (30 days)**

- [ ] Link the owner's banks one at a time, in the order the private owner notes list them (D6)
- [ ] Daily glance at the General tab; log every issue
- [ ] Fix-and-verify loop on anything found

**M10 Release 1.0 (S)**

- [ ] Tag, build and publish the release with checksums, changelog, SBOM, provenance attestations and notices, following docs/releasing.md (the D13 name check included)
- [ ] Confirm the update notice reaches the installed beta
- [ ] After the release: apply to SignPath Foundation for community-build signing (D4)

## Parallel execution

After M0 and one contracts session, the coordinating Claude session dispatches nine lane agents, each in its own git worktree, and merges their work at an integration gate. Expected speed-up is about 2 to 3 times, limited by the serial steps, merging and the owner's hands-on testing on the development PC.

*Diagram: Nine lanes run at once between two serial gates (parallel execution · 2 serial gates, 8 lanes)*

Milestones keep their tasks and exit gates; the lanes are how they run. A = M1, B = M2, C = M3, D = M4, E = M5, F = M6, G = M8, H = M7 (skeleton now, finished after integration), I = M11.

Edition and release work has owners too: the contracts step defines the provider and branding interfaces and the account\_key scheme; lane A builds the replace-connection data rules, lane C the Direct provider, lane E the About box and Replace, lane H the notices, SBOM, attestations and signing step, lane G the documentation set; the coordinator sets up the repository files and settings in M0.

**Contracts (frozen before the lanes start)**

- Schema and catalog as the first migration: every table, view and column
- Interfaces: function signatures for the sync engine, storage, secrets store, scheduler, reader, settings, the connection provider (Direct implemented, Hosted as a documented stub) and the branding module. Every Windows-specific call (Credential Manager, Task Scheduler, tray, power events) and the SQLCipher library sit behind one of these, so swapping a library or porting to another OS touches one module
- Worker commands: `sync`, link, relogin, update-accounts, replace, remove, `status`, `check-update`, with exit codes and status format; the progress.json schema and the cancel flag
- Fixture generator: a fake encrypted database with realistic Sandbox-style data, used by every lane until integration

**Lane rules**

- The coordinating session dispatches the lane agents itself, three or four at a time, reviews and merges their pull requests, and stops for the owner only at the gates. Each lane owns its folders and never edits another lane's code.
- Contracts, migrations and `CLAUDE.md` change only through the coordinating session. A lane that needs a change asks; it does not edit.
- One pull request per lane task; CI must pass before merge.
- Lanes use fakes and the fixture for anything another lane builds, and never wait on each other.

**Integration gate**

- Fakes replaced by the real pieces, lane by lane
- Full live Sandbox suite passes on the Windows CI runner
- One batched acceptance session on the development PC covering every lane, instead of one per lane

## Code reviews

Eight scheduled reviews sit where a defect would be most expensive: six at key steps and two at the end. Each is run by a fresh reviewer agent that the coordinator dispatches with no part in writing the code, so the work is never grading itself.

| ID | When | Why here | Focus |
| --- | --- | --- | --- |
| R1 | After the contracts step, before any lane starts | A wrong contract is copied into eight lanes | Schema, catalog and interfaces match the plan; views cover every consumer need and use account\_key; provider and branding interfaces complete; nothing forces a later breaking change |
| R2 | Before lane B (Secrets) merges | A leaked secret or token is the worst security failure | No plain-text secret on any path; scrubber covers every log, exception and export; Credential Manager entries namespaced to the app |
| R3 | Before lane C (Sync) merges | Silent data errors and burned Items | Cursor saved in the same transaction; removals and pending-to-posted handled; retries never re-link or create Items; Link settings (products, consent, 730 days) exact; every Plaid client built with an explicit environment and timeouts |
| R4 | Before lane F (Backup/export) merges | Losing the data or the bank connections | A restore on a second PC syncs without re-linking; token copy encrypted; retention never deletes the only good backup |
| R5 | At the integration gate, before the acceptance checklist | Lanes that each work but fail together | Worker lock and WAL under a concurrent sync and read; migrations on a database from the previous step; fakes fully removed |
| R6 | End: before M9 links real banks | Real money data from here on | Full security pass against the threat table: secrets, logs, Link server, update check, dependencies, installer permissions, CI workflows (no secrets on fork pull requests, least privilege, pinned actions) |
| R7 | End: before the M10 release | What the public installs | Install, upgrade and uninstall paths; the three installer options; the Plaid keys page leaves no trace outside Credential Manager; docs match behaviour; LICENSE, NOTICE and THIRD-PARTY-NOTICES complete against the SBOM; every dependency on the allowlist; the public name and not-affiliated line on every surface |
| R8 | Before lane I (AI access) merges | It opens the data to other programs | Read-only end to end; hidden groups can't leak through any tool or SQL; token and loopback enforced; nothing but protocol on stdout; result caps and timeouts hold; no secrets or request IDs in results |

**How a review runs**

- The coordinator dispatches the reviewer with the plan, `CLAUDE.md`, the review's focus row and the diff or code under review, nothing else.
- Findings are ranked critical, important or minor, each with a file, line and failure scenario.
- The gate does not pass while a critical finding is open. Important findings are fixed or accepted by the owner in writing in the changelog; minor ones go to a backlog file.

## Testing and the Item budget

Every automated test runs against Plaid Sandbox or recorded responses; no test ever uses a real bank or a Trial Item.

**Test layers**

| Layer | Covers | Runs |
| --- | --- | --- |
| Unit | Normalization, sign flip, pending-to-posted, transfer rules within and across groups, per-currency totals, category overrides, log scrubber, migrations, branding derivation, provider contract (Direct and a fake), replace-connection cutover | Every commit, in CI |
| Recorded integration | Sync against saved Plaid responses: added, modified, removed, pagination, mid-sync interruption | Every commit, in CI |
| Live Sandbox | Link, sync (user\_transactions\_dynamic plus refresh to drive pending-to-posted), `reset_login` re-login, liabilities, investments, recurring, refresh, update-mode account changes, replace connection, item removal | Nightly in CI and before each release |
| Fault injection | Kill the worker mid-sync, drop the network, fill the disk, corrupt a backup | Before each release |
| Install | Clean VirtualBox Windows 10 and 11: install, link Sandbox, sync, upgrade from the previous version, uninstall | Before each release |
| Soak | 30 days on the development PC with real banks | Milestone 9 |

**Item budget (10 for good)**

| Use | Items |
| --- | --- |
| The owner's banks (D6) | 3 |
| Reserve for a botched link or a bank that forces a fresh link | 4 |
| Reserve for banks added later | 3 |

Rules: link each real bank once, only after its Sandbox equivalent works end to end; never "test" in Production; the Connections tab shows "Items used: n of 10" and asks to confirm before each new link.

## Risks

| Risk | Likelihood | Impact | Mitigation |
| --- | --- | --- | --- |
| Trial Items burned by mistakes | Medium | High | Sandbox-only development; confirm dialog and counter; 4-Item reserve; update mode for new accounts |
| A bank's OAuth flow fails from a localhost Link page | Medium | High | M0 spike proves it in Sandbox and in a cancelled Trial session; fallbacks are serving the local page over HTTPS with a per-install localhost certificate (upstream already supports TLS) or Plaid's hosted Link |
| Plaid changes Trial terms or ends it | Low | High | Design never depends on Trial-only behaviour; paid Pay-as-you-go stays an option at a few dollars a month |
| SQLCipher Python bindings awkward to package on Windows | Medium | Medium | Spike in M0; fallback is an encrypted-at-rest file with the database decrypted to memory |
| Unsigned app blocked by SmartScreen for public users | High | Medium | Ship 1.0 unsigned with the warning documented; free SignPath Foundation signing for community builds after the first release (D4) |
| Recurring or liabilities data missing for some banks | Medium | Low | Treat both as optional per account; show "not provided by this bank" |
| Upstream changes diverge from the fork | Low | Low | Sync engine kept in its own module; upstream fixes cherry-picked |
| Scope creep into the forecast app | Medium | Medium | Out-of-scope list; new ideas go to a backlog file, not this project |
| Antivirus flags the unsigned packed executables | High | Medium | Embedded version info; each release submitted to Microsoft's malware analysis portal before publishing; a docs page on false positives and how to report them; signing revisited under D4 |
| SQLCipher bindings lag new Python versions | Medium | Low | Python pinned; storage behind its interface, so a different binding replaces one module |
| Plaid's trademark in the product name | Medium | High | Renamed to Tallyport (D13); not-affiliated line everywhere; Plaid named only to say what the app connects to; attorney clearance search before any paid release |
| A missing license notice, or a dependency changes its license | Medium | Medium | Allowlist and notices checked in CI; hand-kept entries for what pip can't see; R7 checks the notices against the SBOM |
| A library rewrites its API (plaid-python 48 replaced its whole SDK in December 2026) | Medium | Medium | Plaid calls only inside the Direct provider; exact pins; full Sandbox suite before any upgrade |
| A paid edition can't get Plaid Production approval or a signing identity | Medium | Low for 1.0 | Nothing in 1.0 depends on it; the seams cost little and Direct keeps working |

## Decisions

All thirteen decisions are settled. Status as of 2026-12-14.

| ID | Decision | Choice |
| --- | --- | --- |
| D1 | Scheduling | Windows Task Scheduler + headless worker (option B) |
| D2 | GUI toolkit | wxPython; one Properties-style tabbed window |
| D3 | Installer | Inno Setup |
| D4 | Code signing | Unsigned for 1.0, with the SmartScreen warning documented; after the first release, apply to SignPath Foundation's free signing for community builds; a paid edition signs under its own identity (see Code signing) |
| D5 | Sync schedule | Every 6 hours at 00:00, 06:00, 12:00 and 18:00 in the Windows local time zone, plus at logon and on wake; times and frequency configurable in Options |
| D6 | Real banks, in order | Kept in the private owner notes (docs/private/OWNER.md, git-ignored): each bank, its accounts and the link order. Three banks, so 3 Items |
| D7 | Passphrase mode | Dropped; the database key lives in Credential Manager only |
| D8 | Name | Tallyport, app ID tallyport (D13); plaid-sync's MIT notice and credit kept in NOTICE |
| D9 | Upstream | Offer sync bug fixes to mbafford/plaid-sync as small pull requests |
| D10 | Executable format | One packed .exe per program (PyInstaller one-file), accepting slightly slower start-up and more antivirus attention |
| D11 | MCP implementation | Minimal server on the standard library, no runtime dependencies; the official MCP Python SDK only as the CI conformance client |
| D12 | License | Apache-2.0 for new code, upstream MIT notice kept, DCO sign-off |
| D13 | Public name | Tallyport, app ID tallyport, icon: the violet tally gate. Quick searches found no conflicting mark; an attorney's clearance search (Classes 9 and 42, including the similar-sounding TELEPORT) comes before any paid release |

**Bank checks for M9**

- Most large US banks log in through OAuth, so the M0 spike must prove the OAuth path in Sandbox and in a cancelled Trial session first.
- OAuth banks show their own sharing screen where the account holder picks accounts: select every account to track.
- Closed cards may not be shared by the bank. If they don't appear after linking, note it; the tray app cannot add accounts Plaid doesn't return.

## Definition of done

A milestone is done when:

- [ ] Its exit criteria are met and the owner has accepted them, and any review scheduled at that point (R1 to R8) has no open critical finding
- [ ] Unit and recorded integration tests pass in CI
- [ ] No new secret can reach disk or logs (scrubber tests pass)
- [ ] Docs for anything user-visible are updated in the same change
- [ ] The changelog has an entry; new files carry SPDX headers, new dependencies are on the allowlist, and the notices regenerate with no diff

Version 1.0 is done when every milestone is done, the 30-day soak meets the success criteria, and a clean-VM install by someone following only the README succeeds. D12 and D13 are applied, and the release carries checksums, an SBOM, provenance attestations and complete notices.
