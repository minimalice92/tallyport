<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- The app's Help window shows the "How to use" and "What's next" sections of this file.
Keep both headings exactly as written, and use only headings, paragraphs, lists, bold,
italics, inline code, code blocks and links inside them (no tables or images). -->

<p align="center"><img src="../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Tallyport user guide</h1>

Tallyport keeps an encrypted copy of your bank data on this PC and brings it up to date on its own. This guide is also in the app: right-click the tray icon and choose **Help**.

## How to use

Tallyport lives in the tray, next to the clock. If you don't see it, click the small arrow there to show hidden icons, and drag the icon out to keep it visible.

- **Double-click** the icon to open the window.
- **Right-click** it for the menu: Sync now, Re-login (when a bank needs it), Connections, Activity, Options, Help, Pause syncing and Exit.
- **Hover** over it to see the status and how fresh your data is, for example "Up to date · data as of 9:14 AM".

Most days you don't need to do anything. Tallyport syncs at 00:00, 06:00, 12:00 and 18:00, when you sign in and after the PC wakes, and catches up on any sync it missed. A successful sync never shows a notification.

### What the tray colours mean

- **Green with a check: up to date.** Nothing to do.
- **Blue with an arc: syncing.** The tooltip and the menu show how far along it is. You can keep working, or choose **Cancel sync**: banks already synced keep their new data, and the next sync picks up the rest.
- **Amber with "!": a bank needs you.** Usually the bank wants you to log in again. Right-click the icon and choose **Re-login to** your bank. Your browser opens Plaid's page; sign in at your bank, and syncing carries on. This repairs the existing bank connection and never uses a new one. Amber also means no successful sync in the last 24 hours: check that the PC is online and that syncing isn't paused, then choose **Sync now**.
- **Red with "×": a sync failed.** Open **Activity** to see which bank and why. Every message says what to do and has **Copy details**, which copies only the error code and Plaid's request ID, never amounts or keys. Many problems, such as a bank that's briefly down, fix themselves on the next sync.

If Tallyport opens a screen titled "can't open your data", its keys in Windows Credential Manager are missing or unreadable, which can happen after an administrator resets your Windows password. Choose **Restore from a backup** and enter your backup passphrase: your data and every bank connection come back without connecting any bank again. If you have no backup, choose **Enter Plaid keys**.

### The window

The window has four tabs. Each tray menu item opens the tab it concerns.

- **General:** overall status, when the data is from, the next sync, a line per bank, and how many bank connections you have used out of 10. **Sync now** syncs straight away; tick **Also ask banks for the newest data** to make banks fetch fresh data first (slower, and available again a minute after use). "History still loading" means the bank is still delivering older transactions, which can take a few hours after you add it.
- **Connections:** your banks, and under each its accounts with name, group and whether they are tracked.
- **Activity:** every sync, newest first, and notices such as a new recurring charge. Filter by bank, or show only problems.
- **Options:** sync times, startup, notifications, backups, CSV export, advanced settings and AI access. Each option has a line of explanation under it. **Restore defaults** puts a group back the way it came.

**Help** (or F1) opens this guide and About. OK saves and closes, Cancel closes without saving, Apply saves and keeps the window open. Closing the window keeps Tallyport in the tray; choose **Exit** from the tray menu to stop it. Scheduled syncs keep running even when the tray app is closed.

### Adding a bank

Plaid's free Trial allows **10 bank connections, for good**. Removing one does not give the slot back, and connecting the same bank login twice uses two. Tallyport shows how many you have used and asks before each new one.

1. In **Connections**, choose **Add bank**.
2. Your browser opens Plaid's page. Plaid may first ask for your phone number and a code; that is Plaid's own step.
3. Search for your bank and sign in. On the bank's sharing screen, **select every account you want to track**, including closed cards that still carry a balance.
4. Back in Tallyport, the accounts window opens before anything is synced. Give each account a name and a group (for example Personal or Family), and untick any account you don't want stored. Unticked accounts are never saved. The first sync starts once you confirm.

If you close Plaid's page before finishing, nothing is connected and no connection is used.

### Changing a bank

Select a bank in **Connections**, or right-click it (or one of its accounts) for the same choices as a menu:

- **Re-login:** when the bank asks you to sign in again.
- **Add or remove accounts:** you opened a new account at that bank, or want to stop sharing one. This uses no new connection.
- **Rename** or **Change group:** for a bank or an account. Names and groups show everywhere your data is read.
- **Include** or **Exclude:** start or stop tracking an account. Excluding keeps the history already synced. Tallyport can also delete an excluded account's history for good; it asks you to confirm first, and deleted history can't be brought back (except by restoring an earlier backup).
- **Replace:** only when a bank forces a completely fresh link. You connect the bank again, confirm which new account matches each old one, and each account keeps one continuous history with its name and group. A replacement uses one of your 10 connections.
- **Disconnect:** Plaid stops sharing the bank's data. You can keep the data already synced. This does not give back a connection.

An account the bank closes stays in Tallyport with its history, marked closed at the bank.

### Pausing

Right-click the icon and choose **Pause syncing** for an hour, until tomorrow, or until you resume. **Sync now** still works while paused.

### Notifications

Tallyport notifies you only when you need to act (a re-login, or consent at a bank that is about to run out), when a sync fails, and when a recurring charge is new or changes. A weekly summary is available but off. Choose which kinds you want in **Options → Notifications**; the ones that need you are always on. Notifications need the Start menu entry from the installer; without it, Tallyport shows a tray balloon instead.

### Backups

Each backup holds your data and an encrypted copy of your bank connections, protected by your backup passphrase. Restoring one on a new PC brings everything back without connecting any bank again.

- Tallyport backs up every day by default and keeps the last 14. The newest good backup is never deleted.
- Choose a folder on another drive or in a synced cloud folder in **Options → Backup**. **Back up now** and **Restore** are there too.
- Keep your passphrase somewhere safe, such as a password manager. Without the passphrase a backup can't be opened, and nobody can recover it for you.

### Exporting to CSV

Any view of your data can be saved as a CSV file for Excel or Google Sheets, for a date range you choose. The default range (the last 90 days) and folder (your Documents folder) are set in **Options → Export**. Amounts are exact, and each row says its currency; nothing is added up across currencies.

### If something goes wrong

- Open **Activity**, select the line, and follow its "What to do".
- **Copy details** gives the error code and request ID to include in a bug report. Never paste amounts, account numbers or keys anywhere.
- **Export diagnostics** in the Activity tab saves a zip of logs and versions for a bug report. It holds no keys, tokens, account numbers or transactions.
- The [troubleshooting guide](https://github.com/minimalice92/tallyport/blob/master/docs/troubleshooting.md) online lists every message and what to do.

## What's next

Your data is in an encrypted database on this PC, in a set of documented, read-only views. Here are ways to use it.

### Ask an AI app about your money

AI access is on by default, so apps that work with MCP can read your data and answer questions such as "How much did I spend on groceries last month?" or "Which subscriptions went up in price this year?". It is read-only.

- Open **Options → AI access** and choose your app (Claude Desktop, Claude Code, LM Studio or Open WebUI). Tallyport sets it up, or copies the setting for you to paste.
- Untick any group, such as Family, that the AI shouldn't see.
- Use Tallyport in a chat without web browsing tools, so bank text can't steer the AI toward the internet.

The full guide is [AI access](https://github.com/minimalice92/tallyport/blob/master/docs/ai-access.md) online.

### Open it in a spreadsheet

Export any view to CSV (or use `--format csv` with the query program below) and open it in Excel, or import it into Google Sheets with **File → Import → Upload**. Good places to start:

- `v_monthly_by_category`: spending per month and category.
- `v_transactions`: every posted transaction.
- `v_balances_latest`: the latest balance of every account.
- `v_card_due`: card statement balances and due dates.
- `v_recurring`: subscriptions and bills with their next expected date.

### Query it

The `tallyport-cli` program in the install folder runs read-only SQL over the views, as you, without you ever handling the database key. In PowerShell:

```
cd "$env:LOCALAPPDATA\Programs\tallyport"
.\tallyport-cli.exe query "SELECT month, category_primary, total, currency FROM v_monthly_by_category ORDER BY month DESC LIMIT 12"
.\tallyport-cli.exe describe v_spending
```

Add `--format csv` or `--format json` for other formats. The [integration guide](https://github.com/minimalice92/tallyport/blob/master/docs/integration.md) online covers SQL, Python and more.

### Keep it healthy

- Glance at the tray now and then: green means all is well.
- Re-login when a bank asks; consent at some banks runs out after a while, and Tallyport warns you 14 and 3 days before.
- Make sure backups land somewhere other than this PC's own drive.
- When a new version is out, Tallyport shows a notice on the General tab. **Download** fetches the installer, checks it against the fingerprint (SHA-256) GitHub published for that release, and only then starts it; if the check fails, nothing runs and the release page opens instead. Updates never install on their own.
