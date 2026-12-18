# SPDX-License-Identifier: Apache-2.0
"""Every word the user reads (rule 22; plan: User experience, Plain words).

The UI says "bank connection", never "Item"; "re-login", never "update mode";
"data as of 9:14 AM", never a raw timestamp. Code everywhere else refers to text
by key and calls `t(key, **args)`. `{app}` is filled with the display name from
the branding module, so a rename changes no key and no other file.

Keys come from several places: the worker's status message keys
(`worker.*`, lane D's MessageKey), progress step and waiting keys (`step.*`,
`waiting.*`), product status labels (`product.*`), settings (`setting.*`, one per
user-visible entry in the settings registry), notices (`notice.*`) and the UI's
own. tests/ui/test_glossary.py checks that every key those sources use exists.
"""

from __future__ import annotations

import logging
import string
from collections.abc import Mapping
from typing import Final

from tallyport.branding import identity

log = logging.getLogger(__name__)

TEXT: Final[Mapping[str, str]] = {
    # --- Tray ---------------------------------------------------------------------------
    "tray.tooltip.ok": "{app} — Up to date · data as of {when}",
    "tray.tooltip.ok_no_data": "{app} — No bank connected yet",
    "tray.tooltip.syncing_plain": "{app} — Syncing {percent}%",
    "tray.tooltip.warning": "{app} — {bank} needs a re-login",
    "tray.tooltip.warning_many": "{app} — {count} bank connections need attention",
    "tray.tooltip.stale": "{app} — Data is {age} old",
    "tray.tooltip.error": "{app} — Sync failed · data as of {when}",
    "tray.tooltip.paused": "{app} — Syncing paused · data as of {when}",
    "tray.tooltip.recovery": "{app} — Needs attention: open to fix",
    "menu.sync_now": "&Sync now",
    "menu.syncing": "Syncing… {percent}%",
    "menu.cancel_sync": "&Cancel sync",
    "menu.relogin": "Re-login to {bank}…",
    "menu.open": "&Open {app}",
    "menu.connections": "Co&nnections",
    "menu.activity": "&Activity",
    "menu.options": "O&ptions",
    "menu.help": "&Help",
    "menu.pause": "&Pause syncing",
    "menu.pause_hour": "For 1 &hour",
    "menu.pause_tomorrow": "Until &tomorrow",
    "menu.pause_forever": "Until I &resume",
    "menu.resume": "&Resume syncing",
    "menu.exit": "E&xit",
    # --- Window -------------------------------------------------------------------------
    "window.title": "{app}",
    "tab.general": "General",
    "tab.connections": "Connections",
    "tab.activity": "Activity",
    "tab.options": "Options",
    "button.ok": "OK",
    "button.cancel": "Cancel",
    "button.apply": "&Apply",
    "button.close": "Close",
    "button.help": "&Help",
    "button.copy_details": "Copy &details",
    "button.yes": "&Yes",
    "button.no": "&No",
    # --- General tab --------------------------------------------------------------------
    "general.sync_now": "&Sync now",
    "general.refresh": "Also ask &banks for the newest data (slower)",
    "general.refresh_wait": "Asking banks for the newest data is available again in a minute.",
    "general.cancel": "&Cancel sync",
    "general.progress": "{percent}% · {phase}",
    "general.progress_left": "{percent}% · {phase} · about {left} left",
    "general.synced": "Synced {banks} bank connections, {new} new transactions",
    "general.cancelled": "Sync cancelled. Banks already synced keep their new data.",
    "general.failed": "The sync did not finish. See Activity for details.",
    "general.no_banks": "No bank connected yet. Add one on the Connections tab.",
    "general.headline_ok": "Everything is up to date.",
    "general.headline_attention": "{count} bank connection(s) need your attention.",
    "general.headline_error": "The last sync had a problem. See Activity for details.",
    "general.headline_stale": "No successful sync in the last 24 hours.",
    "general.data_as_of": "Data as of {when}",
    "general.next_at": "Next sync: {when}",
    "general.next_unknown": "Next sync: not scheduled",
    "general.paused_until": "Syncing paused until {when}",
    "general.paused_forever": "Syncing paused until you resume it",
    "general.last_never": "Last sync: never",
    "general.last_running": "Last sync: running since {when}",
    "general.last_ok": "Last sync: {when}, all banks synced",
    "general.last_partial": "Last sync: {when}, some banks had problems",
    "general.last_failed": "Last sync: {when}, did not finish",
    "general.last_needs_user": "Last sync: {when}, a bank needs you",
    "general.last_cancelled": "Last sync: {when}, cancelled",
    "general.last_skipped": "Last sync: {when}, skipped",
    "general.connections_used": "Bank connections used: {used} of {limit}",
    "general.connections_unlimited": "Bank connections used: {used}",
    "general.connections_few_left": "Only {left} left. Removing a bank connection does not "
    "give one back.",
    "general.connections_none_left": "None left. Removing a bank connection does not give "
    "one back.",
    "general.banks": "Banks",
    "general.col_bank": "Bank",
    "general.col_health": "Status",
    "general.col_last_sync": "Last sync",
    "general.col_progress": "Progress",
    # --- Connections tab ----------------------------------------------------------------
    "connections.add": "&Add bank…",
    "connections.relogin": "&Re-login…",
    "connections.accounts": "Add or remove a&ccounts…",
    "connections.rename": "Re&name…",
    "connections.group": "Change &group…",
    "connections.rename_group": "Rename g&roup…",
    "connections.include": "&Include",
    "connections.exclude": "&Exclude",
    "connections.replace": "Re&place…",
    "connections.disconnect": "&Disconnect…",
    "connections.purge": "Delete &history…",
    "connections.purge_confirm": "Delete this account's history? All stored transactions, "
    "balances and holdings of {account} are deleted from your data. This is permanent: "
    "only a backup made before now still holds them. The account stays in the list, "
    "excluded.",
    "connections.no_group": "No group",
    "connections.closed": "closed at the bank",
    "connections.included": "included",
    "connections.excluded": "excluded",
    "connections.empty": "No bank connected yet. Choose Add bank to connect one.",
    "connections.add_confirm": "Add a bank? Your browser opens Plaid's page, where you pick "
    "your bank and sign in.",
    "connections.replace_confirm": "Replace the connection to {bank}? Your browser opens "
    "Plaid's page, where you sign in to the same bank again. Its accounts keep their history, "
    "names and groups.",
    "connections.budget": "Bank connections used: {used} of {limit}. This uses one more, for "
    "good: removing a bank connection later does not give it back. {left} left now.",
    "connections.budget_low": "Keep a few in reserve for banks that need a fresh link.",
    "connections.budget_none": "No bank connections are left on your Plaid plan. Removing a "
    "bank connection does not give one back.",
    "connections.phone_step": "Plaid may first ask for your phone number and a code. That "
    "step is Plaid's own, and you can skip it.",
    "connections.waiting_link": "Finish in your browser. {app} waits until you are done.",
    "connections.disconnect_confirm": "Disconnect {bank}? Plaid stops sharing its data with "
    "{app}. This does not give back a bank connection.",
    "connections.keep_data": "&Keep the data already synced",
    "connections.rename_prompt": "Name for this bank connection (leave empty to use the "
    "bank's name):",
    "connections.rename_account_prompt": "Name for this account:",
    "connections.group_prompt": "Group for the selected accounts (type a new name to create one):",
    "connections.rename_group_prompt": "New name for the group {group}:",
    "connections.col_name": "Bank or account",
    "connections.col_detail": "Details",
    "assign.title": "Accounts at {bank}",
    "assign.intro": "Choose which accounts to track, and give each a name and a group. You "
    "can change these later on the Connections tab.",
    "assign.connection_name": "Name for this bank connection (optional):",
    "assign.col_include": "Track",
    "assign.col_account": "Account at the bank",
    "assign.col_nickname": "Name",
    "assign.col_group": "Group",
    "assign.need_nickname": "Give {account} a name.",
    "assign.need_group": "Choose a group for {account}.",
    "assign.too_long": "Names can have at most {limit} characters.",
    "assign.none_included": "Track at least one account, or disconnect the bank instead.",
    # --- Activity tab -------------------------------------------------------------------
    "activity.bank_filter": "&Bank:",
    "activity.result_filter": "&Show:",
    "activity.all_banks": "All banks",
    "activity.filter_all": "Everything",
    "activity.filter_problems": "Problems only",
    "activity.filter_notices": "Notices only",
    "activity.col_when": "When",
    "activity.col_bank": "Bank",
    "activity.col_what": "What happened",
    "activity.copy": "Copy &details",
    "activity.export": "&Export diagnostics…",
    "activity.empty": "Nothing has happened yet.",
    "activity.run_ok": "{trigger}: all banks synced",
    "activity.run_partial": "{trigger}: some banks had problems",
    "activity.run_failed": "{trigger}: the sync did not finish",
    "activity.run_needs_user": "{trigger}: a bank needs you",
    "activity.run_cancelled": "{trigger}: cancelled",
    "activity.run_skipped": "{trigger}: skipped, another sync was running or syncing is paused",
    "activity.run_running": "{trigger}: running",
    "activity.run_other": "{trigger}",
    "activity.bank_ok": "{trigger}: {added} new, {modified} changed, {removed} removed",
    "activity.bank_partial": "{trigger}: partly synced",
    "activity.bank_cancelled": "{trigger}: cancelled, nothing changed for this bank",
    "activity.bank_skipped": "{trigger}: skipped",
    "activity.bank_running": "{trigger}: running",
    "activity.bank_failed": "{trigger}: did not finish",
    "activity.bank_needs_user": "{trigger}: needs you",
    "diagnostics.done": "Diagnostics saved to {path}. It holds no keys, account numbers or "
    "transactions, so you can attach it to a bug report.",
    "diagnostics.failed": "The diagnostics file could not be saved. Choose another folder "
    "and try again.",
    "trigger.schedule": "Scheduled sync",
    "trigger.logon": "Sync at sign-in",
    "trigger.wake": "Sync after sleep",
    "trigger.manual": "Sync now",
    "trigger.catch-up": "Catch-up sync",
    "trigger.link": "First sync of a new bank",
    "trigger.other": "Sync",
    "notice.recurring_new": "New recurring charge: {merchant}",
    "notice.recurring_changed": "A recurring charge changed: {merchant}",
    "notice.account_closed": "{account} was closed at the bank; its history is kept.",
    "notice.replace_unmatched": "{count} category change(s) could not be carried over to "
    "the new connection.",
    "notice.schema_drift": "Plaid added new data fields. {app} keeps them and may show them "
    "after an update.",
    "notice.info": "{bank}",
    # --- Options tab --------------------------------------------------------------------
    "options.group.schedule": "Schedule",
    "options.group.startup": "Startup and window",
    "options.group.notify": "Notifications",
    "options.group.backup": "Backup",
    "options.group.export": "Export",
    "options.group.advanced": "Advanced",
    "options.group.ai": "AI access",
    "options.restore_defaults": "&Restore defaults",
    "options.export": "E&xport settings…",
    "options.import": "&Import settings…",
    "options.browse": "&Browse…",
    "options.needs_action": "Bank connections that need you (always on)",
    "options.needs_action.help": "Re-login and other problems only you can fix are always shown.",
    "options.bad_number": "{setting}: enter a whole number.",
    "options.bad_value": "{setting}: choose one of the listed values.",
    "options.out_of_range": "{setting}: enter a number from {low} to {high}.",
    "options.bad_times": "Sync times: enter times like 06:00, 18:00 (24-hour clock), "
    "separated by commas.",
    "options.schedule_failed": "The new sync times could not be saved in Windows Task "
    "Scheduler. Try again, or reinstall {app} if it keeps failing.",
    "options.startup_failed": "Start with Windows could not be changed. Try again later.",
    "options.import_failed": "That file is not a settings file exported by {app}.",
    "options.imported": "Settings imported.",
    "options.imported_skipped": "Settings imported. These could not be used and kept their "
    "old values: {keys}.",
    "options.exported": "Settings saved to {path}. The file holds no keys or passwords.",
    "options.no_preview": "No features are in preview right now.",
    "options.preview_feature": "{name}",
    "setting.plaid.environment": "Plaid environment",
    "setting.plaid.environment.help": "Sandbox for testing; Production only with your own "
    "Production keys.",
    "setting.schedule.times": "Sync &times",
    "setting.schedule.times.help": "24-hour times, separated by commas. Missed times run as "
    "soon as the PC is on.",
    "setting.schedule.at_logon": "Sync when I sign &in",
    "setting.schedule.at_logon.help": "Brings data up to date each time you sign in to Windows.",
    "setting.schedule.after_wake": "Sync after &sleep",
    "setting.schedule.after_wake.help": "Brings data up to date when the PC wakes up.",
    "setting.schedule.paused_until": "Syncing paused",
    "setting.schedule.paused_until.help": "Pause and resume syncing from the tray menu.",
    "setting.startup.with_windows": "Start with &Windows",
    "setting.startup.with_windows.help": "Shows the tray icon when you sign in. Syncs run on "
    "schedule either way.",
    "setting.startup.close_to_tray": "&Close to tray",
    "setting.startup.close_to_tray.help": "Closing the window keeps {app} in the tray. Use "
    "Exit in the tray menu to quit.",
    "setting.notify.errors": "Sync &errors",
    "setting.notify.errors.help": "A notification when a bank can't be synced.",
    "setting.notify.recurring": "New or changed &recurring charges",
    "setting.notify.recurring.help": "A notification when a subscription or bill is new or "
    "changes its price or date.",
    "setting.notify.weekly_summary": "&Weekly summary",
    "setting.notify.weekly_summary.help": "Once a week: how many new transactions arrived.",
    "setting.backup.folder": "Backup &folder",
    "setting.backup.folder.help": "Choose a folder on another drive or a synced cloud folder "
    "if you can.",
    "setting.backup.schedule": "Back up a&utomatically",
    "setting.backup.schedule.help": "Each backup holds your data and your bank connections, "
    "encrypted with your backup passphrase.",
    "setting.backup.schedule.daily": "Every day",
    "setting.backup.schedule.weekly": "Every week",
    "setting.backup.schedule.off": "Never",
    "setting.backup.keep": "Backups to &keep",
    "setting.backup.keep.help": "Older ones are deleted; the newest good backup is always kept.",
    "setting.export.folder": "CSV export f&older",
    "setting.export.folder.help": "Empty means your Documents folder.",
    "setting.export.default_range_days": "Default date &range (days)",
    "setting.export.default_range_days.help": "How far back a CSV export reaches unless you "
    "choose dates.",
    "setting.advanced.log_level": "&Log detail",
    "setting.advanced.log_level.help": "More detail helps with bug reports. Logs never hold "
    "keys or account numbers.",
    "setting.advanced.log_level.debug": "Everything (for bug reports)",
    "setting.advanced.log_level.info": "Normal",
    "setting.advanced.log_level.warning": "Warnings and errors",
    "setting.advanced.log_level.error": "Errors only",
    "setting.advanced.preview_features": "Features in &preview",
    "setting.advanced.preview_features.help": "New features that are still being tried out. "
    "All are off until you turn them on.",
    "setting.ai.enabled": "Let AI apps read my data (&MCP)",
    "setting.ai.enabled.help": "Read-only. AI apps on this PC can answer questions about "
    "your money; they can never change anything.",
    "setting.ai.hidden_groups": "&Groups AI apps can't see",
    "setting.ai.hidden_groups.help": "Accounts in these groups are left out of every answer. "
    "Separate names with commas.",
    "setting.ai.allow_sql": "Allow &SQL queries",
    "setting.ai.allow_sql.help": "Lets an AI app write its own read-only queries over the views.",
    "setting.ai.http_enabled": "Local &web connection for AI apps",
    "setting.ai.http_enabled.help": "For apps that connect by address, such as Open WebUI. "
    "A token is always required.",
    "setting.ai.http_port": "&Port",
    "setting.ai.http_port.help": "If it is taken, the next free port is used.",
    "setting.ai.allow_other_devices": "Allow other &devices",
    "setting.ai.allow_other_devices.help": "Lets other computers on your network connect, "
    "still with the token. Leave off unless you need it.",
    "advanced.open_data": "Open &data folder",
    "advanced.rotate_key": "Change database &key…",
    "advanced.rotate_key_confirm": "Change the key that encrypts your data? This takes a "
    "moment, and AI access pauses until it is done. Make a new backup afterwards.",
    "advanced.plaid_keys": "Plaid &keys…",
    "advanced.import": "Import from &plaid-sync…",
    "advanced.import_ini": "Choose your plaid-sync settings file (.ini)",
    "advanced.import_db": "Choose your plaid-sync database",
    "advanced.import_delete": "After importing, securely delete the old plaid-sync files, "
    "which hold your bank keys in plain text?",
    "backup.now": "Back up &now",
    "backup.restore": "Res&tore…",
    "backup.change_passphrase": "Change backup &passphrase…",
    "backup.done": "Backup saved: {path}",
    "backup.failed": "The backup could not be made. Check that the backup folder exists and "
    "has free space, then try again.",
    "backup.no_folder": "Choose a backup folder first.",
    "backup.unavailable": "Backups are not available in this build.",
    # --- Secrets: Plaid keys, backup passphrase, restore ---------------------------------
    "keys.title": "Plaid keys",
    "keys.intro": "Enter the client ID and secret from the Keys page of your Plaid "
    "Dashboard. They are kept only in Windows Credential Manager.",
    "keys.warning": 'Never click "Get production access" in the Plaid Dashboard: it ends '
    "the free Trial for good.",
    "keys.client_id": "&Client ID:",
    "keys.secret": "&Secret:",
    "keys.environment": "&Environment:",
    "keys.env.sandbox": "Sandbox (test data)",
    "keys.env.production": "Production (your real banks)",
    "keys.need_client_id": "Enter the client ID.",
    "keys.need_secret": "Enter the secret.",
    "keys.bad_environment": "Choose Sandbox or Production.",
    "keys.save_failed": "The keys could not be saved in Windows Credential Manager. Try "
    "again, or restart Windows if it keeps failing.",
    "passphrase.title": "Backup passphrase",
    "passphrase.intro": "Backups are encrypted with this passphrase. You need it to restore "
    "on another PC. If every key and this passphrase are lost, the data is gone.",
    "passphrase.new": "&Passphrase (at least {n} characters):",
    "passphrase.confirm": "&Type it again:",
    "passphrase.too_short": "Use at least {n} characters.",
    "passphrase.mismatch": "The two passphrases are different.",
    "passphrase.save_failed": "The passphrase could not be saved in Windows Credential "
    "Manager. Try again.",
    "restore.title": "Restore from a backup",
    "restore.intro": "Choose a backup and enter its passphrase. Your data and every bank "
    "connection come back; nothing needs linking again.",
    "restore.file": "&Backup file:",
    "restore.passphrase": "&Passphrase:",
    "restore.need_file": "Choose a backup file.",
    "restore.need_passphrase": "Enter the backup's passphrase.",
    "restore.failed": "The backup could not be restored. Check the passphrase and that the "
    "file is a {app} backup, then try again.",
    "restore.restart": "To restore, {app} closes your data, restores the backup and opens "
    "again. Continue?",
    "restore.anyway": "Restore &anyway",
    "backup.error.token_missing": "A backup wasn't made because the sign-in for "
    "{connections} can't be read. Open Connections and re-login to that bank, then back "
    "up again.",
    "backup.restore.newer_connections": "These bank connections were added after this "
    "backup was made: {connections}. Restoring removes them from the app. Their sign-in "
    "stays saved on this PC, but adding them back means linking again, which uses one of "
    "your 10 bank connections. To keep them, cancel and restore a newer backup.",
    "backup.restore.client_id_mismatch": "The Plaid keys on this PC are not the ones this "
    "backup was made with, so its bank connections won't work. Enter the Plaid keys you "
    "used before, in Options or the recovery screen.",
    "backup.restore.busy": "The app's data is in use. Close other windows of the app, wait "
    "for the sync to finish, then try again.",
    "restore.done": "Restored. Your bank connections are back.",
    # --- Notifications (never for a successful sync) ------------------------------------
    "notify.needs_action.title": "{bank} needs you",
    "notify.needs_action.body": "Click to re-login so syncing can carry on.",
    "notify.error.title": "{bank} could not be synced",
    "notify.error.body": "Click to see what happened in the Activity tab.",
    "notify.consent.title": "{bank}: access ends in {days} days",
    "notify.consent.body": "Click to re-login and keep the bank connection working.",
    "notify.recurring.title": "Recurring charge",
    "notify.summary.title": "Your week",
    "notify.summary.body": "{count} new transactions arrived this week.",
    # --- Help -----------------------------------------------------------------------------
    "help.title": "{app} Help",
    "help.how_to_use": "How to use",
    "help.whats_next": "What's next",
    "help.missing": "The user guide is not included in this copy. You can read it on the "
    "project's web page.",
    "help.about": "&About…",
    # --- About (F36) ------------------------------------------------------------------------
    "about.title": "About {app}",
    "about.tab": "About",
    "about.notices": "Third-party notices",
    "about.notices_missing": "The third-party notices file is not included in this copy. "
    "It is in the source repository.",
    "about.version": "Version {version}",
    "about.provider": "Connects to banks through Plaid: {provider}.",
    "about.license": "Free software under the {license} license.",
    "about.source": "Source code: {url}",
    "about.upstream": "Based on plaid-sync by Matthew Bafford (MIT license).",
    "about.details": "Versions:",
    "provider.direct": "Direct, with your own Plaid keys",
    "provider.hosted": "Hosted",
    # --- Replace a connection (F38) ---------------------------------------------------------
    "replace.title": "Match accounts",
    "replace.intro": "Choose which new account carries on each old account's history, "
    'names and groups. Choose "No match" to leave an account\'s history on the old '
    "connection, which is kept as archived.",
    "replace.col_old": "Old account",
    "replace.col_new": "New account",
    "replace.no_match": "No match",
    "replace.taken_twice": "{account} and {other} are matched to the same new account. "
    "Choose a different one for one of them.",
    # --- Export to CSV (F10) ------------------------------------------------------------
    "export.button": "Export to &CSV…",
    "export.title": "Export to CSV",
    "export.intro": "Save one view of your data as a CSV file that Excel or Google Sheets "
    "can open. Amounts keep their currency; nothing is added up across currencies.",
    "export.view": "&Data:",
    "export.from": "&From:",
    "export.to": "&To:",
    "export.file": "&Save as:",
    "export.range_hint": "Clear a date to export from the start or up to today. Views "
    "without dates are exported whole.",
    "export.run": "&Export",
    "export.bad_range": "The From date is after the To date.",
    "export.need_file": "Choose where to save the file.",
    "export.no_data": "Your data can't be read right now. Wait for the sync to finish, "
    "then try again.",
    "export.failed": "The file could not be saved. Choose another folder or file name, "
    "then try again.",
    "export.done": "Saved {rows} rows of {view} to {path}.",
    "view.unknown": "{name}",
    "view.v_transactions": "Transactions",
    "view.v_pending": "Pending transactions",
    "view.v_transaction_changes": "Transaction changes",
    "view.v_accounts": "Accounts",
    "view.v_balances_latest": "Balances (latest)",
    "view.v_balances_history": "Balance history",
    "view.v_spending": "Spending",
    "view.v_monthly_by_category": "Monthly totals by category",
    "view.v_recurring": "Recurring charges",
    "view.v_recurring_history": "Recurring charge history",
    "view.v_card_due": "Card payments due",
    "view.v_loans": "Loans",
    "view.v_holdings_latest": "Investment holdings",
    "view.v_status": "Bank connection status",
    "view.v_resync_markers": "Resync markers",
    # --- App updates (F17): the app only opens the link; it never downloads -------------
    "update.available": "Version {version} is available.",
    "update.whats_new": "&What's new",
    "update.download": "&Download",
    "update.notes_title": "What's new in {version}",
    "update.no_notes": "The release has no notes.",
    "update.downloading": "Downloading version {version}…",
    "update.failed": "The update could not be downloaded or did not pass its check, "
    "so it was not run.",
    "update.failed_action": "The release page is open in your browser: download the "
    "installer there.",
    "update.notify.title": "{app} {version} is available",
    "update.notify.body": "Open {app} to see what's new and download it.",
    # --- AI access (F35) ----------------------------------------------------------------
    "ai.details": "Connection &details…",
    "ai.setup": "Set &up an AI app…",
    "ai.details_title": "AI access: connection details",
    "ai.url": "&Address:",
    "ai.token": "&Token:",
    "ai.not_running": "The web connection is off.",
    "ai.reveal": "&Show or hide token",
    "ai.copy": "&Copy address and token",
    "ai.rotate": "&Regenerate token…",
    "ai.rotate_confirm": "Make a new token? AI apps using the old one stop working until "
    "you give them the new one.",
    "ai.http_off": "Turn on AI access and the local web connection first, then apply.",
    "ai.other_devices_warning": "Let other computers on your network connect? They still "
    "need the token, but anyone on the network who gets it can read your financial data. "
    "Windows may ask whether to let {cli} through the firewall: allow private networks "
    "only.",
    "ai.setup_title": "Set up an AI app",
    "ai.copy_setup": "&Copy",
    "ai.copied": "Copied. Paste it where the steps say.",
    "ai.client.claude_desktop": "Claude Desktop",
    "ai.client.claude_desktop.steps": "In Claude Desktop open Settings, Developer, Edit "
    "Config, and add the copied entry under mcpServers. Then quit Claude Desktop from its "
    "tray icon and start it again.",
    "ai.client.claude_code": "Claude Code",
    "ai.client.claude_code.steps": "Paste the copied command into a terminal and run it "
    "once. Then /mcp in Claude Code shows the connection.",
    "ai.client.lm_studio": "LM Studio",
    "ai.client.lm_studio.steps": "In LM Studio open Program, Install, Edit mcp.json, and "
    "add the copied entry. Pick a model that supports tool use.",
    "ai.client.open_webui": "Open WebUI",
    "ai.client.open_webui.steps": "In Open WebUI open Admin Settings, External Tools, add "
    "an MCP (Streamable HTTP) server, and paste the copied address and Bearer token. "
    "Keep {app} running while you use it.",
    # --- Recovery screen (F31) ------------------------------------------------------------
    "recovery.title": "{app} can't open your data",
    "recovery.body": "The keys {app} keeps in Windows Credential Manager are missing or "
    "don't match your data. This happens after a Windows reinstall or when Credential "
    "Manager was cleared. Restore from a backup with its passphrase: your data and bank "
    "connections come back without linking any bank again. If only the Plaid keys are "
    "missing, enter them again.",
    "recovery.restore": "&Restore from a backup…",
    "recovery.keys": "Enter Plaid &keys…",
    "recovery.retry": "&Try again",
    "recovery.quit": "&Quit",
    # --- First-run wizard (F29) -----------------------------------------------------------
    "wizard.title": "Set up {app}",
    "wizard.welcome.title": "Welcome",
    "wizard.welcome.body": "{app} keeps an encrypted copy of your bank data on this PC "
    "and brings it up to date a few times a day. This takes a few minutes: your Plaid "
    "keys, a backup passphrase and folder, when to sync, and then your first bank.",
    "wizard.backup.title": "Backups",
    "wizard.backup.body": "Backups hold your data and your bank connections, encrypted "
    "with your passphrase. With a backup you can move to a new PC without linking any "
    "bank again.",
    "wizard.backup_folder_name": "{app} Backups",
    "wizard.schedule.title": "When to sync",
    "wizard.schedule.body": "{app} syncs at these times, and catches up after the PC was "
    "off or asleep. You can change them later in Options.",
    "wizard.finish.title": "Ready",
    "wizard.finish.body": "Next, add your first bank. Each bank connection uses one of "
    "the bank connections your Plaid plan allows, for good, so add each bank only once.",
    "wizard.finish.add_bank": "&Add my first bank now",
    "phase.plan": "getting ready",
    "phase.fresh": "new transactions and balances",
    "phase.detail": "cards, loans, investments and recurring charges",
    "phase.commit": "saving",
    "phase.done": "done",
    "step.item": "checking the connection",
    "step.accounts": "balances",
    "step.refresh": "asking the bank for the newest data",
    "step.transactions": "transactions",
    "step.liabilities": "cards and loans",
    "step.holdings": "investments",
    "step.investments": "investments",
    "step.investment_transactions": "investment activity",
    "step.recurring": "recurring charges",
    "step.other": "working",
    "waiting.retry": "waiting for Plaid, retry in {seconds} s",
    "progress.bank_waiting": "{bank}: waiting for Plaid, retry in {seconds} s",
    "progress.bank_step": "{bank}: {step}",
    "progress.bank_done": "{bank}: done",
    "progress.bank_failed": "{bank}: did not finish",
    "progress.bank_cancelled": "{bank}: cancelled",
    # --- Time ---------------------------------------------------------------------------
    "time.never": "never",
    "time.today_at": "{time}",
    "time.yesterday_at": "yesterday at {time}",
    "time.date_at": "{date} at {time}",
    "time.seconds": "{n} seconds",
    "time.minute": "1 minute",
    "time.minutes": "{n} minutes",
    "time.hour": "1 hour",
    "time.hours": "{n} hours",
    "time.day": "1 day",
    "time.days": "{n} days",
    # --- Worker results (lane D's MessageKey) --------------------------------------------
    "worker.skipped_running": "A sync is already running. This one was skipped.",
    "worker.skipped_paused": "Syncing is paused. Resume it from the tray menu to sync.",
    "worker.busy": "{app} is busy with a sync. Try again when it finishes.",
    "worker.link_abandoned": "The bank was not connected. You can try again any time; "
    "nothing was used up.",
    "worker.link_failed": "The bank could not be connected. Try again later, or copy the "
    "details if it keeps happening.",
    "worker.link_record_failed": "The bank connection was created and its sign-in saved, but "
    "the app couldn't record it. Restart the app; don't link this bank again.",
    "worker.budget_exhausted": "No bank connections are left on your Plaid plan, so nothing "
    "was linked.",
    "worker.secrets_unavailable": "{app} can't read its keys. Open {app} to restore from a "
    "backup or enter your Plaid keys again.",
    "worker.schema_too_new": "Your data was saved by a newer version of {app}. Install the "
    "newest version to open it.",
    "worker.usage": "{app} hit an internal problem. Copy the details and report it.",
    "worker.internal_error": "Something went wrong inside {app}. Copy the details and report "
    "it; your data is safe.",
    "worker.update_available": "{app} {version} is available.",
    "worker.up_to_date": "{app} is up to date.",
    "worker.key_rotated": "The database key was changed. Make a new backup now, so your "
    "newest backup opens with the new key.",
    "worker.key_rotation_failed": "The database key could not be changed. Your data is safe "
    "and still opens with the old key; try again later.",
    "worker.database_in_use": "Another program is using your data right now. Close it, or "
    "try again in a minute.",
    "worker.rebuilt": "Your data was rebuilt from what {app} already had. Nothing was "
    "downloaded again.",
    "worker.imported": "Your plaid-sync bank connections were imported. Nothing needs "
    "linking again.",
    "worker.import_failed": "The plaid-sync files could not be imported. Check that you "
    "chose the right settings file and database, then try again.",
    "worker.account_purged": "The account's history was deleted.",
    "worker.task_registered": "Scheduled syncing is set up.",
    "worker.task_unregistered": "Scheduled syncing is turned off.",
    "worker.task_failed": "Scheduled syncing could not be changed in Windows Task "
    "Scheduler. Try again, or reinstall {app} if it keeps failing.",
    "worker.uninstall_cleanup_done": "Your bank connections were disconnected and {app}'s "
    "saved keys and scheduled task were removed.",
    "worker.uninstall_cleanup_partial": "Some of {app}'s bank connections, saved keys or "
    "its scheduled task could not be removed. Run the uninstaller again, or remove the "
    "bank connections in the Plaid Dashboard.",
    "worker.imported_leftovers_not_deleted": "Your plaid-sync bank connections were imported, "
    "but these old files could not be deleted: {files}. They hold your bank keys in plain "
    "text: delete them yourself now.",
    "worker.start_failed": "{app} could not start its sync program. Reinstall {app} if this "
    "keeps happening.",
    # --- Errors -------------------------------------------------------------------------
    "error.title": "{app}",
    "error.what_to_do": "What to do: {action}",
    "error.details": "Error code: {code}\nRequest ID: {request_id}",
    "error.details_code": "Error code: {code}",
    "error.ITEM_LOGIN_REQUIRED": "{bank} needs you to log in again.",
    "error.ITEM_LOGIN_REQUIRED.do": "Choose Re-login to {bank} and sign in at your bank.",
    "error.ITEM_LOCKED": "{bank} has locked access to your account.",
    "error.ITEM_LOCKED.do": "Unlock your account on the bank's website, then re-login.",
    "error.USER_SETUP_REQUIRED": "{bank} needs you to finish a step on its website.",
    "error.USER_SETUP_REQUIRED.do": "Sign in on the bank's website and finish any setup it "
    "asks for, then re-login.",
    "error.PASSWORD_RESET_REQUIRED": "{bank} needs you to reset your password.",
    "error.PASSWORD_RESET_REQUIRED.do": "Reset your password on the bank's website, then re-login.",
    "error.INVALID_UPDATED_USERNAME": "The re-login to {bank} used a different username.",
    "error.INVALID_UPDATED_USERNAME.do": "Re-login with the original username, with the same "
    "capital letters.",
    "error.ITEM_NOT_FOUND": "The connection to {bank} was removed or its access revoked.",
    "error.ITEM_NOT_FOUND.do": "Add the bank again from Connections. This uses one of your "
    "bank connections.",
    "error.NO_ACCOUNTS": "{bank} no longer shares any open accounts.",
    "error.NO_ACCOUNTS.do": "Choose Add or remove accounts for {bank}, or disconnect it.",
    "error.link_not_saved": "The bank connection was created but couldn't be saved on this "
    "PC. Don't link this bank again: it would use another of your 10 bank connections. "
    "Copy details and report it.",
    "error.link_may_exist": "The connection may have been created. Before linking again, "
    "wait a minute and check Connections; linking again could use another of your 10 bank "
    "connections.",
    "error.link_record_failed": "The bank connection was created and its sign-in saved, but "
    "the app couldn't record it. Restart the app; don't link this bank again.",
    # --- Local Link page in the browser (lane C supplies these keys) -----------------------
    "link.page_title": "Connect a bank",
    "link.intro": "Click the button to open Plaid Link and choose your bank.",
    "link.open": "Open Plaid Link",
    "link.working": "Saving the connection. Keep this tab open.",
    "link.done": "Done. You can close this tab.",
    "link.closed": "Link was closed. You can close this tab.",
    "link.failed": "The connection could not be saved. Return to the app for details.",
    "error.transient": "{bank} could not be reached just now.",
    "error.transient.do": "Nothing to do: {app} tries again on the next sync.",
    "error.unknown": "Something unexpected went wrong with {bank}.",
    "error.unknown.do": "{app} tries again on the next sync. If it keeps happening, copy the "
    "details and report it.",
    "health.ok": "Up to date",
    "health.login_required": "Needs re-login",
    "health.needs_action": "Needs attention",
    "health.error": "Sync problem",
    "health.disconnected": "Disconnected",
    "health.removed": "Removed",
    "health.archived": "Replaced",
    "health.stale": "Not synced for {age}",
    "health.history_loading": "History still loading",
    # --- Products -----------------------------------------------------------------------
    "product.transactions": "Transactions",
    "product.liabilities": "Cards and loans",
    "product.investments": "Investments",
    "product.recurring": "Recurring charges",
    "product.not_applicable": "{product}: not provided by this bank",
    "product.not_enabled": "{product}: not available on this plan",
    "product.not_ready": "{product}: still loading",
}

_FORMATTER = string.Formatter()


def has(key: str) -> bool:
    return key in TEXT


def placeholders(key: str) -> set[str]:
    """Names a key's text expects (besides `app`)."""
    return {f for _, f, _, _ in _FORMATTER.parse(TEXT[key]) if f} - {"app"}


class _Args(dict[str, object]):
    def __missing__(self, key: str) -> str:
        return ""


def t(key: str, /, **args: object) -> str:
    """The text for `key` with its arguments filled in. An unknown key is a bug: it is
    logged and the key itself is shown rather than crashing the tray."""
    text = TEXT.get(key)
    if text is None:
        log.error("missing glossary key %s", key)
        return key
    values = _Args(app=identity().display_name)
    values.update(args)
    return _FORMATTER.vformat(text, (), values)


def t_or(key: str | None, fallback: str, /, **args: object) -> str:
    """`t(key)` when the key is known, else `t(fallback)` (keys from other processes)."""
    return t(key if key and key in TEXT else fallback, **args)
