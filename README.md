<!-- SPDX-License-Identifier: Apache-2.0 -->
<div align="center">
  <p><img src="assets/icons/tallyport.svg" alt="Tallyport logo" width="96" height="96"></p>
  <h1>Tallyport</h1>
  <p><strong>An encrypted copy of your bank data, kept current on your own Windows PC.</strong></p>
</div>

> [!NOTE]
> **Beta.** Tallyport 0.9 is out for testing: **[download the latest release](https://github.com/minimalice92/tallyport/releases/latest)** (`tallyport-0.9.1-setup.exe`, Windows 10 and 11). It's unsigned for now, so Windows SmartScreen will warn: choose *More info → Run anyway*. Version 1.0 follows after a month of real-bank use.

Tallyport is a small Windows tray app that keeps an encrypted copy of your bank data on your own PC, kept current through [Plaid](https://plaid.com) with your own free Plaid account. It syncs transactions, balances, credit card and loan details, investments and recurring charges on a schedule, and lets a spreadsheet, a script or an AI app read them without ever touching your bank or Plaid.

**Tallyport is not affiliated with or endorsed by Plaid Inc.** Plaid's name is used only to say what the app connects to.

- **Read-only.** It asks Plaid only for read access. It can never move money.
- **Private.** Everything stays on your PC in an encrypted database. Keys and bank connection tokens live in Windows Credential Manager, never in a file. No telemetry, ever.
- **Quiet.** It sits in the tray, syncs at 00:00, 06:00, 12:00 and 18:00 and catches up after sleep, and speaks up only when you have something to do.
- **Open.** Your data is in documented views you can query with SQL, export to CSV, or share with an AI app. Works with MCP.

Tallyport is a fork of [mbafford/plaid-sync](https://github.com/mbafford/plaid-sync) by Matthew Bafford, whose cursor-based sync engine it keeps. Thank you.

## What you need

- Windows 10 22H2 or Windows 11, Home or Pro, 64-bit. No administrator rights are needed.
- A free Plaid account with the Trial plan. Setting it up takes about ten minutes plus Plaid's approval, which is usually automatic. See [Set up Plaid](docs/plaid-setup.md).
- Banks in the United States or Canada (Plaid's Trial supports only those).

## The 10-connection limit: read this first

Plaid's free Trial allows **10 bank connections, for good**. Each bank login you connect uses one. **Removing a bank connection does not give the slot back**, and connecting the same bank login twice uses two.

- Connect each bank once. To track a new account at a bank you already connected, use **Add or remove accounts** in the Connections tab; that never uses a new connection.
- Keep a few connections in reserve for a bank that later forces a fresh link.
- Never click **Get production access** in the Plaid Dashboard. It permanently ends the free Trial.

Tallyport shows "Bank connections used: n of 10" and asks you to confirm before every new connection.

## Install

1. Download `tallyport-<version>-setup.exe` from the [Releases page](https://github.com/minimalice92/tallyport/releases). Each release also lists the file's SHA-256 checksum.
2. Run it. Tallyport 1.0 is not code-signed yet, so Windows SmartScreen may say "Windows protected your PC". Choose **More info**, check that the file name matches, then **Run anyway**. Some antivirus programs also flag new unsigned programs; see [Troubleshooting](docs/troubleshooting.md#antivirus-or-smartscreen-blocks-the-app).
3. Follow the installer:
   - **License:** the project license and third-party notices.
   - **Plaid API keys:** paste the client ID and secret from your Plaid Dashboard and say whether they are Sandbox (test data) or for your real banks. They go straight into Windows Credential Manager. You can choose **Skip** and enter them later in the app.
   - **Options:** desktop shortcut (off), Start menu entry (on; notifications need it), start with Windows (on).
4. Finish with **Launch Tallyport** ticked.

Tallyport installs for your Windows user only, into `%LOCALAPPDATA%\Programs\tallyport`, and keeps its data in `%LOCALAPPDATA%\tallyport`. Each Windows user on the PC has their own copy and data.

## First run and your first bank

The first-run wizard asks for four things:

1. **Plaid keys**, unless the installer already stored them.
2. **A backup passphrase and folder.** Backups hold your data and your bank connections, encrypted with this passphrase. You need it to restore on a new PC. If you lose every key and the passphrase, the data is gone.
3. **When to sync.** The defaults are fine: press Next.
4. **Add your first bank.**

Adding a bank opens Plaid's page in your browser. Plaid may first ask for your phone number and a one-time code; that is Plaid's own step. Then search for your bank, sign in, and **select every account you want to track** on the bank's sharing screen. Back in Tallyport, give each account a name and a group (for example Personal or Family), and untick any account you don't want stored.

Nothing is synced until you confirm this window; then the first sync starts. The tray icon turns green when it is done. Some banks take a few hours to deliver the full two years of history; the General tab says "History still loading" until then.

To try Tallyport without spending a real connection, enter your **Sandbox** keys and connect a test bank with the username `user_good` and password `pass_good`.

## Using it

Double-click the tray icon to open the window, right-click it for the menu. The [user guide](docs/user-guide.md) explains what each tray colour means and what to do, and the same text is in the app under **Help**.

To use your data elsewhere, see the [integration guide](docs/integration.md) (SQL, Python, CSV for Excel or Google Sheets) and [AI access](docs/ai-access.md) (Claude Desktop, Claude Code, LM Studio, Open WebUI and other apps that work with MCP).

## Network connections

Tallyport talks only to:

| Host | Why |
| --- | --- |
| Plaid's API (`sandbox.plaid.com` or `production.plaid.com`) and Plaid Link (`cdn.plaid.com`, loaded by your browser) | Syncing and connecting banks |
| `api.github.com` | Once a day, to check for a new release. Nothing about you or your data is sent. |

The optional AI connection listens only on `127.0.0.1` unless you allow other devices. There is no telemetry or analytics. See [PRIVACY.md](PRIVACY.md).

## Uninstall

Use **Settings → Apps → Installed apps → Tallyport → Uninstall**. Tallyport and its sync schedule and startup entry are removed. One page asks what else to delete, with everything unticked by default so a reinstall picks up where you left off:

- Delete my synced data
- Delete my backups
- Delete my Plaid keys and bank connection tokens
- Disconnect every bank at Plaid first (this does not give back Trial connection slots)

You can also revoke Tallyport's access to any bank at [my.plaid.com](https://my.plaid.com).

## More documentation

- [Set up Plaid](docs/plaid-setup.md) · [User guide](docs/user-guide.md) · [Troubleshooting](docs/troubleshooting.md) · [Security](docs/security.md)
- [Integration guide](docs/integration.md) · [Schema reference](docs/schema.md) · [AI access](docs/ai-access.md)
- For contributors: [Development](docs/development.md) · [Architecture](docs/architecture.md) · [Adding a product](docs/adding-a-product.md) · [Connection providers](docs/providers.md) · [Releasing](docs/releasing.md) · [Decisions](docs/decisions/README.md) · [CONTRIBUTING.md](CONTRIBUTING.md)

## License

Tallyport is licensed under the [Apache License 2.0](LICENSE). Files that came from plaid-sync keep their MIT notice; see [NOTICE](NOTICE). Bundled third-party software and its licenses are listed in [THIRD-PARTY-NOTICES.txt](THIRD-PARTY-NOTICES.txt). The Tallyport name and icon are not licensed for other products; see [TRADEMARKS.md](TRADEMARKS.md). Report security problems privately as described in [SECURITY.md](SECURITY.md).

Plaid is a trademark of Plaid Inc. Tallyport is not affiliated with or endorsed by Plaid Inc.
