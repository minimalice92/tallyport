<!-- SPDX-License-Identifier: Apache-2.0 -->
<p align="center"><img src="../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">AI access</h1>

Tallyport has a built-in, read-only server that AI apps can use to answer questions
about your money from your synced data: "how much did we spend on groceries last
month?", "when is the card due?", "what subscriptions went up?". It works with MCP
(the Model Context Protocol), so Claude Desktop, Claude Code, LM Studio, Open WebUI
and other MCP apps can connect to it. It's on by default and needs nothing else
installed.

## What it shares, and what it doesn't

**Shares** (read-only): account names, groups, banks, types and balances;
transactions (date, amount, merchant, description, category); spending totals;
card statements and due dates; loan balances and rates; recurring charges and income;
investment holdings; how fresh the data is and whether a bank needs you.

**Never shares:** your Plaid keys, bank access tokens, the database key, account
numbers (not even the last digits), or Plaid request IDs. Nothing the AI does can
change your data, move money or start a sync: the server only reads, through the
same read-only views every other consumer uses.

**You choose what it sees** in Options → AI access:

| Setting | Default | What it does |
| --- | --- | --- |
| AI access | On | Turns the server off entirely when unticked. |
| Groups the AI can see | All | Untick a group (for example Family) and its accounts, transactions, balances and totals disappear from every tool, including SQL. |
| Allow SQL | Off | Adds the `sql` tool: read-only SQL over the views. |
| HTTP server | On, this PC only | For apps that connect by URL (Open WebUI). |
| Allow other devices | Off | Lets the HTTP server answer other PCs or Docker; the token is still required. |
| Port, Regenerate token | 47815 | Change the port, or make a new token (the old one stops working at once). |

Merchant names and descriptions come from your bank. The server marks them as data,
not instructions, but a cleverly named merchant could still try to steer an AI. Use
Tallyport in a chat **without web browsing or other tools that can send data
out**, so nothing it reads can leave your PC.

## Set up an AI app

Options → AI access → **Set up an AI app** does each of these for you or copies the
right text. The steps below are what those buttons do, if you'd rather do it by hand.
`<install folder>` is where Tallyport is installed, usually
`%LOCALAPPDATA%\Programs\Tallyport`.

### Claude Desktop

1. Open `%APPDATA%\Claude\claude_desktop_config.json` (Claude Desktop: Settings →
   Developer → Edit Config). Keep a copy first.
2. Add Tallyport under `mcpServers`:

   ```json
   {
     "mcpServers": {
       "tallyport": {
         "command": "<install folder>\\tallyport-cli.exe",
         "args": ["mcp"]
       }
     }
   }
   ```

3. Quit Claude Desktop from its tray icon and start it again. Tallyport's tools appear
   under the tools button in a new chat.

### Claude Code

Run once in a terminal:

```
claude mcp add tallyport --scope user -- "<install folder>\tallyport-cli.exe" mcp
```

Then `/mcp` inside Claude Code shows it as connected.

### LM Studio

LM Studio uses the same `mcpServers` format. Open Program → Install → Edit
`mcp.json` and add the same `tallyport` entry as for Claude Desktop. Pick a model
that supports tool use.

### Open WebUI

Open WebUI connects by URL (Streamable HTTP), so it uses the HTTP server that the
Tallyport tray app runs while it's open (as a background `tallyport-cli.exe mcp-http`
process, which the tray starts and stops).

1. In Tallyport, Options → AI access: leave **HTTP server** on and click **Copy URL
   and token**.
2. In Open WebUI: Admin Settings → External Tools → add a server, type **MCP
   (Streamable HTTP)**.
3. URL: `http://127.0.0.1:47815/mcp` (or the port Options shows). Authentication:
   **Bearer**, with the token you copied.
4. **Open WebUI in Docker:** inside a container `127.0.0.1` is the container itself.
   Tick **Allow other devices** in Tallyport, then use
   `http://host.docker.internal:47815/mcp`. The token is still required. Windows may
   ask whether to allow `tallyport-cli.exe` through the firewall: allow it on private
   networks only.

### Any other MCP app

- **Apps that start a program (stdio):** command `<install folder>\tallyport-cli.exe`,
  arguments `mcp`.
- **Apps that connect by URL:** `http://127.0.0.1:47815/mcp` with the header
  `Authorization: Bearer <token>`.

## Tools

Answers are short, tab-separated tables that start with a line saying how fresh the
data is ("data as of 2026-12-01 06:00 UTC") and which filters were used. Amounts are
plain decimals in each row's currency. Different currencies are never added together.
Big answers are cut at 50 rows (up to 500 when asked) and 8,000 characters, and end
with "showing 1-50 of 312 · cursor: …" so the AI can ask for the next page or narrow
the question. Transactions count matches only up to 1,000 past the page, so a long
range shows "of 1050+" rather than an exact total; use spending for totals. Each
query stops after 2 seconds. Transactions default to the last 30
days, spending to the last 90, balance history to the last 365 (thinned to at most 60
points per account).

The catalog of views is also offered as MCP resources, for apps that read them;
`describe` gives the same text to apps that don't.

<!-- tool-reference:start (generated from the tool registry; do not edit) -->

### `status`

Start here: data age, each bank's health, any action needed.

No arguments.

### `spending`

Start here for totals: spending by category, subcategory, merchant, month, group or account (default last 90 days).

| Argument | Type | Meaning |
| --- | --- | --- |
| `from` | string | start YYYY-MM-DD |
| `to` | string | end YYYY-MM-DD |
| `by` | string | grouping: `category`, `subcategory`, `merchant`, `month`, `group`, `account` |
| `group` | string | text to match |
| `account` | string | name or key |
| `category` | string | text to match |
| `merchant` | string | text to match |
| `limit` | integer | rows, default 50, max 500 |
| `cursor` | string | from a capped result |

### `accounts`

Accounts with group, bank, type, latest balance, currency.

| Argument | Type | Meaning |
| --- | --- | --- |
| `group` | string | text to match |

### `transactions`

Matching transactions, newest first (default last 30 days). For drilling down.

| Argument | Type | Meaning |
| --- | --- | --- |
| `from` | string | start YYYY-MM-DD |
| `to` | string | end YYYY-MM-DD |
| `account` | string | name or key |
| `group` | string | text to match |
| `category` | string | text to match |
| `merchant` | string | text to match |
| `text` | string | search name and merchant |
| `min` | string | smallest size, e.g. 100 |
| `max` | string | largest size |
| `direction` | string | money in or out: `in`, `out` |
| `pending` | boolean | pending only |
| `fields` | string | comma list from: date,account,amount,cur,merchant,name,category,code,channel,group,bank,id |
| `limit` | integer | rows, default 50, max 500 |
| `cursor` | string | from a capped result |

### `balances_history`

Balance per account over time, at most 60 points each (default last 365 days).

| Argument | Type | Meaning |
| --- | --- | --- |
| `account` | string | name or key |
| `group` | string | text to match |
| `from` | string | start YYYY-MM-DD |
| `to` | string | end YYYY-MM-DD |

### `cards_and_loans`

Cards: statement, minimum due, due date, APR. Loans: balance, rate, next payment.

| Argument | Type | Meaning |
| --- | --- | --- |
| `group` | string | text to match |

### `recurring`

Recurring charges and income: frequency, amounts, next date, price changes.

| Argument | Type | Meaning |
| --- | --- | --- |
| `direction` | string | money in or out: `in`, `out` |
| `account` | string | name or key |
| `group` | string | text to match |
| `limit` | integer | rows, default 50, max 500 |
| `cursor` | string | from a capped result |

### `investments`

Holdings and value by account.

| Argument | Type | Meaning |
| --- | --- | --- |
| `account` | string | name or key |
| `group` | string | text to match |
| `limit` | integer | rows, default 50, max 500 |
| `cursor` | string | from a capped result |

### `describe`

What a view or column means. No name lists the views.

| Argument | Type | Meaning |
| --- | --- | --- |
| `name` | string | view or view.column |

### `sql`

Read-only SQLite SELECT over the v_* views only. 2 s limit.

Offered only when **Allow SQL** is on (it is off by default).

| Argument | Type | Meaning |
| --- | --- | --- |
| `query` | string | one SELECT (required) |
| `limit` | integer | rows, default 50, max 500 |
| `cursor` | string | from a capped result |

<!-- tool-reference:end -->

## Example questions

| Ask | Tool the AI uses |
| --- | --- |
| Is my data up to date? Does any bank need me? | `status` |
| What did we spend last month, by category? | `spending` |
| Which merchants did I spend the most at this year? | `spending` (`by: merchant`) |
| How has our grocery spending changed month by month? | `spending` (`by: month`, `category: groceries`) |
| How much did the Family group spend in November? | `spending` (`group: Family`) |
| What are my account balances? | `accounts` |
| Show every transaction over $500 in the last three months. | `transactions` (`min: 500`) |
| What did I buy at Costco in October? | `transactions` (`merchant: Costco`) |
| Find the refund from the airline. | `transactions` (`text: airline`, `direction: in`) |
| What's still pending on the credit card? | `transactions` (`pending: true`) |
| How has my savings balance changed this year? | `balances_history` |
| When is the card due and what's the minimum? | `cards_and_loans` |
| What are my subscriptions, and did any go up? | `recurring` |
| What's in my IRA and what's it worth? | `investments` |
| What does "amount" mean in the spending data? | `describe` |

## Troubleshooting

| What you see | What to do |
| --- | --- |
| The AI app says the server failed to start, or Tallyport's tools don't appear. | Check the path in the app's config points at `tallyport-cli.exe` and the argument is `mcp`. Restart the AI app completely (from its tray icon). The server logs to `%LOCALAPPDATA%\tallyport\logs\cli.log`. |
| "Tallyport needs attention: open the app." | The data or its key can't be read: for example after a Windows password reset, a restore, or before the first sync. Open Tallyport; it says what's needed. |
| "Tallyport is updating the data right now." | A sync is writing. Ask again in a minute. |
| "data is 2 days old: open the app to sync" | The scheduled syncs haven't run (PC off, or a bank needs you). Open Tallyport and sync. |
| "The data was written by a newer version of Tallyport." | Update Tallyport on this PC. |
| "AI access is turned off" | Options → AI access → tick **AI access**. |
| "The sql tool is off" | Options → AI access → tick **Allow SQL**, or let the AI use the other tools. |
| Open WebUI: 401 or "unauthorized" | The token is missing or old. Copy it again from Options (Regenerate token makes the old one stop working). |
| Open WebUI: can't connect | The tray app must be running, with **HTTP server** on. If the port was taken, Tallyport moved to the next free one: copy the URL again from Options. |
| Open WebUI: requests are refused (503) for a while | The HTTP server answers 16 requests at once and gives each up to 30 seconds, so any program on this PC can hold all 16 slots for 30 s at a time. On loopback this is accepted: the AI app's requests are refused until that program stops. Close what's flooding the port, or ask again shortly. |
| Open WebUI in Docker can't connect | Tick **Allow other devices**, use `host.docker.internal` instead of `127.0.0.1`, and allow Tallyport through the Windows firewall on private networks. |
| An account or group is missing from the answers | It may be hidden: Options → AI access → Groups the AI can see. Accounts you excluded from syncing aren't shown either. |
