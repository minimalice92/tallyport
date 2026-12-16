<p align="center"><img src="assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Privacy</h1>

Tallyport has no telemetry, no analytics and no accounts of its own. Your bank data stays on your PC.

## What leaves your PC, and to whom

| Destination | When | What is sent |
| --- | --- | --- |
| Plaid (`production.plaid.com` or `sandbox.plaid.com`) | Linking a bank, each sync, Sync now | Your own Plaid API keys and the bank connection's access token, so Plaid can return your accounts, balances and transactions |
| Plaid Link (`cdn.plaid.com`, opened in your browser) | Only while you link or re-login to a bank | What you type into Plaid's own login pages. Tallyport never sees your bank password |
| GitHub Releases API (`api.github.com`) | Once a day | A request for the latest release number. It carries no data about you or your banks |

Nothing else is contacted. You choose where backups and exports are written, and Tallyport never uploads them.

## What stays on your PC

- The database, encrypted with SQLCipher. Its key is in Windows Credential Manager.
- Plaid keys and bank connection tokens, in Windows Credential Manager only.
- Logs, which a scrubber keeps free of keys, tokens, account numbers and amounts.

## Removing your data

Uninstall offers to delete the database, the backups, and the stored keys and tokens. You can also revoke Tallyport's access to your banks at my.plaid.com.
