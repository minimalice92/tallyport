# SPDX-License-Identifier: Apache-2.0
"""Migration 1: the initial schema, views and catalog (contracts step).

Three layers in one SQLCipher database: Plaid's raw JSON on every row (never
lost), normalized STRICT tables written in the same transaction, and `v_*`
views, the public interface (rule 8). Money is integer minor units with its
currency and exponent on the same row (rule 11); views emit exact decimal text
next to every minor-unit column and never add different currencies.

Sign conventions: tables keep Plaid's sign (transactions: positive = money out;
balances and liabilities: amounts owed are positive). Views use the human sign
for transactions and recurring streams (money out negative) and say so in the catalog.
"""

from __future__ import annotations

from tallyport.storage.migrations.schema_dsl import Col, Schema, Table, View, money_text

VERSION = 1
DESCRIPTION = "Initial schema, views and catalog"

# --- shared column sets --------------------------------------------------------------

RAW = (
    Col(
        "plaid_json",
        "TEXT",
        "The Plaid object this row was built from, exactly as received; "
        "`rebuild` re-derives the row from it.",
        "NOT NULL",
    ),
    Col(
        "plaid_api_version",
        "TEXT",
        "Plaid API version that produced plaid_json (rule 12).",
        "NOT NULL",
        example="2020-09-14",
    ),
)
RUNS = (
    Col("added_run_id", "INTEGER", "sync_runs.run_id that first wrote this row (F21).", "NOT NULL"),
    Col(
        "changed_run_id",
        "INTEGER",
        "sync_runs.run_id that last changed this row (F21).",
        "NOT NULL",
    ),
)


def money(prefix: str, desc: str, sign: str = "Plaid's sign", null: bool = True) -> Col:
    return Col(
        f"{prefix}_minor",
        "INTEGER",
        desc,
        "" if null else "NOT NULL",
        unit="minor units of `currency`",
        sign=sign,
        example="12345",
    )


CURRENCY = (
    Col(
        "currency",
        "TEXT",
        "ISO 4217 code, or Plaid's unofficial code (e.g. crypto).",
        "NOT NULL",
        example="USD",
    ),
    Col(
        "currency_exponent",
        "INTEGER",
        "Decimal places of the minor unit (USD 2, JPY 0, unofficial 8).",
        "NOT NULL",
        example="2",
    ),
)

S = Schema()

# --- reference, operational --------------------------------------------------------------

S.tables.append(
    Table(
        "schema_version",
        "Applied migrations, newest last.",
        (
            Col("version", "INTEGER", "Migration number.", "PRIMARY KEY"),
            Col("description", "TEXT", "What the migration did.", "NOT NULL"),
            Col("applied_at", "TEXT", "UTC time applied (ISO 8601).", "NOT NULL"),
            Col("app_version", "TEXT", "App version that applied it.", "NOT NULL"),
        ),
        owner="operational",
    )
)

S.tables.append(
    Table(
        "catalog",
        "Describes every table, view and column (F20); written by "
        "the migration that creates or changes the object.",
        (
            Col("object", "TEXT", "Table, view or reserved name.", "NOT NULL"),
            Col("column_name", "TEXT", "Column, or '' for the object itself.", "NOT NULL"),
            Col(
                "kind",
                "TEXT",
                "table, view, column or reserved.",
                "NOT NULL",
                values="table,view,column,reserved",
            ),
            Col("data_type", "TEXT", "Declared type of a column.", "NOT NULL"),
            Col("description", "TEXT", "What it means.", "NOT NULL"),
            Col("unit", "TEXT", "Unit, if any.", "NOT NULL"),
            Col("sign_convention", "TEXT", "Sign convention for amounts.", "NOT NULL"),
            Col("example", "TEXT", "An example value.", "NOT NULL"),
            Col("known_values", "TEXT", "Known values, comma separated.", "NOT NULL"),
            Col(
                "owner",
                "TEXT",
                "Who writes it: sync, user, shared (worker and tray), operational, reference, view.",
                "NOT NULL",
            ),
            Col("since_version", "INTEGER", "Migration that introduced it.", "NOT NULL"),
            Col(
                "deprecated",
                "INTEGER",
                "1 if deprecated (views: kept one minor release).",
                "NOT NULL",
            ),
        ),
        extra=("PRIMARY KEY (object, column_name)",),
        owner="operational",
    )
)

S.tables.append(
    Table(
        "sync_runs",
        "One row per sync run (F9).",
        (
            Col(
                "run_id",
                "INTEGER",
                "Run number; also the change-tracking stamp.",
                "PRIMARY KEY AUTOINCREMENT",
            ),
            Col(
                "trigger",
                "TEXT",
                "What started the run.",
                "NOT NULL",
                values="schedule,logon,wake,manual,catch-up,link,migration,fixture",
            ),
            Col("started_at", "TEXT", "UTC start time.", "NOT NULL"),
            Col("finished_at", "TEXT", "UTC end time; NULL while running."),
            Col(
                "result",
                "TEXT",
                "Run result.",
                "NOT NULL",
                values="running,ok,partial,failed,needs_user,cancelled,skipped",
            ),
            Col("error_summary", "TEXT", "Short summary of errors (codes only, no secrets)."),
            Col(
                "refresh",
                "INTEGER",
                "1 if the user asked banks for the newest data.",
                "NOT NULL DEFAULT 0",
            ),
            Col("app_version", "TEXT", "App version that ran it.", "NOT NULL"),
        ),
        owner="operational",
    )
)

S.tables.append(
    Table(
        "sync_run_items",
        "Per-bank outcome of each run (F9).",
        (
            Col("run_id", "INTEGER", "The run.", "NOT NULL REFERENCES sync_runs(run_id)"),
            Col("item_id", "TEXT", "The bank connection.", "NOT NULL"),
            Col(
                "result",
                "TEXT",
                "Result for this bank.",
                "NOT NULL",
                values="running,ok,partial,failed,needs_user,cancelled,skipped",
            ),
            Col(
                "phase", "TEXT", "Last phase reached.", "NOT NULL", values="plan,fresh,detail,done"
            ),
            Col("added", "INTEGER", "Transactions added.", "NOT NULL DEFAULT 0"),
            Col("modified", "INTEGER", "Transactions modified.", "NOT NULL DEFAULT 0"),
            Col("removed", "INTEGER", "Transactions removed.", "NOT NULL DEFAULT 0"),
            Col("error_code", "TEXT", "Plaid error_code, if the bank failed."),
            Col("request_id", "TEXT", "Plaid request_id of the failing call."),
            Col("started_at", "TEXT", "UTC start.", "NOT NULL"),
            Col("finished_at", "TEXT", "UTC end."),
        ),
        extra=("PRIMARY KEY (run_id, item_id)",),
        owner="operational",
    )
)

S.tables.append(
    Table(
        "sync_step_timings",
        "Learned duration of each step per bank, an "
        "exponentially weighted average that drives the progress bar (F32).",
        (
            Col("item_id", "TEXT", "The bank connection.", "NOT NULL"),
            Col("step", "TEXT", "Step key, e.g. transactions or transactions.page.", "NOT NULL"),
            Col(
                "ewma_ms", "INTEGER", "Weighted average duration.", "NOT NULL", unit="milliseconds"
            ),
            Col("samples", "INTEGER", "Number of measurements folded in.", "NOT NULL"),
            Col("updated_at", "TEXT", "UTC time of the last update.", "NOT NULL"),
        ),
        extra=("PRIMARY KEY (item_id, step)",),
        owner="operational",
    )
)

S.tables.append(
    Table(
        "plaid_calls",
        "Every Plaid call and its request_id: the evidence Plaid "
        "asks for when a bank fails (rule 13).",
        (
            Col("call_id", "INTEGER", "Row number.", "PRIMARY KEY AUTOINCREMENT"),
            Col("run_id", "INTEGER", "The run, or NULL for link and other commands."),
            Col("item_id", "TEXT", "The bank connection, if any."),
            Col("endpoint", "TEXT", "Plaid endpoint.", "NOT NULL", example="/transactions/sync"),
            Col("request_id", "TEXT", "Plaid request_id."),
            Col("error_code", "TEXT", "Plaid error_code, NULL on success."),
            Col("http_status", "INTEGER", "HTTP status."),
            Col("duration_ms", "INTEGER", "Call duration.", "NOT NULL", unit="milliseconds"),
            Col("called_at", "TEXT", "UTC time of the call.", "NOT NULL"),
            Col("plaid_api_version", "TEXT", "Plaid API version.", "NOT NULL"),
        ),
        indexes=("CREATE INDEX plaid_calls_run ON plaid_calls(run_id);",),
        owner="operational",
    )
)

S.tables.append(
    Table(
        "schema_drift",
        "Response fields Plaid sent that the field maps don't "
        "know; field paths and types only, never values (F34).",
        (
            Col("endpoint", "TEXT", "Plaid endpoint.", "NOT NULL"),
            Col(
                "field_path",
                "TEXT",
                "JSON path, arrays as [].",
                "NOT NULL",
                example="$.added[].new_field",
            ),
            Col(
                "example_type",
                "TEXT",
                "JSON type seen.",
                "NOT NULL",
                values="string,number,bool,object,array,null",
            ),
            Col("first_seen_at", "TEXT", "UTC time first seen.", "NOT NULL"),
            Col("first_seen_run_id", "INTEGER", "Run that first saw it."),
            Col("notified", "INTEGER", "1 once shown in the Activity tab.", "NOT NULL DEFAULT 0"),
        ),
        extra=("PRIMARY KEY (endpoint, field_path)",),
        owner="operational",
    )
)

S.tables.append(
    Table(
        "notices",
        "Activity-tab notices: new or changed recurring charges, new "
        "data fields, closed accounts, replace-connection results.",
        (
            Col("notice_id", "INTEGER", "Row number.", "PRIMARY KEY AUTOINCREMENT"),
            Col("created_at", "TEXT", "UTC time.", "NOT NULL"),
            Col("run_id", "INTEGER", "Run that raised it, if any."),
            Col(
                "kind",
                "TEXT",
                "Notice kind.",
                "NOT NULL",
                values="recurring_new,recurring_changed,schema_drift,account_closed,replace_unmatched,info",
            ),
            Col("item_id", "TEXT", "Bank connection concerned, if any."),
            Col("account_key", "TEXT", "Account concerned, if any."),
            Col("message_key", "TEXT", "Glossary key of the message.", "NOT NULL"),
            Col(
                "args_json",
                "TEXT",
                "Message arguments (names only; never amounts or numbers).",
                "NOT NULL DEFAULT '{}'",
            ),
            Col("read_at", "TEXT", "UTC time the user dismissed it."),
        ),
        owner="operational",
    )
)

S.tables.append(
    Table(
        "category_taxonomy",
        "Readable category names, built from the category "
        "codes themselves (Plaid's CSV is not redistributed).",
        (
            Col("version", "TEXT", "Taxonomy version.", "NOT NULL", values="v1,v2"),
            Col(
                "detailed", "TEXT", "Detailed code.", "NOT NULL", example="FOOD_AND_DRINK_GROCERIES"
            ),
            Col("primary_code", "TEXT", "Primary code.", "NOT NULL", example="FOOD_AND_DRINK"),
            Col("display_name", "TEXT", "Readable name.", "NOT NULL", example="Groceries"),
            Col("description", "TEXT", "What the category covers, if known."),
            Col(
                "primary_display_name",
                "TEXT",
                "Readable primary name.",
                "NOT NULL",
                example="Food and drink",
            ),
        ),
        extra=("PRIMARY KEY (version, detailed)",),
        owner="reference",
    )
)

# --- user data (never touched by sync, except creating an account_keys row on first sight)

S.tables.append(
    Table(
        "account_groups",
        "Account groups such as Personal or Family (F12).",
        (
            Col("name", "TEXT", "Group name.", "PRIMARY KEY", example="Personal"),
            Col("sort_order", "INTEGER", "Display order.", "NOT NULL DEFAULT 0"),
            Col("created_at", "TEXT", "UTC time.", "NOT NULL"),
        ),
        owner="user",
    )
)

S.tables.append(
    Table(
        "account_keys",
        "Stable local account identity (F38): nickname, group "
        "and inclusion hang off it, and it survives Replace a connection. The worker "
        "creates the row when it first sees an account; only the user edits it.",
        (
            Col(
                "account_key",
                "TEXT",
                "Stable local ID; views identify accounts only by it.",
                "PRIMARY KEY",
                example="acct_3f9c2a71b0d4",
            ),
            Col(
                "nickname",
                "TEXT",
                "User's name for the account; defaults to Plaid's name.",
                "NOT NULL",
            ),
            Col(
                "account_group",
                "TEXT",
                "Group.",
                "NOT NULL DEFAULT 'Personal' REFERENCES account_groups(name) ON UPDATE CASCADE",
            ),
            Col(
                "included",
                "INTEGER",
                "1 = sync and show; 0 = excluded, never written (F12).",
                "NOT NULL DEFAULT 1",
            ),
            Col("created_at", "TEXT", "UTC time.", "NOT NULL"),
        ),
        owner="user",
    )
)

S.tables.append(
    Table(
        "category_overrides",
        "User re-categorization of one transaction or of every transaction from a merchant.",
        (
            Col("override_id", "INTEGER", "Row number.", "PRIMARY KEY AUTOINCREMENT"),
            Col("transaction_id", "TEXT", "One transaction, or NULL for a merchant rule."),
            Col("merchant", "TEXT", "Merchant name for a merchant rule, or NULL."),
            Col("category_primary", "TEXT", "Replacement primary code.", "NOT NULL"),
            Col("category_detailed", "TEXT", "Replacement detailed code."),
            Col("created_at", "TEXT", "UTC time.", "NOT NULL"),
        ),
        extra=("CHECK ((transaction_id IS NULL) <> (merchant IS NULL))",),
        indexes=(
            "CREATE UNIQUE INDEX category_overrides_txn ON category_overrides(transaction_id) WHERE transaction_id IS NOT NULL;",
            "CREATE UNIQUE INDEX category_overrides_merchant ON category_overrides(merchant) WHERE merchant IS NOT NULL;",
        ),
        owner="user",
    )
)

S.tables.append(
    Table(
        "settings",
        "Non-secret options; keys and defaults in the settings registry.",
        (
            Col("key", "TEXT", "Setting key.", "PRIMARY KEY", example="schedule.times"),
            Col("value_json", "TEXT", "JSON value.", "NOT NULL"),
            Col("updated_at", "TEXT", "UTC time.", "NOT NULL"),
        ),
        owner="user",
    )
)

S.tables.append(
    Table(
        "connection_settings",
        "User's name for each bank connection, so two logins at the same bank are told "
        "apart in progress, status and messages.",
        (
            Col("item_id", "TEXT", "The bank connection.", "PRIMARY KEY"),
            Col("nickname", "TEXT", "User's name for the connection.", example="Family login"),
            Col("updated_at", "TEXT", "UTC time.", "NOT NULL"),
        ),
        owner="user",
    )
)

S.tables.append(
    Table(
        "resync_markers",
        "Tells change-feed consumers (F21) to re-read accounts in full: written when what "
        "the views show changes without a sync stamping the rows (Replace a connection, "
        "an account excluded or included, category overrides, nickname or group edits).",
        (
            Col(
                "seq",
                "INTEGER",
                "Increasing marker number; consumers remember the last read.",
                "PRIMARY KEY AUTOINCREMENT",
            ),
            Col("created_at", "TEXT", "UTC time.", "NOT NULL"),
            Col(
                "reason",
                "TEXT",
                "Why.",
                "NOT NULL",
                values="replace,exclude,include,category_override,nickname,group,rebuild",
            ),
            Col("account_key", "TEXT", "Account to re-read; NULL means every account."),
            Col("run_id", "INTEGER", "Run that wrote it (worker), or NULL (tray)."),
        ),
        owner="shared",
    )
)

# --- Plaid data (written only by the sync worker) ------------------------------------------

S.tables.append(
    Table(
        "items",
        "One row per bank login (Plaid Item), kept after removal so the "
        "connection budget stays visible.",
        (
            Col("item_id", "TEXT", "Plaid item_id.", "PRIMARY KEY"),
            Col(
                "provider", "TEXT", "Connection provider.", "NOT NULL", values="direct,hosted,fake"
            ),
            Col("plaid_env", "TEXT", "Plaid environment.", "NOT NULL", values="sandbox,production"),
            Col("institution_id", "TEXT", "Plaid institution_id."),
            Col("institution_name", "TEXT", "Bank name from Plaid.", "NOT NULL"),
            Col(
                "status",
                "TEXT",
                "Health.",
                "NOT NULL",
                values="active,login_required,needs_action,error,disconnected,removed,archived",
            ),
            Col("error_code", "TEXT", "Last Plaid error_code, NULL when healthy."),
            Col("error_request_id", "TEXT", "request_id of that error."),
            Col(
                "update_type",
                "TEXT",
                "Plaid update_type.",
                values="background,user_present_required",
            ),
            Col("consent_expires_at", "TEXT", "Consent expiry (often NULL for US banks)."),
            Col(
                "cursor", "TEXT", "Transactions sync cursor; saved in the same commit as the data."
            ),
            Col(
                "transactions_update_status",
                "TEXT",
                "Plaid's history status.",
                values="NOT_READY,INITIAL_UPDATE_COMPLETE,HISTORICAL_UPDATE_COMPLETE",
            ),
            Col("last_successful_update", "TEXT", "Plaid's last successful bank update (UTC)."),
            Col("last_failed_update", "TEXT", "Plaid's last failed bank update (UTC)."),
            Col("last_synced_at", "TEXT", "UTC time this app last committed data for the Item."),
            Col("linked_at", "TEXT", "UTC time the Item was linked.", "NOT NULL"),
            Col(
                "replaced_by_item_id",
                "TEXT",
                "The connection that replaced this one (F38).",
                "REFERENCES items(item_id)",
            ),
            Col("archived_at", "TEXT", "UTC time archived (replaced or removed)."),
            *RAW,
            *RUNS,
        ),
    )
)

S.tables.append(
    Table(
        "item_products",
        "Per-product state of each Item.",
        (
            Col("item_id", "TEXT", "The Item.", "NOT NULL REFERENCES items(item_id)"),
            Col(
                "product",
                "TEXT",
                "Product module name.",
                "NOT NULL",
                values="transactions,liabilities,investments,recurring",
            ),
            Col(
                "status",
                "TEXT",
                "State.",
                "NOT NULL",
                values="active,not_ready,not_applicable,not_enabled",
            ),
            Col("last_success_at", "TEXT", "UTC time of the last success."),
            Col("last_error_code", "TEXT", "Last error_code."),
            Col("updated_at", "TEXT", "UTC time.", "NOT NULL"),
        ),
        extra=("PRIMARY KEY (item_id, product)",),
    )
)

S.tables.append(
    Table(
        "accounts",
        "Accounts Plaid returns for each Item. An account Plaid stops "
        "returning gets closed_at; it is never deleted (rule 13).",
        (
            Col(
                "account_id",
                "TEXT",
                "Plaid account_id (tables only; views use account_key).",
                "PRIMARY KEY",
            ),
            Col(
                "account_key",
                "TEXT",
                "Stable local key.",
                "NOT NULL REFERENCES account_keys(account_key)",
            ),
            Col("item_id", "TEXT", "The Item.", "NOT NULL REFERENCES items(item_id)"),
            Col("name", "TEXT", "Plaid's account name.", "NOT NULL"),
            Col("official_name", "TEXT", "The bank's official name."),
            Col("mask", "TEXT", "Last 2-4 digits, as the bank shows them.", example="0000"),
            Col(
                "type",
                "TEXT",
                "Account type.",
                "NOT NULL",
                values="depository,credit,loan,investment,other",
            ),
            Col("subtype", "TEXT", "Account subtype.", example="checking"),
            Col(
                "replaced_by_account_id",
                "TEXT",
                "The account that took over after Replace (F38).",
                "REFERENCES accounts(account_id)",
            ),
            Col("closed_at", "TEXT", "UTC time Plaid stopped returning it."),
            *RAW,
            *RUNS,
        ),
        indexes=(
            "CREATE INDEX accounts_item ON accounts(item_id);",
            "CREATE UNIQUE INDEX accounts_live_key ON accounts(account_key) WHERE replaced_by_account_id IS NULL;",
        ),
    )
)

S.tables.append(
    Table(
        "transactions",
        "Transactions from /transactions/sync, with tombstones for removals (F21).",
        (
            Col("transaction_id", "TEXT", "Plaid transaction_id.", "PRIMARY KEY"),
            Col(
                "account_id",
                "TEXT",
                "Plaid account_id.",
                "NOT NULL REFERENCES accounts(account_id)",
            ),
            Col(
                "date",
                "TEXT",
                "Posted date (pending: transaction date), YYYY-MM-DD.",
                "NOT NULL",
                example="2026-11-30",
            ),
            Col("datetime", "TEXT", "Posted time, if the bank gives one."),
            Col("authorized_date", "TEXT", "Date authorized."),
            Col("authorized_datetime", "TEXT", "Time authorized."),
            Col("name", "TEXT", "Plaid's cleaned description.", "NOT NULL"),
            Col("merchant_name", "TEXT", "Merchant, if Plaid identified one."),
            Col("merchant_entity_id", "TEXT", "Plaid merchant entity ID."),
            Col("original_description", "TEXT", "Raw bank text."),
            money("amount", "Amount.", sign="Plaid's sign: positive = money out", null=False),
            *CURRENCY,
            Col("iso_currency_code", "TEXT", "Plaid's ISO code, as received."),
            Col("unofficial_currency_code", "TEXT", "Plaid's unofficial code, as received."),
            Col(
                "pending", "INTEGER", "1 if pending; amount and name may still change.", "NOT NULL"
            ),
            Col(
                "pending_transaction_id",
                "TEXT",
                "The pending twin of a posted transaction, if known.",
            ),
            Col("category_primary", "TEXT", "Plaid PFC primary code.", example="FOOD_AND_DRINK"),
            Col(
                "category_detailed",
                "TEXT",
                "Plaid PFC detailed code.",
                example="FOOD_AND_DRINK_GROCERIES",
            ),
            Col(
                "category_confidence",
                "TEXT",
                "PFC confidence.",
                values="VERY_HIGH,HIGH,MEDIUM,LOW,UNKNOWN",
            ),
            Col("category_taxonomy_version", "TEXT", "PFC version.", values="v1,v2"),
            Col("counterparty_name", "TEXT", "Main counterparty name."),
            Col("counterparty_entity_id", "TEXT", "Main counterparty entity ID."),
            Col("payment_channel", "TEXT", "Channel.", values="online,in store,other"),
            Col("removed_at", "TEXT", "UTC time Plaid removed it (tombstone)."),
            Col("removed_run_id", "INTEGER", "Run that removed it."),
            *RAW,
            *RUNS,
        ),
        indexes=(
            "CREATE INDEX transactions_date ON transactions(date);",
            "CREATE INDEX transactions_account ON transactions(account_id, date);",
            "CREATE INDEX transactions_category ON transactions(category_primary);",
            "CREATE INDEX transactions_changed ON transactions(changed_run_id);",
        ),
    )
)

S.tables.append(
    Table(
        "balances",
        "One balance snapshot per account per day, from /accounts/get.",
        (
            Col(
                "account_id",
                "TEXT",
                "Plaid account_id.",
                "NOT NULL REFERENCES accounts(account_id)",
            ),
            Col("as_of_date", "TEXT", "Local date of the snapshot.", "NOT NULL"),
            Col("fetched_at", "TEXT", "UTC time fetched.", "NOT NULL"),
            money(
                "current",
                "Current balance. Credit and loan accounts: amount owed.",
                sign="positive = funds held, or owed for credit and loans",
            ),
            money("available", "Available balance."),
            money("limit", "Credit limit."),
            *CURRENCY,
            *RAW,
            *RUNS,
        ),
        extra=("PRIMARY KEY (account_id, as_of_date)",),
    )
)

S.tables.append(
    Table(
        "liabilities_credit",
        "Credit card statements and payments, a snapshot when any value changes (F7).",
        (
            Col(
                "account_id",
                "TEXT",
                "Plaid account_id.",
                "NOT NULL REFERENCES accounts(account_id)",
            ),
            Col("as_of_date", "TEXT", "Local date of the snapshot.", "NOT NULL"),
            money("statement_balance", "Last statement balance.", sign="positive = owed"),
            Col("statement_issue_date", "TEXT", "Last statement date."),
            money("minimum_payment", "Minimum payment due.", sign="positive = owed"),
            Col("next_payment_due_date", "TEXT", "Next due date."),
            money("last_payment_amount", "Last payment.", sign="positive = paid"),
            Col("last_payment_date", "TEXT", "Last payment date."),
            Col("is_overdue", "INTEGER", "1 if overdue; NULL if unknown."),
            Col(
                "purchase_apr_percent",
                "TEXT",
                "Purchase APR, exact decimal text as Plaid sent it.",
                unit="percent per year",
                example="24.99",
            ),
            Col("aprs_json", "TEXT", "All APRs as Plaid sent them.", "NOT NULL DEFAULT '[]'"),
            *CURRENCY,
            *RAW,
            *RUNS,
        ),
        extra=("PRIMARY KEY (account_id, as_of_date)",),
    )
)

S.tables.append(
    Table(
        "liabilities_loans",
        "Student, mortgage and other loans, where the lender supports Plaid Liabilities.",
        (
            Col(
                "account_id",
                "TEXT",
                "Plaid account_id.",
                "NOT NULL REFERENCES accounts(account_id)",
            ),
            Col("as_of_date", "TEXT", "Local date of the snapshot.", "NOT NULL"),
            Col(
                "loan_type",
                "TEXT",
                "Loan type.",
                "NOT NULL",
                values="student,mortgage,auto,personal,home_equity,other",
            ),
            money("origination_principal", "Original principal.", sign="positive = owed"),
            Col(
                "interest_rate_percent",
                "TEXT",
                "Interest rate, exact decimal text as Plaid sent it.",
                unit="percent per year",
                example="6.125",
            ),
            Col("next_payment_due_date", "TEXT", "Next due date."),
            money("next_payment_amount", "Next payment amount.", sign="positive = owed"),
            money("last_payment_amount", "Last payment.", sign="positive = paid"),
            Col("last_payment_date", "TEXT", "Last payment date."),
            Col("payoff_date", "TEXT", "Expected payoff or maturity date."),
            money("ytd_interest_paid", "Interest paid this year.", sign="positive = paid"),
            money("ytd_principal_paid", "Principal paid this year.", sign="positive = paid"),
            *CURRENCY,
            *RAW,
            *RUNS,
        ),
        extra=("PRIMARY KEY (account_id, as_of_date)",),
    )
)

S.tables.append(
    Table(
        "recurring_streams",
        "Recurring inflows and outflows Plaid detects (F6).",
        (
            Col("stream_id", "TEXT", "Plaid stream_id.", "PRIMARY KEY"),
            Col("item_id", "TEXT", "The Item.", "NOT NULL REFERENCES items(item_id)"),
            Col(
                "account_id",
                "TEXT",
                "Plaid account_id.",
                "NOT NULL REFERENCES accounts(account_id)",
            ),
            Col("direction", "TEXT", "Inflow or outflow.", "NOT NULL", values="inflow,outflow"),
            Col("merchant_name", "TEXT", "Merchant."),
            Col("description", "TEXT", "Description.", "NOT NULL"),
            Col("category_primary", "TEXT", "PFC primary code."),
            Col("category_detailed", "TEXT", "PFC detailed code."),
            Col(
                "frequency",
                "TEXT",
                "Frequency.",
                "NOT NULL",
                values="WEEKLY,BIWEEKLY,SEMI_MONTHLY,MONTHLY,ANNUALLY,UNKNOWN",
            ),
            money(
                "average_amount",
                "Average amount.",
                sign="Plaid's sign: positive = money out",
                null=False,
            ),
            money(
                "last_amount",
                "Most recent amount.",
                sign="Plaid's sign: positive = money out",
                null=False,
            ),
            *CURRENCY,
            Col("first_date", "TEXT", "First occurrence."),
            Col("last_date", "TEXT", "Last occurrence."),
            Col("predicted_next_date", "TEXT", "Plaid's predicted next date."),
            Col(
                "status",
                "TEXT",
                "Stream status.",
                "NOT NULL",
                values="MATURE,EARLY_DETECTION,TOMBSTONED,UNKNOWN",
            ),
            Col("is_active", "INTEGER", "1 if active.", "NOT NULL"),
            Col(
                "transaction_ids_json",
                "TEXT",
                "Plaid transaction_ids in the stream.",
                "NOT NULL DEFAULT '[]'",
            ),
            Col("first_seen_at", "TEXT", "UTC time this app first saw the stream.", "NOT NULL"),
            Col(
                "last_changed_at",
                "TEXT",
                "UTC time amount, frequency or status last changed.",
                "NOT NULL",
            ),
            *RAW,
            *RUNS,
        ),
    )
)

S.tables.append(
    Table(
        "recurring_stream_history",
        "A row each time a stream changes (rule 13).",
        (
            Col("history_id", "INTEGER", "Row number.", "PRIMARY KEY AUTOINCREMENT"),
            Col(
                "stream_id",
                "TEXT",
                "The stream.",
                "NOT NULL REFERENCES recurring_streams(stream_id)",
            ),
            Col("seen_run_id", "INTEGER", "Run that saw the change.", "NOT NULL"),
            Col("seen_at", "TEXT", "UTC time.", "NOT NULL"),
            money("average_amount", "Average amount then.", sign="Plaid's sign", null=False),
            money("last_amount", "Last amount then.", sign="Plaid's sign", null=False),
            *CURRENCY,
            Col("frequency", "TEXT", "Frequency then.", "NOT NULL"),
            Col("status", "TEXT", "Status then.", "NOT NULL"),
            Col("is_active", "INTEGER", "Active then.", "NOT NULL"),
            Col("predicted_next_date", "TEXT", "Prediction then."),
        ),
    )
)

S.tables.append(
    Table(
        "securities",
        "Securities referenced by holdings and investment transactions.",
        (
            Col(
                "security_id",
                "TEXT",
                "Plaid security_id (cusip is never used as a key).",
                "PRIMARY KEY",
            ),
            Col("name", "TEXT", "Security name."),
            Col("ticker_symbol", "TEXT", "Ticker."),
            Col(
                "type",
                "TEXT",
                "Security type.",
                values="cash,cryptocurrency,derivative,equity,etf,fixed income,loan,mutual fund,other",
            ),
            Col("is_cash_equivalent", "INTEGER", "1 if cash-equivalent."),
            Col(
                "close_price",
                "TEXT",
                "Previous close, exact decimal text.",
                unit="currency units per share",
                example="412.37",
            ),
            Col("close_price_as_of", "TEXT", "Date of close_price."),
            Col("currency", "TEXT", "Price currency."),
            *RAW,
            *RUNS,
        ),
    )
)

S.tables.append(
    Table(
        "investment_holdings",
        "Positions per account and security, one snapshot per day (F24).",
        (
            Col(
                "account_id",
                "TEXT",
                "Plaid account_id.",
                "NOT NULL REFERENCES accounts(account_id)",
            ),
            Col(
                "security_id",
                "TEXT",
                "The security.",
                "NOT NULL REFERENCES securities(security_id)",
            ),
            Col("as_of_date", "TEXT", "Local date of the snapshot.", "NOT NULL"),
            Col("quantity", "TEXT", "Shares, exact decimal text.", "NOT NULL", example="12.5"),
            Col("institution_price", "TEXT", "Price per share, exact decimal text."),
            Col("institution_price_as_of", "TEXT", "Price date."),
            money("institution_value", "Position value.", sign="positive = held"),
            money("cost_basis", "Cost basis.", sign="positive"),
            *CURRENCY,
            *RAW,
            *RUNS,
        ),
        extra=("PRIMARY KEY (account_id, security_id, as_of_date)",),
    )
)

S.tables.append(
    Table(
        "investment_transactions",
        "Trades, dividends and fees; rolling 30-day "
        "re-fetch with tombstones for rows that vanish (F24).",
        (
            Col("investment_transaction_id", "TEXT", "Plaid ID.", "PRIMARY KEY"),
            Col(
                "account_id",
                "TEXT",
                "Plaid account_id.",
                "NOT NULL REFERENCES accounts(account_id)",
            ),
            Col("security_id", "TEXT", "The security, if any."),
            Col("date", "TEXT", "Date.", "NOT NULL"),
            Col("name", "TEXT", "Description.", "NOT NULL"),
            Col("type", "TEXT", "Type.", "NOT NULL", values="buy,sell,cancel,cash,fee,transfer"),
            Col("subtype", "TEXT", "Subtype.", example="dividend"),
            Col("quantity", "TEXT", "Shares, exact decimal text.", example="-3"),
            Col("price", "TEXT", "Price per share, exact decimal text."),
            money(
                "amount",
                "Amount.",
                sign="Plaid's sign: positive = money out of the account",
                null=False,
            ),
            money("fees", "Fees."),
            *CURRENCY,
            Col("removed_at", "TEXT", "UTC time it vanished from a re-fetched window (tombstone)."),
            Col("removed_run_id", "INTEGER", "Run that removed it."),
            *RAW,
            *RUNS,
        ),
        indexes=(
            "CREATE INDEX investment_transactions_date ON investment_transactions(account_id, date);",
        ),
    )
)

S.reserved += [
    (
        "manual_accounts",
        "Reserved for accounts Plaid can't reach (cash, BNPL); every view's "
        "`source` column is ready for them.",
    ),
    ("manual_entries", "Reserved for manual transactions in manual accounts."),
    ("recurring_rules", "Reserved for the forecast app's bill planner."),
    ("rule_exceptions", "Reserved for the forecast app's bill planner."),
    ("bill_matches", "Reserved for the forecast app's bill matching."),
]

# --- views (the public interface) -------------------------------------------------------

SRC = Col(
    "source",
    "TEXT",
    "Where the row came from; always plaid in this release.",
    example="plaid",
    values="plaid,manual",
)
KEY = Col("account_key", "TEXT", "Stable account key.", example="acct_3f9c2a71b0d4")
NICK = Col("account_nickname", "TEXT", "Account nickname.", example="Everyday checking")
GRP = Col("account_group", "TEXT", "Account group.", example="Personal")
BANK = Col("bank", "TEXT", "Bank name.", example="First Platypus Bank")
VCUR = (
    Col("currency", "TEXT", "Currency code; totals never mix currencies.", example="USD"),
    Col("currency_exponent", "INTEGER", "Decimal places of the minor unit.", example="2"),
)


def vmoney(name: str, desc: str, sign: str) -> tuple[Col, Col]:
    return (
        Col(f"{name}_minor", "INTEGER", desc, unit="minor units", sign=sign, example="-1234"),
        Col(
            name,
            "TEXT",
            desc + " Exact decimal text.",
            unit="currency units",
            sign=sign,
            example="-12.34",
        ),
    )


ACCT_CTE = """
  acct AS (
    SELECT a.account_id, a.account_key, a.item_id, a.type, a.subtype, a.replaced_by_account_id,
           k.nickname, k.account_group, k.included, i.institution_name
    FROM accounts a
    JOIN account_keys k ON k.account_key = a.account_key
    JOIN items i ON i.item_id = a.item_id
  )"""

HUMAN = "human sign: money out negative"
OWED = "Plaid's sign: positive = owed"

S.views.append(
    View(
        "v_accounts",
        "Every account the user tracks, one row per account_key.",
        f"""WITH{ACCT_CTE}
SELECT a.account_key, a.nickname AS account_nickname, src.name AS plaid_name, src.official_name,
       a.account_group, a.institution_name AS bank, a.item_id AS connection_id,
       CASE WHEN a.type IN ('depository','credit','loan','investment') THEN a.type ELSE 'other' END AS type,
       a.subtype, src.mask, a.included, src.closed_at, 'plaid' AS source
FROM acct a JOIN accounts src ON src.account_id = a.account_id
WHERE a.replaced_by_account_id IS NULL""",
        (
            KEY,
            NICK,
            Col("plaid_name", "TEXT", "Plaid's account name."),
            Col("official_name", "TEXT", "Bank's official name."),
            GRP,
            BANK,
            Col("connection_id", "TEXT", "The bank connection (Plaid item_id)."),
            Col(
                "type",
                "TEXT",
                "Account type; anything unrecognised shows as other.",
                values="depository,credit,loan,investment,other",
            ),
            Col("subtype", "TEXT", "Account subtype."),
            Col("mask", "TEXT", "Last digits."),
            Col("included", "INTEGER", "1 if synced and shown."),
            Col("closed_at", "TEXT", "When Plaid stopped returning it."),
            SRC,
        ),
    )
)

TXN_SQL = f"""WITH{ACCT_CTE},
  first_new AS (
    SELECT account_id, MIN(date) AS first_date FROM transactions
    WHERE removed_at IS NULL GROUP BY account_id
  )
SELECT t.transaction_id, a.account_key, a.nickname AS account_nickname, a.account_group,
       a.institution_name AS bank, t.date, t.authorized_date, t.name,
       t.merchant_name AS merchant, t.original_description,
       -t.amount_minor AS amount_minor, {money_text("(-t.amount_minor)", "t.currency_exponent")} AS amount,
       t.currency, t.currency_exponent, t.pending_transaction_id,
       COALESCE(ot.category_primary, om.category_primary, t.category_primary) AS category_primary,
       CASE WHEN ot.override_id IS NOT NULL THEN ot.category_detailed
            WHEN om.override_id IS NOT NULL THEN om.category_detailed
            ELSE t.category_detailed END AS category_detailed,
       COALESCE(ct.display_name, ctp.primary_display_name, 'Other') AS category_name,
       CASE WHEN ot.override_id IS NOT NULL OR om.override_id IS NOT NULL THEN 'override' ELSE 'plaid' END
         AS category_source,
       t.category_confidence, t.payment_channel AS channel, t.counterparty_name,
       t.added_run_id, t.changed_run_id, 'plaid' AS source
FROM transactions t
JOIN acct a ON a.account_id = t.account_id
LEFT JOIN first_new fn ON fn.account_id = a.replaced_by_account_id
LEFT JOIN category_overrides ot ON ot.transaction_id = t.transaction_id
LEFT JOIN category_overrides om ON om.merchant = t.merchant_name AND om.merchant IS NOT NULL
LEFT JOIN category_taxonomy ct ON ct.version = 'v2'
     AND ct.detailed = CASE WHEN ot.override_id IS NOT NULL THEN ot.category_detailed
                            WHEN om.override_id IS NOT NULL THEN om.category_detailed
                            ELSE t.category_detailed END
LEFT JOIN (SELECT DISTINCT primary_code, primary_display_name FROM category_taxonomy WHERE version = 'v2') ctp
     ON ctp.primary_code = COALESCE(ot.category_primary, om.category_primary, t.category_primary)
WHERE t.removed_at IS NULL AND t.pending = 0 AND a.included = 1
  AND (a.replaced_by_account_id IS NULL OR fn.first_date IS NULL OR t.date < fn.first_date)"""

S.views.append(
    View(
        "v_transactions",
        "Posted transactions with nickname, group and category overrides applied, in "
        "human sign. Pending ones are in v_pending; removed ones are left out (see "
        "v_transaction_changes). After Replace a connection, each account shows one "
        "continuous history (F38).",
        TXN_SQL,
        (
            Col("transaction_id", "TEXT", "Plaid transaction_id."),
            KEY,
            NICK,
            GRP,
            BANK,
            Col("date", "TEXT", "Date, YYYY-MM-DD.", example="2026-11-30"),
            Col("authorized_date", "TEXT", "Date authorized."),
            Col("name", "TEXT", "Description."),
            Col("merchant", "TEXT", "Merchant."),
            Col("original_description", "TEXT", "Raw bank text."),
            *vmoney("amount", "Amount.", HUMAN),
            *VCUR,
            Col(
                "pending_transaction_id",
                "TEXT",
                "The pending transaction this one replaced, if known.",
            ),
            Col(
                "category_primary",
                "TEXT",
                "Category code, override applied.",
                example="FOOD_AND_DRINK",
            ),
            Col("category_detailed", "TEXT", "Detailed category code, override applied."),
            Col(
                "category_name",
                "TEXT",
                "Readable category name; Other if the code is not recognised.",
                example="Groceries",
            ),
            Col("category_source", "TEXT", "plaid or override.", values="plaid,override"),
            Col("category_confidence", "TEXT", "Plaid's confidence."),
            Col("channel", "TEXT", "Payment channel."),
            Col("counterparty_name", "TEXT", "Counterparty."),
            Col("added_run_id", "INTEGER", "Run that added it."),
            Col("changed_run_id", "INTEGER", "Run that last changed it."),
            SRC,
        ),
    )
)

S.views.append(
    View(
        "v_pending",
        "Pending transactions: provisional, may change or disappear; never in v_spending. "
        "When one posts it leaves this view and the posted one names it in "
        "pending_transaction_id.",
        f"""WITH{ACCT_CTE}
SELECT t.transaction_id, a.account_key, a.nickname AS account_nickname, a.account_group,
       a.institution_name AS bank, t.date, t.name, t.merchant_name AS merchant,
       -t.amount_minor AS amount_minor, {money_text("(-t.amount_minor)", "t.currency_exponent")} AS amount,
       t.currency, t.currency_exponent, t.category_primary, t.added_run_id, t.changed_run_id,
       'plaid' AS source
FROM transactions t JOIN acct a ON a.account_id = t.account_id
WHERE t.removed_at IS NULL AND t.pending = 1 AND a.included = 1
  AND a.replaced_by_account_id IS NULL""",
        (
            Col("transaction_id", "TEXT", "Plaid transaction_id."),
            KEY,
            NICK,
            GRP,
            BANK,
            Col("date", "TEXT", "Transaction date."),
            Col("name", "TEXT", "Description."),
            Col("merchant", "TEXT", "Merchant."),
            *vmoney("amount", "Provisional amount.", HUMAN),
            *VCUR,
            Col("category_primary", "TEXT", "Plaid category code."),
            Col("added_run_id", "INTEGER", "Run that added it."),
            Col("changed_run_id", "INTEGER", "Run that last changed it."),
            SRC,
        ),
    )
)

S.views.append(
    View(
        "v_transaction_changes",
        "Change feed (F21): fetch rows with run_id greater than the last run you read, "
        "and check v_resync_markers for accounts to re-read in full (Replace, exclusion, "
        "overrides, renames). Removals, including pending transactions that posted, appear "
        "as `removed`.",
        """SELECT t.transaction_id, a.account_key, 'added' AS change, t.added_run_id AS run_id, t.date,
       'plaid' AS source
FROM transactions t JOIN accounts a ON a.account_id = t.account_id
UNION ALL
SELECT t.transaction_id, a.account_key, 'changed', t.changed_run_id, t.date, 'plaid'
FROM transactions t JOIN accounts a ON a.account_id = t.account_id
WHERE t.changed_run_id <> t.added_run_id
UNION ALL
SELECT t.transaction_id, a.account_key, 'removed', t.removed_run_id, t.date, 'plaid'
FROM transactions t JOIN accounts a ON a.account_id = t.account_id
WHERE t.removed_at IS NOT NULL""",
        (
            Col("transaction_id", "TEXT", "Plaid transaction_id."),
            KEY,
            Col("change", "TEXT", "What happened.", values="added,changed,removed"),
            Col("run_id", "INTEGER", "Run in which it happened."),
            Col("date", "TEXT", "Transaction date."),
            SRC,
        ),
    )
)

INTERNAL = (
    "(v.category_primary IN ('TRANSFER_IN','TRANSFER_OUT') "
    "OR v.category_detailed = 'LOAN_PAYMENTS_CREDIT_CARD_PAYMENT')"
)
S.views.append(
    View(
        "v_spending",
        "Posted outflows, positive amounts. Card payments and transfers are left out "
        "when the other side is in an account of the same group (same currency and amount, within 3 "
        "days); a transfer to another group counts as spending for the sending group.",
        f"""WITH posted AS MATERIALIZED (
    SELECT v.*, julianday(v.date) AS jd, {INTERNAL} AS internal FROM v_transactions v
  ),
  paired AS (
    SELECT DISTINCT v.transaction_id
    FROM posted v JOIN posted o
      ON o.account_group = v.account_group AND o.currency = v.currency
     AND o.amount_minor = -v.amount_minor
    WHERE v.internal AND v.amount_minor < 0 AND o.account_key <> v.account_key
      AND abs(o.jd - v.jd) <= 3
  )
SELECT v.transaction_id, v.account_key, v.account_nickname, v.account_group, v.date,
       substr(v.date, 1, 7) AS month, v.merchant, v.category_primary, v.category_detailed,
       v.category_name,
       -v.amount_minor AS amount_minor, {money_text("(-v.amount_minor)", "v.currency_exponent")} AS amount,
       v.currency, v.currency_exponent, 'plaid' AS source
FROM posted v
WHERE v.amount_minor < 0 AND v.transaction_id NOT IN (SELECT transaction_id FROM paired)""",
        (
            Col("transaction_id", "TEXT", "Plaid transaction_id."),
            KEY,
            NICK,
            GRP,
            Col("date", "TEXT", "Date."),
            Col("month", "TEXT", "YYYY-MM.", example="2026-11"),
            Col("merchant", "TEXT", "Merchant."),
            Col("category_primary", "TEXT", "Category code."),
            Col("category_detailed", "TEXT", "Detailed code."),
            Col("category_name", "TEXT", "Readable name."),
            *vmoney("amount", "Amount spent.", "positive = money out"),
            *VCUR,
            SRC,
        ),
    )
)

S.views.append(
    View(
        "v_monthly_by_category",
        "Spending per month, group, category and currency.",
        f"""SELECT month, account_group, category_primary, currency, currency_exponent,
       SUM(amount_minor) AS total_minor, {money_text("SUM(amount_minor)", "currency_exponent")} AS total,
       COUNT(*) AS count, 'plaid' AS source
FROM v_spending GROUP BY month, account_group, category_primary, currency, currency_exponent""",
        (
            Col("month", "TEXT", "YYYY-MM."),
            GRP,
            Col("category_primary", "TEXT", "Category code."),
            *VCUR,
            *vmoney("total", "Total spent.", "positive = money out"),
            Col("count", "INTEGER", "Number of transactions."),
            SRC,
        ),
    )
)

BAL_RANKED = f"""WITH{ACCT_CTE},
  ranked AS (
    SELECT a.account_key, a.nickname, a.account_group, a.institution_name, a.type, a.subtype,
           b.as_of_date, b.current_minor, b.available_minor, b.limit_minor, b.currency,
           b.currency_exponent,
           ROW_NUMBER() OVER (PARTITION BY a.account_key, b.as_of_date
                              ORDER BY a.replaced_by_account_id IS NULL DESC) AS dup,
           ROW_NUMBER() OVER (PARTITION BY a.account_key
                              ORDER BY b.as_of_date DESC, a.replaced_by_account_id IS NULL DESC) AS age
    FROM balances b JOIN acct a ON a.account_id = b.account_id
    WHERE a.included = 1
  )"""

S.views.append(
    View(
        "v_balances_latest",
        "Latest balance per account.",
        f"""{BAL_RANKED}
SELECT account_key, nickname AS account_nickname, account_group, institution_name AS bank, type, subtype,
       as_of_date, current_minor, {money_text("current_minor", "currency_exponent")} AS current,
       available_minor, {money_text("available_minor", "currency_exponent")} AS available,
       limit_minor, {money_text("limit_minor", "currency_exponent")} AS "limit",
       currency, currency_exponent, 'plaid' AS source
FROM ranked WHERE age = 1""",
        (
            KEY,
            NICK,
            GRP,
            BANK,
            Col("type", "TEXT", "Account type."),
            Col("subtype", "TEXT", "Subtype."),
            Col("as_of_date", "TEXT", "Date of the balance."),
            *vmoney("current", "Current balance; for credit and loans, the amount owed.", OWED),
            *vmoney("available", "Available balance.", "positive"),
            *vmoney("limit", "Credit limit.", "positive"),
            *VCUR,
            SRC,
        ),
    )
)

S.views.append(
    View(
        "v_balances_history",
        "Daily balance per account, continuous across Replace a connection.",
        f"""{BAL_RANKED}
SELECT account_key, nickname AS account_nickname, account_group, as_of_date,
       current_minor, {money_text("current_minor", "currency_exponent")} AS current,
       available_minor, {money_text("available_minor", "currency_exponent")} AS available,
       currency, currency_exponent, 'plaid' AS source
FROM ranked WHERE dup = 1""",
        (
            KEY,
            NICK,
            GRP,
            Col("as_of_date", "TEXT", "Date."),
            *vmoney("current", "Current balance; for credit and loans, the amount owed.", OWED),
            *vmoney("available", "Available balance.", "positive"),
            *VCUR,
            SRC,
        ),
    )
)


def latest_snapshot(table: str) -> str:
    return f"""WITH{ACCT_CTE},
  ranked AS (
    SELECT s.*, a.account_key, a.nickname, a.account_group, a.institution_name,
           ROW_NUMBER() OVER (PARTITION BY a.account_key ORDER BY s.as_of_date DESC,
                              a.replaced_by_account_id IS NULL DESC) AS age
    FROM {table} s JOIN acct a ON a.account_id = s.account_id WHERE a.included = 1
  )"""


S.views.append(
    View(
        "v_card_due",
        "Latest statement, minimum payment and due date per credit card (F7).",
        f"""{latest_snapshot("liabilities_credit")}
SELECT account_key, nickname AS account_nickname, account_group, institution_name AS bank, as_of_date,
       statement_balance_minor, {money_text("statement_balance_minor", "currency_exponent")} AS statement_balance,
       statement_issue_date,
       minimum_payment_minor, {money_text("minimum_payment_minor", "currency_exponent")} AS minimum_payment,
       next_payment_due_date,
       last_payment_amount_minor, {money_text("last_payment_amount_minor", "currency_exponent")} AS last_payment_amount,
       last_payment_date, is_overdue, purchase_apr_percent, currency, currency_exponent, 'plaid' AS source
FROM ranked WHERE age = 1""",
        (
            KEY,
            NICK,
            GRP,
            BANK,
            Col("as_of_date", "TEXT", "Snapshot date."),
            *vmoney("statement_balance", "Last statement balance.", OWED),
            Col("statement_issue_date", "TEXT", "Statement date."),
            *vmoney("minimum_payment", "Minimum due.", OWED),
            Col("next_payment_due_date", "TEXT", "Due date."),
            *vmoney("last_payment_amount", "Last payment.", "positive = paid"),
            Col("last_payment_date", "TEXT", "Last payment date."),
            Col("is_overdue", "INTEGER", "1 if overdue."),
            Col(
                "purchase_apr_percent",
                "TEXT",
                "Purchase APR, exact decimal text.",
                unit="percent per year",
            ),
            *VCUR,
            SRC,
        ),
    )
)

S.views.append(
    View(
        "v_loans",
        "Latest loan details per loan account, with the current balance.",
        f"""{latest_snapshot("liabilities_loans")}
SELECT r.account_key, r.nickname AS account_nickname, r.account_group, r.institution_name AS bank,
       r.as_of_date, r.loan_type,
       bl.current_minor AS balance_minor, {money_text("bl.current_minor", "bl.currency_exponent")} AS balance,
       r.interest_rate_percent, r.next_payment_due_date,
       r.next_payment_amount_minor, {money_text("r.next_payment_amount_minor", "r.currency_exponent")} AS next_payment_amount,
       r.payoff_date,
       r.ytd_interest_paid_minor, {money_text("r.ytd_interest_paid_minor", "r.currency_exponent")} AS ytd_interest_paid,
       r.currency, r.currency_exponent, 'plaid' AS source
FROM ranked r LEFT JOIN v_balances_latest bl ON bl.account_key = r.account_key
WHERE r.age = 1""",
        (
            KEY,
            NICK,
            GRP,
            BANK,
            Col("as_of_date", "TEXT", "Snapshot date."),
            Col("loan_type", "TEXT", "Loan type."),
            *vmoney("balance", "Current balance owed.", OWED),
            Col(
                "interest_rate_percent",
                "TEXT",
                "Interest rate, exact decimal text.",
                unit="percent per year",
            ),
            Col("next_payment_due_date", "TEXT", "Next due date."),
            *vmoney("next_payment_amount", "Next payment.", OWED),
            Col("payoff_date", "TEXT", "Expected payoff date."),
            *vmoney("ytd_interest_paid", "Interest paid this year.", "positive = paid"),
            *VCUR,
            SRC,
        ),
    )
)

S.views.append(
    View(
        "v_recurring",
        "Active recurring charges and income with the next expected date, in human "
        "sign. first_seen_at and last_changed_at flag new and changed streams.",
        f"""WITH{ACCT_CTE}
SELECT r.stream_id, a.account_key, a.nickname AS account_nickname, a.account_group, r.direction,
       r.merchant_name AS merchant, r.description, r.category_primary,
       CASE WHEN r.frequency IN ('WEEKLY','BIWEEKLY','SEMI_MONTHLY','MONTHLY','ANNUALLY')
            THEN r.frequency ELSE 'UNKNOWN' END AS frequency,
       -r.average_amount_minor AS average_amount_minor,
       {money_text("(-r.average_amount_minor)", "r.currency_exponent")} AS average_amount,
       -r.last_amount_minor AS last_amount_minor,
       {money_text("(-r.last_amount_minor)", "r.currency_exponent")} AS last_amount,
       r.last_date, r.predicted_next_date, r.status, r.first_seen_at, r.last_changed_at,
       r.currency, r.currency_exponent, 'plaid' AS source
FROM recurring_streams r JOIN acct a ON a.account_id = r.account_id
JOIN items i ON i.item_id = r.item_id
WHERE r.is_active = 1 AND a.included = 1
  AND a.replaced_by_account_id IS NULL AND i.archived_at IS NULL""",
        (
            Col("stream_id", "TEXT", "Plaid stream_id."),
            KEY,
            NICK,
            GRP,
            Col("direction", "TEXT", "inflow or outflow."),
            Col("merchant", "TEXT", "Merchant."),
            Col("description", "TEXT", "Description."),
            Col("category_primary", "TEXT", "Category code."),
            Col(
                "frequency",
                "TEXT",
                "Frequency; anything unrecognised shows as UNKNOWN.",
                values="WEEKLY,BIWEEKLY,SEMI_MONTHLY,MONTHLY,ANNUALLY,UNKNOWN",
            ),
            *vmoney("average_amount", "Average amount.", HUMAN),
            *vmoney("last_amount", "Last amount.", HUMAN),
            Col("last_date", "TEXT", "Last occurrence."),
            Col("predicted_next_date", "TEXT", "Next expected."),
            Col("status", "TEXT", "Plaid status."),
            Col("first_seen_at", "TEXT", "First seen (UTC)."),
            Col("last_changed_at", "TEXT", "Last change (UTC)."),
            *VCUR,
            SRC,
        ),
    )
)

S.views.append(
    View(
        "v_recurring_history",
        "Every recorded change to a recurring stream (price, frequency, status), in human "
        "sign, so consumers can report price changes. Newest last per stream.",
        f"""WITH{ACCT_CTE}
SELECT h.stream_id, a.account_key, a.nickname AS account_nickname, a.account_group,
       r.merchant_name AS merchant, h.seen_at, h.seen_run_id AS run_id,
       -h.average_amount_minor AS average_amount_minor,
       {money_text("(-h.average_amount_minor)", "h.currency_exponent")} AS average_amount,
       -h.last_amount_minor AS last_amount_minor,
       {money_text("(-h.last_amount_minor)", "h.currency_exponent")} AS last_amount,
       h.frequency, h.status, h.is_active, h.predicted_next_date,
       h.currency, h.currency_exponent, 'plaid' AS source
FROM recurring_stream_history h
JOIN recurring_streams r ON r.stream_id = h.stream_id
JOIN acct a ON a.account_id = r.account_id
WHERE a.included = 1""",
        (
            Col("stream_id", "TEXT", "Plaid stream_id."),
            KEY,
            NICK,
            GRP,
            Col("merchant", "TEXT", "Merchant."),
            Col("seen_at", "TEXT", "UTC time the change was seen."),
            Col("run_id", "INTEGER", "Run that saw it."),
            *vmoney("average_amount", "Average amount then.", HUMAN),
            *vmoney("last_amount", "Last amount then.", HUMAN),
            Col("frequency", "TEXT", "Frequency then."),
            Col("status", "TEXT", "Plaid status then."),
            Col("is_active", "INTEGER", "1 if active then."),
            Col("predicted_next_date", "TEXT", "Prediction then."),
            *VCUR,
            SRC,
        ),
    )
)

S.views.append(
    View(
        "v_resync_markers",
        "Read with v_transaction_changes (F21): each marker newer than the last one you "
        "read means re-read that account (or, with no account_key, everything) in full, "
        "because what the views show changed without a sync stamping the rows.",
        """SELECT seq, created_at, reason, account_key, run_id, 'plaid' AS source
FROM resync_markers""",
        (
            Col("seq", "INTEGER", "Increasing marker number."),
            Col("created_at", "TEXT", "UTC time."),
            Col(
                "reason",
                "TEXT",
                "Why.",
                values="replace,exclude,include,category_override,nickname,group,rebuild",
            ),
            Col("account_key", "TEXT", "Account to re-read; NULL means all."),
            Col("run_id", "INTEGER", "Run that wrote it, if the worker did."),
            SRC,
        ),
    )
)

S.views.append(
    View(
        "v_holdings_latest",
        "Latest holdings per account with security name, quantity and value (F24).",
        f"""WITH{ACCT_CTE},
  ranked AS (
    SELECT h.*, a.account_key, a.nickname, a.account_group, a.institution_name,
           ROW_NUMBER() OVER (PARTITION BY a.account_key, h.security_id ORDER BY h.as_of_date DESC) AS age,
           MAX(h.as_of_date) OVER (PARTITION BY a.account_key) AS account_latest
    FROM investment_holdings h JOIN acct a ON a.account_id = h.account_id WHERE a.included = 1
  )
SELECT r.account_key, r.nickname AS account_nickname, r.account_group, r.institution_name AS bank,
       r.security_id, s.name AS security_name, s.ticker_symbol AS ticker, s.type AS security_type,
       r.quantity, r.institution_price AS price, r.institution_price_as_of AS price_as_of,
       r.institution_value_minor AS value_minor, {money_text("r.institution_value_minor", "r.currency_exponent")} AS value,
       r.cost_basis_minor, {money_text("r.cost_basis_minor", "r.currency_exponent")} AS cost_basis,
       r.as_of_date, r.currency, r.currency_exponent, 'plaid' AS source
FROM ranked r JOIN securities s ON s.security_id = r.security_id
WHERE r.age = 1 AND r.as_of_date = r.account_latest""",
        (
            KEY,
            NICK,
            GRP,
            BANK,
            Col("security_id", "TEXT", "Plaid security_id."),
            Col("security_name", "TEXT", "Security name."),
            Col("ticker", "TEXT", "Ticker."),
            Col("security_type", "TEXT", "Security type."),
            Col("quantity", "TEXT", "Shares, exact decimal text."),
            Col("price", "TEXT", "Price per share, exact decimal text."),
            Col("price_as_of", "TEXT", "Price date."),
            *vmoney("value", "Position value.", "positive = held"),
            *vmoney("cost_basis", "Cost basis.", "positive"),
            Col("as_of_date", "TEXT", "Snapshot date."),
            *VCUR,
            SRC,
        ),
    )
)

S.views.append(
    View(
        "v_status",
        "Data age and health per bank connection, plus one overall row (F22). "
        "Consumers show data as stale after 24 hours without a successful sync.",
        """WITH h AS (
    SELECT i.*, cs.nickname AS connection_name,
           CASE WHEN i.archived_at IS NOT NULL THEN 'archived'
                WHEN i.status = 'active' AND i.error_code IS NULL THEN 'ok'
                WHEN i.status = 'active' THEN 'error'
                ELSE i.status END AS health
    FROM items i LEFT JOIN connection_settings cs ON cs.item_id = i.item_id
  )
SELECT 'bank' AS scope, item_id AS connection_id, institution_name AS bank,
       COALESCE(connection_name, institution_name) AS connection_name, health,
       error_code, last_synced_at AS data_as_of, last_successful_update AS bank_updated_at,
       consent_expires_at,
       CASE WHEN transactions_update_status = 'HISTORICAL_UPDATE_COMPLETE' THEN 1 ELSE 0 END AS history_complete,
       CASE WHEN health IN ('login_required','needs_action','disconnected') THEN 1 ELSE 0 END AS needs_action,
       NULL AS connections_used, 'plaid' AS source
FROM h
UNION ALL
SELECT 'overall', NULL, NULL, NULL,
       CASE WHEN EXISTS (SELECT 1 FROM h WHERE health = 'error') THEN 'error'
            WHEN EXISTS (SELECT 1 FROM h WHERE health IN ('login_required','needs_action','disconnected'))
              THEN 'needs_action'
            ELSE 'ok' END,
       NULL,
       (SELECT MIN(last_synced_at) FROM h WHERE archived_at IS NULL),
       NULL, NULL,
       (SELECT COALESCE(MIN(transactions_update_status = 'HISTORICAL_UPDATE_COMPLETE'), 1)
          FROM h WHERE archived_at IS NULL),
       (SELECT COUNT(*) > 0 FROM h WHERE health IN ('login_required','needs_action','disconnected')),
       (SELECT COUNT(*) FROM h WHERE plaid_env = 'production'),
       'plaid'""",
        (
            Col("scope", "TEXT", "bank or overall.", values="bank,overall"),
            Col("connection_id", "TEXT", "Plaid item_id; NULL on the overall row."),
            BANK,
            Col(
                "connection_name",
                "TEXT",
                "The user's name for the connection, else the bank's name.",
                example="Family login",
            ),
            Col(
                "health",
                "TEXT",
                "Health.",
                values="ok,login_required,needs_action,error,disconnected,removed,archived",
            ),
            Col("error_code", "TEXT", "Plaid error_code."),
            Col(
                "data_as_of",
                "TEXT",
                "UTC time of the last committed sync (overall: the oldest bank).",
            ),
            Col("bank_updated_at", "TEXT", "Plaid's last successful update from the bank."),
            Col("consent_expires_at", "TEXT", "Consent expiry, if any."),
            Col("history_complete", "INTEGER", "1 once Plaid has loaded the full history."),
            Col("needs_action", "INTEGER", "1 if the user must act (re-login and similar)."),
            Col(
                "connections_used",
                "INTEGER",
                "Production connections ever linked, archived and removed ones included "
                "(overall row only). The limit itself comes from the connection provider.",
            ),
            SRC,
        ),
    )
)

SEED = [
    "INSERT INTO account_groups (name, sort_order, created_at) VALUES ('Personal', 0, strftime('%Y-%m-%dT%H:%M:%SZ','now'));",
]


def statements() -> list[str]:
    out: list[str] = []
    for t in S.tables:
        out.append(t.ddl())
        out += list(t.indexes)
    out += [v.ddl() for v in S.views]
    out += SEED
    return out


SCHEMA = S
