<!-- SPDX-License-Identifier: Apache-2.0 -->
<p align="center"><img src="../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Troubleshooting</h1>

Start in the app: open **Activity**, select the line, and follow its "What to do". Every error message has **Copy details**, which copies the error code and Plaid's request ID and nothing else. Those two are safe to put in a bug report; amounts, account numbers, logs you haven't checked and keys are not.

## The tray icon is amber or red

| You see | Meaning | What to do |
| --- | --- | --- |
| Amber, "needs a re-login" | The bank wants you to sign in again (changed password, expired consent, new security step) | Right-click the tray icon, choose **Re-login to** the bank, and sign in. This repairs the existing bank connection and uses no new one |
| Amber, "Data is … old" | No successful sync in 24 hours | Check the PC is online and syncing isn't paused (tray menu), then **Sync now**. If it stays amber, see Activity |
| Amber, "access ends in … days" (notification) | The bank's consent runs out soon | Re-login before the date to keep the bank connection working |
| Red, "Sync failed" | The last sync had a problem | Open Activity for the bank and the reason. Temporary problems clear on the next sync by themselves |
| "Needs attention: open to fix" | Tallyport can't read its keys | See [The app says it can't open your data](#the-app-says-it-cant-open-your-data) |

## Messages from your bank or Plaid

Tallyport acts on Plaid's error code, shown in **Copy details**.

| Error code | Meaning | What to do |
| --- | --- | --- |
| `ITEM_LOGIN_REQUIRED` | The bank needs you to log in again | Choose **Re-login** and sign in at your bank |
| `ITEM_LOCKED` | The bank locked access to your account | Unlock it on the bank's website, then re-login |
| `USER_SETUP_REQUIRED` | The bank needs you to finish a step on its website | Sign in on the bank's website and finish what it asks, then re-login |
| `PASSWORD_RESET_REQUIRED` | The bank needs a new password | Reset it on the bank's website, then re-login |
| `INVALID_UPDATED_USERNAME` | The re-login used a different username | Re-login with the original username, with the same capital letters |
| `ITEM_NOT_FOUND` | The bank connection was removed or its access revoked (for example at my.plaid.com) | The bank shows as disconnected. Add it again from Connections only if you want it back: this uses one of your 10 connections |
| `NO_ACCOUNTS` | The bank no longer shares any open account | Choose **Add or remove accounts** for the bank, or disconnect it |
| `PRODUCT_NOT_READY` | Plaid is still loading data | Nothing: Tallyport tries again on the next sync, silently |
| `NO_LIABILITY_ACCOUNTS`, `NO_INVESTMENT_ACCOUNTS`, `PRODUCTS_NOT_SUPPORTED` | The bank has no cards and loans, or no investments, or doesn't offer that data | Nothing: that part is marked not applicable for this bank. "Refresh not available for this bank" is the same for Sync now's bank refresh |
| `PRODUCT_NOT_ENABLED` | Your Plaid plan doesn't include a feature, such as recurring detection | Nothing: Tallyport says "not available on this plan" and keeps syncing everything else |
| `INSUFFICIENT_CREDENTIALS`, `USER_INPUT_TIMEOUT` | Plaid's page was closed or timed out | Nothing was connected and no connection was used. Try again when ready |
| `RATE_LIMIT_EXCEEDED`, `INSTITUTION_DOWN`, `INSTITUTION_NOT_RESPONDING`, `INTERNAL_SERVER_ERROR`, `PLANNED_MAINTENANCE` | Plaid or the bank is busy or briefly down | Nothing: Tallyport retries after 1, 4 and 15 minutes, then on the next sync |
| `TRANSPORT_ERROR`, `TIMEOUT` | This PC couldn't reach Plaid | Check the internet connection; a firewall must allow Tallyport to reach `*.plaid.com` |
| Any other code | Unexpected | Tallyport tries again on the next sync. If it keeps happening, report it with Copy details |

## Linking a bank

- **Plaid asks for my phone number.** That is Plaid's own returning-user step, before you pick the bank. You can enter it or skip it if Plaid offers to.
- **My bank opens a pop-up window.** Banks that log in on their own site (OAuth) open in a pop-up. Allow pop-ups for the Plaid page if your browser blocks it.
- **I closed the page by mistake.** Nothing was connected and no connection was used. Choose **Add bank** again.
- **An account is missing.** Choose **Add or remove accounts** for that bank and select it on the bank's sharing screen. Some banks don't share closed cards at all; Tallyport can't add an account Plaid doesn't return.
- **"No bank connections are left."** You have used all 10 Trial connections. Removing one does not give it back. A bank you already have that needs repair takes **Re-login**, not a new connection.
- **"History still loading".** The bank is still delivering up to two years of history. It can take a few hours; nothing to do.

## The app says it can't open your data

This is the recovery screen. Tallyport keeps its database key and bank connection tokens in Windows Credential Manager. They become unreadable when:

- an administrator reset your Windows password (an ordinary password change is fine),
- the Credential Manager entries were deleted, or
- you moved the data folder to another PC or Windows user.

Your choices:

1. **Restore from a backup.** Choose a backup file and enter its passphrase. The data and every bank connection come back; no bank needs connecting again. Backups made before the most recent bank connections were added don't carry those; the restore lists them.
2. **Enter Plaid keys.** If only the Plaid keys are missing, enter them again from the Plaid Dashboard's Keys page.
3. **Try again** after fixing the cause, or **Quit**.

If you have no backup and the database key is gone, the synced data can't be decrypted by anyone. Your bank connections at Plaid still exist, but their tokens are gone too. You can start fresh; each bank you connect again uses one of your 10 connections.

"Your data was saved by a newer version" means you installed an older version over a newer one. Install the newest release.

## Syncing doesn't happen

- **Paused:** the tray menu shows **Resume syncing** when syncing is paused.
- **The scheduled task is missing:** open Task Scheduler and look for the task named `tallyport-sync` in the library. If it's missing, change any sync time in **Options → Schedule** and press Apply, which registers it again, or reinstall.
- **The PC was asleep:** Tallyport catches up within a few minutes of waking or signing in. Scheduled syncs never wake the PC.
- **"A sync is already running":** only one sync runs at a time; the second is skipped and logged.

## Antivirus or SmartScreen blocks the app

Tallyport 1.0 isn't code-signed yet, and its programs are packed single-file executables, which some antivirus programs distrust when they are new.

- **SmartScreen ("Windows protected your PC"):** choose **More info**, check the app name, then **Run anyway**.
- **Antivirus quarantine:** first check the download. Compare the installer's SHA-256 with the checksum on the release page (`Get-FileHash .\tallyport-<version>-setup.exe` in PowerShell), and optionally verify its provenance with `gh attestation verify tallyport-<version>-setup.exe --repo minimalice92/tallyport`. If both match, restore the file from quarantine and report the false positive to your antivirus vendor; for Microsoft Defender, use the [Microsoft Security Intelligence submission portal](https://www.microsoft.com/wdsi/filesubmission). Each release is submitted there before it's published.

## Export diagnostics

**Activity → Export diagnostics** saves one zip with the scrubbed logs, the sync log and version information, for a bug report. It holds no keys, tokens, account numbers, amounts or transactions. Look inside before you attach it anywhere.

Logs are in `%LOCALAPPDATA%\tallyport\logs` (`tray.log`, `worker.log`, `cli.log`, each rotated at 1 MB with 5 older copies). **Options → Advanced → Log detail** set to "Everything" adds detail for a bug report; set it back afterwards.

## Exit codes

For scripts and for reading Task Scheduler's "Last Run Result".

### The sync program (`tallyport-worker.exe`)

| Code | Meaning |
| --- | --- |
| 0 | Every bank synced, or the command succeeded |
| 1 | At least one bank failed; the others were saved |
| 2 | Nothing was saved, for example no network for any bank |
| 3 | A bank needs a re-login or other action from you; the others are fine |
| 4 | Skipped: another sync was running |
| 5 | Skipped: syncing is paused |
| 6 | Cancelled; banks already synced keep their data |
| 7 | Bank linking was closed before finishing; nothing was connected |
| 8 | Keys or tokens can't be read: open the app for the recovery screen |
| 9 | The data was saved by a newer version |
| 10 | No bank connections are left; nothing was linked |
| 64 | Bad arguments |
| 70 | Unexpected internal error; details are in `worker.log` |

### The query program (`tallyport-cli.exe query`, `describe`, `views`)

| Code | Meaning |
| --- | --- |
| 0 | Success |
| 2 | The query was refused, failed or timed out (reason on standard error) |
| 3 | The data can't be opened: open the app first |
| 64 | Bad arguments |

## Reporting a bug

Open an issue on GitHub with what you did, what you expected, what happened, and the Copy details text. Attach a diagnostics zip only after looking inside it. Never paste amounts, account numbers, keys or tokens. For a security problem, follow [SECURITY.md](../SECURITY.md) instead.
