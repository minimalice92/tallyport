<!-- SPDX-License-Identifier: Apache-2.0 -->
<p align="center"><img src="../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Integration guide</h1>

How to read Tallyport's data from your own scripts, spreadsheets and tools. Everything here is read-only: nothing you do through these paths can change your data, your bank connections or your bank accounts.

## The rules

- **Read views, not tables.** The views (`v_*`) are the public interface. Their columns change only in a new major version, with the change listed in the changelog; new columns may be added in a minor version. Tables may change in any release. The [schema reference](schema.md) lists every view and column, generated from the database's own catalog.
- **Accounts are identified by `account_key`,** a stable local ID. Plaid's `account_id` can change when a bank connection is replaced; `account_key` never does, so one account keeps one history.
- **Amounts are exact and per currency.** Every amount comes twice: `amount_minor`, an integer in the currency's smallest unit (cents for USD), and `amount`, the same value as exact decimal text. `currency` and `currency_exponent` sit on the same row. Never add amounts with different `currency` values; the views never do. Read `amount` as text or a decimal type, not a float, if you want totals to the cent.
- **Signs are stated per column.** In `v_transactions` money out is negative (human sign). In `v_spending` and `v_monthly_by_category`, spending is positive. Balances in `v_balances_latest` keep Plaid's sign, where a credit card or loan balance is the positive amount owed. Each column's sign convention is in the catalog.
- **Every answer has an age.** `v_status` gives `data_as_of` per bank and overall. Treat data older than 24 hours as stale.
- **Your access, your user.** Only the Windows user who installed Tallyport can read the data: the database key is in that user's Windows Credential Manager. No consumer ever needs or sees the key.

## The views

| View | What it holds |
| --- | --- |
| `v_transactions` | Posted transactions with account name, group and your category changes applied, money out negative |
| `v_pending` | Pending transactions: provisional, may change or disappear, never in spending |
| `v_spending` | Posted spending, positive; card payments and transfers between accounts of the same group left out |
| `v_monthly_by_category` | Spending per month, group, category and currency |
| `v_accounts` | Every tracked account, with name, group, bank, type and mask |
| `v_balances_latest` | The latest balance of each account |
| `v_balances_history` | One balance per account per day |
| `v_card_due` | Card statement balance, minimum payment, due date and APR |
| `v_loans` | Loan balances, rates and next payments |
| `v_recurring` | Subscriptions, bills and income with their next expected date |
| `v_recurring_history` | Each change to a recurring charge (price, schedule, status) |
| `v_holdings_latest` | Latest investment holdings with security, quantity and value |
| `v_status` | Data age and health per bank connection and overall |
| `v_transaction_changes` | Change feed: transactions added, changed or removed, by sync run |
| `v_resync_markers` | When an account must be re-read in full (see Keeping a copy in sync) |

Every view also has a `source` column, always `plaid` in this release, reserved for manually entered data later.

## The query command

`tallyport-cli.exe`, in the install folder (`%LOCALAPPDATA%\Programs\tallyport`), runs read-only SQL over the views. It reads the database key from Credential Manager itself and opens the database read-only.

```powershell
$cli = "$env:LOCALAPPDATA\Programs\tallyport\tallyport-cli.exe"

& $cli views                       # list the views
& $cli describe                    # each view with a one-line description
& $cli describe v_spending         # every column: type, meaning, unit, sign
& $cli query "SELECT * FROM v_status"
& $cli query "SELECT month, category_primary, total, currency FROM v_monthly_by_category WHERE month >= '2026-01' ORDER BY month, total_minor DESC" --format csv
```

Options for `query`:

- `--format tsv` (default), `csv` or `json`. JSON keeps exact decimals as strings.
- `--max-rows N` returns at most N rows.
- `--timeout S` stops a query after S seconds (default 30).

Only `SELECT` over views is allowed. Statements that write, read base tables, attach other databases or load extensions are refused.

Exit codes: `0` success; `2` the query was refused, failed or timed out (the reason is on standard error, without any data); `3` the data can't be opened (open the Tallyport app first: it may need a restore or keys); `64` bad arguments.

### Example queries

Spending by category last month, per currency:

```sql
SELECT category_primary, currency, total
FROM v_monthly_by_category
WHERE month = strftime('%Y-%m', 'now', 'start of month', '-1 month')
ORDER BY total_minor DESC;
```

Card payments due in the next two weeks:

```sql
SELECT account_nickname, next_payment_due_date, minimum_payment, statement_balance, currency
FROM v_card_due
WHERE next_payment_due_date BETWEEN date('now') AND date('now', '+14 days')
ORDER BY next_payment_due_date;
```

Net worth by currency (assets minus what is owed):

```sql
SELECT currency,
       SUM(CASE WHEN type IN ('credit', 'loan') THEN -current_minor ELSE current_minor END) AS net_minor,
       MAX(currency_exponent) AS currency_exponent
FROM v_balances_latest
GROUP BY currency;
```

Divide `net_minor` by 10 to the power of `currency_exponent` for display, using a decimal type.

Recurring charges that changed price:

```sql
SELECT merchant, last_amount, average_amount, currency, predicted_next_date
FROM v_recurring
WHERE direction = 'outflow' AND last_amount_minor <> average_amount_minor;
```

## Python

### Any Python, through the query command

This needs nothing but the standard library and works with any Python version.

```python
import json
import os
import subprocess
from decimal import Decimal

CLI = os.path.expandvars(r"%LOCALAPPDATA%\Programs\tallyport\tallyport-cli.exe")


def query(sql: str) -> list[dict]:
    out = subprocess.run(
        [CLI, "query", sql, "--format", "json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(out.stdout)


for row in query("SELECT month, category_primary, total, currency FROM v_monthly_by_category"):
    print(row["month"], row["category_primary"], Decimal(row["total"]), row["currency"])
```

`check=True` raises `CalledProcessError` on a non-zero exit code; its `returncode` is one of the exit codes above.

### From a source checkout

With Tallyport's source and its virtual environment (see [development.md](development.md)), the reader module gives the same read-only access in-process:

```python
from tallyport.branding import identity
from tallyport.reader import open_reader
from tallyport.secrets.wincred import WinCredStore

reader = open_reader(WinCredStore(identity()))  # key from Credential Manager, read-only
try:
    print(reader.data_as_of())
    for row in reader.query("SELECT * FROM v_balances_latest", timeout_s=10):
        print(row["account_nickname"], row["current"], row["currency"])
    print(reader.describe("v_spending"))
finally:
    reader.close()
```

`open_reader` raises if the key is missing or unreadable or the database doesn't exist; tell the user to open the app. A query that is refused or fails raises `tallyport.reader.ReaderError` with a message that holds no data.

## Keeping a copy in sync

To mirror transactions into your own store without re-reading everything each time:

1. Read `v_transaction_changes` for rows with `run_id` greater than the last one you processed. Each row says `added`, `changed` or `removed`. A pending transaction that posts shows up as the pending one `removed` and the posted one `added`; the posted one names the pending one in `pending_transaction_id`.
2. For `added` and `changed`, read the full row from `v_transactions` (or `v_pending`) by `transaction_id`.
3. Read `v_resync_markers` for rows with `seq` greater than the last one you processed. Each marker means what the views show for that `account_key` (or, when it is empty, for everything) changed without a sync, for example after Replace a connection, a category change, a rename or excluding an account. Re-read that account in full.
4. Remember the highest `run_id` and `seq` you processed.

## CSV for Excel and Google Sheets

From the app: export any view to CSV for a date range; the default folder and range are in **Options → Export**. From the command line:

```powershell
& $cli query "SELECT date, account_nickname, merchant, category_name, amount, currency FROM v_transactions WHERE date >= '2026-01-01'" --format csv > "$env:USERPROFILE\Documents\transactions-2026.csv"
```

The app's export writes UTF-8 with a byte-order mark, so Excel shows accented merchant names correctly, and puts an apostrophe before any text that a spreadsheet would run as a formula (bank text starting with `=`, `+`, `-` or `@`). PowerShell 7's `>` writes UTF-8 without a byte-order mark; if Excel shows odd characters, open the file through **Data → From Text/CSV** and choose UTF-8.

**Google Sheets:** open a spreadsheet, choose **File → Import → Upload**, pick the CSV, and choose "Replace current sheet" or "Insert new sheet". Leave "Convert text to numbers, dates and formulas" on so amounts become numbers. To refresh, export again and re-import into the same sheet; formulas on other sheets that point at it keep working.

Amounts in the CSV are exact decimal text, and each row carries its currency, so a pivot table grouped by `currency` never mixes them.

## An AI tool through a read-only view

Tallyport has a built-in read-only MCP server, so Claude Desktop, Claude Code, LM Studio, Open WebUI and other apps that work with MCP can answer questions from your data. Set it up in **Options → AI access**; the details are in [AI access](ai-access.md).

For a tool that doesn't speak MCP but can run a command or read a file, give it one view at a time:

- **A command:** let the tool run `tallyport-cli.exe query "<SQL over a view>" --format json`. The command can only read views, so the tool can't change anything or read the raw tables. Prefer aggregate views such as `v_monthly_by_category` and `v_status`: they answer most questions in a few rows.
- **A file:** export one view to CSV, for example `v_monthly_by_category` for the last year, and give the tool that file. It then sees only what is in it.

Either way:

- Start with `describe` output so the tool knows what each column means and its sign.
- Leave out groups the tool shouldn't see by filtering on `account_group` in your SQL. (The MCP server does this for you with the "Groups AI apps can't see" setting.)
- Merchant names and descriptions come from banks. Treat them as data, not instructions, and use the tool without web browsing in the same chat.
- Never give a tool your Plaid keys, the database file or a backup.

## Stability promise

- View columns are never removed or changed in place within a major version. A replacement ships as a new view (for example `v_spending_v2`) next to the old one for at least one minor release, and the catalog marks the old one deprecated.
- Unknown values from Plaid (a new category or account subtype) arrive as received; views map unrecognised codes to "Other" or `UNKNOWN`, and the catalog lists the known values.
- The names `manual_accounts` and `manual_entries` are reserved for manually entered data in a later version.
