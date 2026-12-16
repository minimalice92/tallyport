# SPDX-License-Identifier: Apache-2.0
"""Actionable messages (plan: Every error is actionable).

Each message says what happened and what to do, and offers Copy details, which
copies the error code and the Plaid request ID only: never secrets or amounts.
"""

from __future__ import annotations

from dataclasses import dataclass

from tallyport.contracts.products import ErrorAction, classify
from tallyport.contracts.worker import ExitCode
from tallyport.ui.glossary import has, t, t_or
from tallyport.ui.workerclient import JobResult

# Error codes with their own words; others fall back by ErrorAction.
_SPECIFIC = frozenset(
    {
        "ITEM_LOGIN_REQUIRED",
        "ITEM_LOCKED",
        "USER_SETUP_REQUIRED",
        "PASSWORD_RESET_REQUIRED",
        "INVALID_UPDATED_USERNAME",
        "ITEM_NOT_FOUND",
        "NO_ACCOUNTS",
    }
)


@dataclass(frozen=True)
class UserMessage:
    text: str  # what happened
    action: str  # what to do
    error_code: str | None = None
    request_id: str | None = None
    is_error: bool = True

    @property
    def details(self) -> str:
        """What Copy details puts on the clipboard: code and request ID only."""
        if not self.error_code:
            return ""
        if self.request_id:
            return t("error.details", code=self.error_code, request_id=self.request_id)
        return t("error.details_code", code=self.error_code)

    @property
    def body(self) -> str:
        if not self.action:
            return self.text
        return f"{self.text}\n\n{t('error.what_to_do', action=self.action)}"


# Link outcomes (lane C's link session): the bank connection may exist, so the text
# says not to link again; it carries its own advice (Copy details, Connections).
_LINK_OUTCOMES = {
    "LINK_NOT_SAVED": "error.link_not_saved",
    "LINK_MAY_EXIST": "error.link_may_exist",
    "LINK_RECORD_FAILED": "error.link_record_failed",
}


def bank_error(error_code: str, bank: str, request_id: str | None = None) -> UserMessage:
    """The message for a Plaid error_code at one bank (plan: errors table)."""
    if error_code in _LINK_OUTCOMES:
        return UserMessage(
            text=t(_LINK_OUTCOMES[error_code], bank=bank),
            action="",
            error_code=error_code,
            request_id=request_id,
        )
    if error_code in _SPECIFIC:
        key = f"error.{error_code}"
    elif classify(error_code) is ErrorAction.TRANSIENT:
        key = "error.transient"
    else:
        key = "error.unknown"
    return UserMessage(
        text=t(key, bank=bank),
        action=t(f"{key}.do", bank=bank),
        error_code=error_code,
        request_id=request_id,
    )


# Worker exit codes the tray reports in its own words when the status file says nothing.
_EXIT_KEYS = {
    ExitCode.SKIPPED_RUNNING: "worker.skipped_running",
    ExitCode.SKIPPED_PAUSED: "worker.skipped_paused",
    ExitCode.LINK_ABANDONED: "worker.link_abandoned",
    ExitCode.SECRETS_UNAVAILABLE: "worker.secrets_unavailable",
    ExitCode.SCHEMA_TOO_NEW: "worker.schema_too_new",
    ExitCode.BUDGET_EXHAUSTED: "worker.budget_exhausted",
    ExitCode.USAGE: "worker.usage",
    ExitCode.INTERNAL: "worker.internal_error",
}
_NOT_ERRORS = frozenset(
    {"worker.skipped_running", "worker.skipped_paused", "worker.link_abandoned"}
)


def job_message(result: JobResult, bank_names: dict[str, str] | None = None) -> UserMessage | None:
    """What to tell the user when a worker command they started ends. None: nothing
    to say (success: the UI shows the result in place, never a notification)."""
    names = bank_names or {}
    code = result.code
    status = result.status
    failing = [b for b in (status.banks if status else []) if b.error_code]
    for b in failing:  # "don't link again" outranks the worker's general message
        if b.error_code in _LINK_OUTCOMES:
            return bank_error(
                str(b.error_code), names.get(b.item_id) or b.institution_name, b.request_id
            )
    if code in (ExitCode.OK, ExitCode.CANCELLED):
        return None
    key = result.message_key if result.message_key and has(result.message_key) else None
    if key is None and code is not None:
        key = _EXIT_KEYS.get(code)
    if key is None and failing:
        b = failing[0]
        return bank_error(
            str(b.error_code), names.get(b.item_id) or b.institution_name, b.request_id
        )
    if key is None:
        key = "worker.internal_error"
    detail_code = failing[0].error_code if failing else f"EXIT_{result.exit_code}"
    request_id = failing[0].request_id if failing else None
    version = status.update_available if status else None
    return UserMessage(
        text=t_or(key, "worker.internal_error", version=version or ""),
        action="",
        error_code=None if key in _NOT_ERRORS else detail_code,
        request_id=request_id,
        is_error=key not in _NOT_ERRORS,
    )
