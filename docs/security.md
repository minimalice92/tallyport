<!-- SPDX-License-Identifier: Apache-2.0 -->
<p align="center"><img src="../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Security notes</h1>

What Tallyport protects, how, and what it cannot protect against. The goal: a stolen drive, a copied folder or a leaked log reveals nothing. To report a vulnerability, follow [SECURITY.md](../SECURITY.md); please don't open a public issue.

## What is stored where

| What | Where | Protection |
| --- | --- | --- |
| Your synced bank data | `%LOCALAPPDATA%\tallyport\tallyport.sqlcipher` | SQLCipher (AES-256), with a random 256-bit key |
| The database key | Windows Credential Manager, `tallyport/db-key` | DPAPI: readable only by your Windows user on this PC |
| Plaid client ID and secret | Credential Manager, `tallyport/client-id`, `tallyport/secret/sandbox` or `tallyport/secret/production` | DPAPI |
| One access token per bank connection | Credential Manager, `tallyport/item/<connection id>` | DPAPI |
| Backup passphrase | Credential Manager, `tallyport/backup-passphrase` | DPAPI; kept so backups run unattended |
| Token for the local AI connection | Credential Manager, `tallyport/mcp-http-token` | DPAPI |
| Backups | The folder you choose | Encrypted with keys derived from your backup passphrase (scrypt) |
| Logs | `%LOCALAPPDATA%\tallyport\logs` | Scrubbed: no keys, tokens, account numbers, amounts or transaction text |
| Settings | Inside the encrypted database | No secrets |

No secret is ever written to a plain file, the registry, a command line, an environment variable or a log. The installer's Plaid keys page hands the keys straight to the Windows credential API.

## Threats and controls

| Threat | Control |
| --- | --- |
| The drive or the data folder is copied off the PC | The database is encrypted; its key and every token are only in Credential Manager |
| Secrets leak into logs, crash reports or a diagnostics export | Every process sets up scrubbed file logging before anything else. The scrubber removes every secret the app has handled, anything shaped like a Plaid token, key or bearer credential, values of secret-named fields, and amounts, balances, account numbers and transaction text in dumped responses. It keeps error codes and request IDs, which is what support needs |
| Plain-text leftovers from plaid-sync | The one-time importer moves tokens to Credential Manager and offers to securely delete the old INI and `.bkp` files |
| Another program hijacks the bank linking page | The Link page binds to 127.0.0.1 only, on a random port, under a one-time path, checks the Host header, sends a strict content security policy, and shuts down after one link or when the link token expires |
| A leaked access token is used later | Tallyport requests only read products, so a token can never move money. **Disconnect** removes the connection at Plaid; you can also revoke access at [my.plaid.com](https://my.plaid.com) |
| A tampered update | Nothing installs without a click. Download fetches the installer over HTTPS (redirects only to GitHub's download hosts, size capped) and runs it only if its SHA-256 equals the digest GitHub recorded for the release asset; otherwise it is deleted and the release page opens. Every release carries checksums, a CycloneDX SBOM and GitHub build-provenance attestations (`gh attestation verify`). Signed builds are also checked for their publisher |
| A vulnerable or hijacked dependency | Few dependencies, pinned with hashes; a license allowlist and an OSV.dev audit of every pinned package in CI and monthly (`tools/audit_deps.py`), plus a monthly check for new sqlcipher3-wheels releases, whose SQLCipher and OpenSSL no advisory feed covers; GitHub Actions pinned by commit |
| Other programs on the PC or network call the AI connection | Every request needs a bearer token; it listens only on 127.0.0.1 unless you allow other devices; regenerate the token in Options |
| Prompt injection through merchant names or descriptions | The AI connection is read-only and marks bank text as data. Hidden groups are filtered inside the server. Use it in a chat without web browsing tools |
| A malicious pull request or compromised workflow | Pull requests from forks run CI without secrets; live Sandbox jobs run only on the repository's own branches; workflows have least-privilege permissions; branch protection requires green CI and the owner's approval |

## What it cannot fully stop

**Malware running as your Windows user.** Tallyport runs unattended, so the database key must be readable by your user without a password (decision [D7](decisions/D07-passphrase-mode.md)). A program running as you can read it too, as it can read your browser's saved passwords. Limits on the damage: tokens are read-only, Disconnect and my.plaid.com revoke them, and Microsoft Defender or another antivirus guards the PC.

**Windows Home has no BitLocker.** The database is protected by SQLCipher alone. If your PC supports Device Encryption (Settings → Privacy & security → Device encryption), turn it on.

## Keys and passphrases

- **Database key:** random, 256-bit, created at first run. There is no passphrase mode. **Options → Advanced → Change database key** re-encrypts the database with a new key; AI access pauses while it runs, and an AI app reading through its own `tallyport-cli mcp` must be closed first. Make a new backup afterwards.
- **Backup passphrase:** set in the first-run wizard. Each backup holds the database and an encrypted copy of your bank connection tokens, so a restore on another PC never needs a bank to be connected again. The key derivation parameters are stored in each backup, so later versions can strengthen them and still read older backups.
- **If you lose everything:** without the Credential Manager entries and without the backup passphrase, the data cannot be recovered by anyone. Tallyport says so when you set the passphrase.
- **After an administrator resets your Windows password** (not an ordinary password change), Windows can no longer decrypt Credential Manager. Tallyport then opens its recovery screen: restore from a backup with the passphrase. See [Troubleshooting](troubleshooting.md#the-app-says-it-cant-open-your-data).

## Privacy

No telemetry or analytics. Network calls go only to Plaid and, once a day, to the GitHub releases API. See [PRIVACY.md](../PRIVACY.md) and the network list in the [README](../README.md#network-connections).

## Reporting

Use GitHub's private vulnerability reporting as described in [SECURITY.md](../SECURITY.md). When reporting any problem, never include logs you haven't checked, amounts, account numbers, keys or tokens. Copy details in the app gives only an error code and a Plaid request ID, which are safe to share.
