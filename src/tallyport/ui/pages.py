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


def ui_state_file(services: Any) -> Any:
    """Next to the logs, in the app's data folder (tests point log_dir at a temp dir)."""
    from tallyport.ui.uistate import FILE_NAME, UiStateFile

    return UiStateFile(services.log_dir.parent / FILE_NAME)


def attach(app: Any) -> None:  # pragma: no cover (needs a display)
    """Hooks that run once the tray is up: notifications, the recovery screen when a
    sync finds the keys gone, and the first-run wizard."""
    import wx

    from tallyport.ui import wizard
    from tallyport.ui.notifications import NotificationCenter
    from tallyport.ui.wxui.notify import WxNotifier

    c = app.controller
    state_file = ui_state_file(app.services)
    notifier = None
    try:
        notifier = WxNotifier(app.services.identity, app.tray)
        app.notifications = NotificationCenter(c, notifier, state_file, app.on_action)
        c.listeners.append(app.notifications)
    except Exception:
        log.exception("notifications unavailable")
    from tallyport.ui.updates import UpdateWatcher

    attach_ai(app)
    center = getattr(app, "notifications", None)
    app.updates = UpdateWatcher(
        c, state_file, notifier, app.on_action, state=center.state if center else None
    )
    c.listeners.append(app.updates)
    c.on_recovery = lambda: wx.CallAfter(recover_running, app)
    c.on_restore = lambda: wx.CallAfter(restore_running, app)
    state = state_file.load()
    if wizard.needed(state):
        wx.CallAfter(run_wizard, app, state_file)


def attach_ai(app: Any) -> None:  # pragma: no cover (real child process)
    """Supervise lane I's HTTP server process (ai.enabled and ai.http_enabled)."""
    import wx

    from tallyport.ui.aiaccess import AiHost, Tokens, lane_i_factory

    s, c = app.services, app.controller
    if s.secrets is None:
        return
    c.ai = AiHost(
        s.settings,
        lane_i_factory(s.identity),
        Tokens(s.secrets, s.identity),
        on_port=lambda _p: wx.CallAfter(c.emit_status),
    )
    c.listeners.append(c.ai)
    c.ai.apply()


def run_wizard(app: Any, state_file: Any) -> None:  # pragma: no cover (needs a display)
    from tallyport.ui.wxui.wizard import FirstRunWizard

    state = state_file.load()  # the notification center may have saved since
    add_bank = FirstRunWizard(None, app.controller, state).run()
    if not state.wizard_done:
        return
    current = state_file.load()
    current.wizard_done = True
    state_file.save(current)
    if getattr(app, "notifications", None) is not None:
        app.notifications.state.wizard_done = True
    app.open("general")
    if add_bank:
        app.open("connections")
        page = app.window.page("connections")
        if page is not None:
            page.start_add()


def _backup_folder(app: Any) -> str:
    try:
        return str(app.services.settings.get("backup.folder") or "")
    except Exception:
        log.exception("could not read the backup folder")
        return ""


def _restart(app: Any, *, sync: bool = False) -> None:  # pragma: no cover (display)
    """Open the services again and put up a new tray; quit if they can't be opened."""
    from tallyport.ui.app import TrayApp

    services = start_services(app.services.identity)
    if services is None:
        app.app.ExitMainLoop()
        return
    app.app.tray_app = TrayApp(
        app.app,
        services,
        open_tab="general" if not sync else None,
        exit_fallback_s=app.exit_fallback_s,
    )
    if sync:
        app.app.tray_app.controller.sync_now()


def recover_running(app: Any) -> None:  # pragma: no cover (needs a display)
    """A worker reported the keys unavailable: close the data, offer Restore or new
    Plaid keys (recovery screen), then start again and sync."""
    from tallyport.ui import wiring
    from tallyport.ui.wxui import recovery

    folder = _backup_folder(app)
    app.shutdown()
    kit = wiring.recovery_kit(app.services.identity)
    if recovery.ask(None, kit, folder) is recovery.Outcome.RETRY:
        _restart(app, sync=True)
    else:
        app.app.ExitMainLoop()


def restore_running(app: Any) -> None:  # pragma: no cover (needs a display)
    """Options → Restore: the restore replaces the database, so the tray closes it
    first, restores with the recovery kit, and starts again on the restored data."""
    from tallyport.ui import wiring
    from tallyport.ui.errors import UserMessage as Msg
    from tallyport.ui.wxui.dialogs import show_message
    from tallyport.ui.wxui.secrets import RestoreDialog, run_dialog

    folder = _backup_folder(app)
    app.shutdown()
    kit = wiring.recovery_kit(app.services.identity)
    restored = run_dialog(RestoreDialog(None, kit, folder))
    _restart(app)
    if restored:
        show_message(None, Msg(t("restore.done"), "", is_error=False))


def show_help(app: Any, topic: str = "how_to_use") -> None:  # pragma: no cover (display)
    from tallyport.ui.wxui.help import HelpDialog

    HelpDialog(None, app.controller, topic).Show()


def start_services(identity: Identity) -> Any:  # pragma: no cover (real services)
    """Build the services; if the keys can't open the database, show the recovery
    screen until the user restores, re-enters keys and it opens, or quits."""
    from tallyport.storage.cipher import DatabaseBusy
    from tallyport.storage.migrator import SchemaTooNew
    from tallyport.ui import wiring
    from tallyport.ui.wxui import recovery
    from tallyport.ui.wxui.dialogs import show_message

    while True:
        try:
            return wiring.build_services(identity)
        except SchemaTooNew:
            log.error("the database is from a newer version")
            show_message(None, UserMessage(t("worker.schema_too_new"), "", "SCHEMA_TOO_NEW"))
            return None
        except DatabaseBusy:  # still busy after the retries (another process migrating)
            log.error("the database stayed busy at start")
            show_message(None, UserMessage(t("worker.database_in_use"), "", "DATABASE_IN_USE"))
            return None
        except recovery_errors() as ex:
            log.error("keys unavailable at start: %s", type(ex).__name__)
            kit = wiring.recovery_kit(identity)
            if recovery.ask(None, kit) is not recovery.Outcome.RETRY:
                return None
