<!-- SPDX-License-Identifier: Apache-2.0 -->
<p align="center"><img src="../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Set up Plaid</h1>

Tallyport reaches your bank through Plaid, using your own free Plaid account. You do this once. Tallyport is not affiliated with or endorsed by Plaid Inc.

## 1. Create a Plaid account

1. Sign up at [dashboard.plaid.com/signup](https://dashboard.plaid.com/signup) and verify your email address.
2. Open the Dashboard's **Keys** page ([dashboard.plaid.com/developers/keys](https://dashboard.plaid.com/developers/keys)). It shows your **client ID** and a **Sandbox** secret. Sandbox gives you test banks with made-up data, so you can try Tallyport without spending anything.

## 2. Apply for the free Trial

To connect real banks, apply for the Trial plan at [dashboard.plaid.com/trial-plan](https://dashboard.plaid.com/trial-plan). It costs nothing. Plaid asks you to accept its Master Services Agreement and some security statements, and to verify your identity. Most applications are approved automatically; a manual review takes 2 to 3 business days and the answer comes by email. See Plaid's article [What is the Plaid Trial plan](https://support.plaid.com/hc/en-us/articles/39994173227159-What-is-the-Plaid-Trial-plan).

What the Trial gives you:

- Transactions (with recurring charge detection), credit card and loan details, and investments: everything Tallyport uses.
- Banks in the United States and Canada, including the large banks that log in through their own site (OAuth).
- **10 bank connections, for good.** Each bank login you connect uses one. Removing a bank connection does not give the slot back, and connecting the same login twice uses two.

Once the Trial is active, the Keys page also shows a **Production** secret. The Trial uses the Production secret for your real banks.

## 3. Never request Production access

The Dashboard has a **Get production access** button. **Never click it.** Submitting that form permanently ends the free Trial. Tallyport never needs it.

## 4. Give the keys to Tallyport

Enter the client ID and a secret in one of these places. Each stores them straight in Windows Credential Manager; they are never written to a file.

- The installer's **Plaid API keys** page.
- The first-run wizard, if you skipped the installer page.
- **Options → Advanced → Plaid keys** at any time.

Choose **Sandbox** with the Sandbox secret to try the app with test banks (username `user_good`, password `pass_good`), or the Production secret for your real banks. Never paste your keys into an email, a chat, an issue or a file.

## 5. Spend your connections wisely

- Try everything with Sandbox first.
- Connect each real bank once, and on the bank's sharing screen select every account you want to track. Plaid can't add history or permissions later without a new connection.
- New account at a bank you already connected? Use **Connections → Add or remove accounts**, which uses no new connection.
- If a bank login stops working, choose **Re-login**. That repairs the existing connection and uses no new one.
- Keep a few connections in reserve for a bank that someday forces a fresh link.

## Revoking access

You can see and revoke every app that reads your bank data through Plaid at [my.plaid.com](https://my.plaid.com). After you revoke Tallyport there, the bank shows as disconnected in Tallyport. In Tallyport, **Connections → Disconnect** asks Plaid to stop sharing the bank's data. Neither gives back a Trial connection.
