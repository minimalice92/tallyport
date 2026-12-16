# SPDX-License-Identifier: Apache-2.0
"""Worker commands, exit codes, status output, progress.json and the cancel request.

The worker (`<app-id>-worker.exe`, lane D) is the only process that calls Plaid
and writes Plaid data (rule 5). The tray and Task Scheduler start it with one of
COMMANDS; it prints nothing to a console (windowed build, rule 19) and reports
through its exit code, the database, `progress.json` and, for commands the tray
waits on, a status file named by `--status-file`.

Formats carry a `version`; readers accept the current and the previous version.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import asdict, dataclass, field
from enum import IntEnum, StrEnum
from typing import Any, Final

WORKER_FORMAT_VERSION: Final = 1
PROGRESS_FORMAT_VERSION: Final = 1


class Command(StrEnum):
    """`worker.exe <command> [options]`."""

    SYNC = "sync"  # --trigger T [--refresh] [--no-jitter]
    LINK = "link"  # --status-file F : new bank via local Link page; exchange first (rule 17)
    RELOGIN = "relogin"  # --item ID --status-file F : update mode
    UPDATE_ACCOUNTS = "update-accounts"  # --item ID --status-file F : account selection (F25)
    # Replace a connection (F38) runs in two phases, because the user confirms matches
    # in the tray's assign-accounts dialog in between:
    REPLACE = "replace"  # --old-item ID --status-file F : link again; status gets account_matches
    # --old-item ID --new-item ID --matches-file F --status-file F : re-point account_keys,
    # archive the old connection, carry overrides across, record resync markers
    REPLACE_APPLY = "replace-apply"
    REMOVE = "remove"  # --item ID [--keep-data] --status-file F : /item/remove, archive
    STATUS = "status"  # --status-file F : health summary, no Plaid calls
    CHECK_UPDATE = "check-update"  # --status-file F : GitHub release feed, once a day
    # --status-file F : rotate the database key (Options > Advanced). No Plaid calls;
    # holds the sync mutex, exits SKIPPED_RUNNING if a sync holds it. Added in contract v2.
    ROTATE_KEY = "rotate-key"
    # --status-file F [--tables T,...] : re-derive normalized tables from plaid_json (N9),
    # no Plaid calls; holds the sync mutex. Added in contract v3.
    REBUILD = "rebuild"
    # --ini PATH --db PATH --status-file F [--secure-delete] : one-time import from
    # plaid-sync (F18); calls the provider's get_item per imported token. Added in v3.
    IMPORT_UPSTREAM = "import-upstream"
    # The installer's calls (lane H). Added in v4.
    # register-task --status-file F : (re-)register the scheduled task from settings.
    REGISTER_TASK = "register-task"
    # unregister-task --status-file F : remove the scheduled task; succeeds if absent.
    UNREGISTER_TASK = "unregister-task"
    # uninstall-cleanup --status-file F [--disconnect-banks] [--delete-backups] :
    # unregister the task; with --disconnect-banks call the provider's remove for every
    # connection (the user ticked it; irreversible, never a default); with
    # --delete-backups delete the backup folder's backup files (only names the backup
    # module recognises). Deleting the database, logs and Credential Manager entries
    # is the installer's own step after this returns.
    UNINSTALL_CLEANUP = "uninstall-cleanup"
    # purge-account --account-key K --status-file F : permanently delete the stored
    # Plaid rows (transactions, balances, liabilities, holdings, investment
    # transactions) of one EXCLUDED account; refuses an included account (exit 64).
    # The account_keys row, nickname and group stay, so re-including it later starts
    # clean. Writes an `exclude` resync marker (an existing reason, so the view's
    # documented values stay). The tray confirms first. Added in v5.
    PURGE_ACCOUNT = "purge-account"


class Trigger(StrEnum):
    SCHEDULE = "schedule"
    LOGON = "logon"
    WAKE = "wake"
    MANUAL = "manual"  # Sync now from the tray
    CATCH_UP = "catch-up"  # missed start
    LINK = "link"  # first sync right after a new link


class ExitCode(IntEnum):
    OK = 0  # every bank synced (or the command succeeded)
    PARTIAL = 1  # at least one bank failed; others committed
    FAILED = 2  # nothing committed (e.g. network down for every bank)
    NEEDS_USER = 3  # a bank needs re-login or other user action; others fine
    SKIPPED_RUNNING = 4  # another sync holds the mutex: logged "skipped"
    SKIPPED_PAUSED = 5  # Pause syncing is on: logged "skipped: paused"
    CANCELLED = 6  # user cancelled; banks already committed stay committed
    LINK_ABANDONED = 7  # Link closed with no public token: no Item created
    SECRETS_UNAVAILABLE = 8  # key or tokens unreadable: tray opens the recovery screen (F31)
    SCHEMA_TOO_NEW = 9  # database from a newer version
    BUDGET_EXHAUSTED = 10  # no connection slots left; nothing was linked
    USAGE = 64  # bad arguments
    INTERNAL = 70  # unexpected error, crash logged


class RunResult(StrEnum):
    """sync_runs.result and sync_run_items.result."""

    RUNNING = "running"
    OK = "ok"
    PARTIAL = "partial"
    FAILED = "failed"
    NEEDS_USER = "needs_user"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


@dataclass
class BankStatus:
    item_id: str
    institution_name: str
    health: str  # v_status.health values
    error_code: str | None = None
    request_id: str | None = None  # for Copy details; never secrets or amounts


@dataclass
class AccountMatch:
    """One suggested (replace) or confirmed (replace-apply matches file) account pairing.
    Names and masks only: never balances or numbers beyond the bank's own mask."""

    old_account_key: str
    new_account_id: str | None  # None: no match, the key is left on the old connection
    new_name: str | None = None
    new_mask: str | None = None
    score: int = 0  # 0..100, from type, subtype, mask and name


@dataclass
class WorkerStatus:
    """Written to --status-file as JSON (temp file + rename)."""

    command: str
    exit_code: int
    run_id: int | None = None
    message_key: str | None = None  # glossary key for the tray's message
    banks: list[BankStatus] = field(default_factory=list)
    item_id: str | None = None  # link/relogin/replace: the Item concerned
    update_available: str | None = None  # check-update: newer version, if any
    account_matches: list[AccountMatch] = field(default_factory=list)  # replace phase 1
    version: int = WORKER_FORMAT_VERSION

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


# progress.json may hold exactly these keys and nothing else (rule 20).
PROGRESS_KEYS: Final = frozenset(
    {
        "version",
        "run_id",
        "percent",
        "phase",
        "bank",
        "step",
        "seconds_remaining",
        "cancel_requested",
        "state",
        "updated_at",
        "banks",
    }
)


class ProgressState(StrEnum):
    RUNNING = "running"
    WAITING = "waiting"  # "waiting for Plaid, retry in 15 s"
    DONE = "done"  # percent is 100 only in this state, after the final commit
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass
class BankProgress:
    """One bank's line in the General tab: its step and its own small progress."""

    connection_id: str  # item_id; stable even when two logins share a bank name
    bank: str  # display name: the connection's nickname, else the bank's name
    step: str | None  # glossary key
    percent: float
    state: str = "running"  # ProgressState value
    retry_in_s: int | None = None  # state "waiting": seconds until the retry (v3)


@dataclass
class Progress:
    """%LOCALAPPDATA%\\<app-id>\\progress.json, written up to 4 times a second by
    writing a temp file and renaming it over the old one."""

    run_id: int
    percent: float  # 0..100, never decreases within a run; 100 only when state=done
    phase: str  # Phase value or "plan" / "commit"
    bank: str | None  # the bank's nickname (user-chosen display name), never numbers
    step: str | None  # glossary key of the step, e.g. "step.transactions"
    seconds_remaining: int | None
    cancel_requested: bool
    state: str = ProgressState.RUNNING
    updated_at: str = ""
    banks: list[BankProgress] = field(default_factory=list)  # banks in this run, in order
    version: int = PROGRESS_FORMAT_VERSION

    def to_json(self) -> str:
        d = asdict(self)
        if not self.updated_at:
            d["updated_at"] = dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds")
        assert set(d) == PROGRESS_KEYS
        return json.dumps(d, sort_keys=True)


def parse_progress(text: str) -> Progress | None:
    """Tray side: accept the current and previous version; ignore anything else."""
    try:
        d: dict[str, Any] = json.loads(text)
    except ValueError:
        return None
    if d.get("version") not in (PROGRESS_FORMAT_VERSION, PROGRESS_FORMAT_VERSION - 1):
        return None
    if not set(d) <= PROGRESS_KEYS:
        return None
    try:
        banks = [BankProgress(**b) for b in d.pop("banks", [])]
        return Progress(**d, banks=banks)
    except TypeError:
        return None


@dataclass
class CancelRequest:
    """The tray writes %LOCALAPPDATA%\\<app-id>\\cancel.request (temp + rename); the
    worker checks it between pages and steps, rolls back only the bank in flight,
    then deletes it. A request for another run_id is ignored and deleted."""

    run_id: int
    requested_at: str
    version: int = WORKER_FORMAT_VERSION

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)
