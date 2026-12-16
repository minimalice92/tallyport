# SPDX-License-Identifier: Apache-2.0
"""Composition of the window and the app's start-up: which tabs exist, what runs
once the tray is up (first-run wizard, notifications), Help, and what happens when
the services can't be built (recovery screen, F31)."""

from __future__ import annotations

import logging
from typing import Any

from tallyport.branding import Identity
from tallyport.contracts.platform import SecretUnavailable
from tallyport.ui.errors import UserMessage
from tallyport.ui.glossary import t

log = logging.getLogger(__name__)


def recovery_errors() -> tuple[type[BaseException], ...]:
    """Errors that mean the keys can't be read: SecretUnavailable (and lane B's
    subclasses) and a database key that doesn't open the database."""
    from tallyport.storage.cipher import WrongKeyError

    return (SecretUnavailable, WrongKeyError)


def page_factories() -> list[Any]:  # pragma: no cover (needs a display)
    from tallyport.ui.wxui.activity import ActivityPage
    from tallyport.ui.wxui.connections import ConnectionsPage
    from tallyport.ui.wxui.general import GeneralPage
    from tallyport.ui.wxui.options import OptionsPage

    return [GeneralPage, ConnectionsPage, ActivityPage, OptionsPage]


def attach(app: Any) -> None:  # pragma: no cover (needs a display)
    """Hooks that run once the tray is up."""


def show_help(app: Any) -> None:  # pragma: no cover (needs a display)
    app.open("general")


def start_services(identity: Identity) -> Any:  # pragma: no cover (real services)
    from tallyport.ui import wiring
    from tallyport.ui.wxui.dialogs import show_message

    try:
        return wiring.build_services(identity)
    except wiring.ServicesNotWired as ex:
        log.error("tray services are not wired in this build: %s", ex)
        show_message(None, UserMessage(t("worker.internal_error"), "", "NOT_WIRED"))
    except recovery_errors() as ex:
        log.error("keys unavailable at start: %s", type(ex).__name__)
        show_message(None, UserMessage(t("worker.secrets_unavailable"), "", "SECRETS"))
    return None
