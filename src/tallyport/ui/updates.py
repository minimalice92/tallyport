# SPDX-License-Identifier: Apache-2.0
"""App updates (F17): once a day the tray runs `worker check-update` hidden (the
worker itself skips when not due), reads lane D's cached result, and shows a quiet
line on the General tab with What's new and Download. Download only opens the
release link in the default browser: the app never downloads or installs anything.
One notification per new version."""

from __future__ import annotations

import logging
import webbrowser
from collections.abc import Callable
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from tallyport.contracts.platform import NotificationKind, Notifier
from tallyport.contracts.services import ReleaseInfo
from tallyport.contracts.settings import SettingsStore
from tallyport.contracts.worker import Command
from tallyport.ui.uistate import UiState, UiStateFile

if TYPE_CHECKING:
    from tallyport.ui.controller import TrayController

log = logging.getLogger(__name__)
CHECK_EVERY_S = 24 * 3600.0
FIRST_CHECK_AFTER_S = 120.0  # let the tray settle after logon first
DOWNLOAD_HOSTS = frozenset({"github.com"})
OPTIONAL_KINDS = ("notify.errors", "notify.recurring", "notify.weekly_summary")


def default_source(settings: SettingsStore) -> ReleaseInfo | None:  # pragma: no cover
    from tallyport.worker.update_check import cached_release

    return cached_release(settings)


def safe_url(url: str) -> bool:
    """Only an https link on the release host is ever opened."""
    parts = urlsplit(url)
    return parts.scheme == "https" and (parts.hostname or "") in DOWNLOAD_HOSTS


def open_download(release: ReleaseInfo, opener: Callable[[str], object] = webbrowser.open) -> bool:
    """Open the release page or installer link in the browser for the user to click."""
    if not safe_url(release.url):
        log.warning("refused to open an unexpected update link")
        return False
    opener(release.url)
    return True


def wants_update_notice(settings: SettingsStore) -> bool:
    """No setting of its own: an update is told unless every optional notification
    kind is turned off."""
    for key in OPTIONAL_KINDS:
        try:
            if settings.get(key):
                return True
        except Exception:
            log.exception("could not read %s", key)
    return False


class UpdateWatcher:
    """Controller listener: runs the daily check and keeps `controller.release`."""

    def __init__(
        self,
        controller: TrayController,
        state_file: UiStateFile,
        notifier: Notifier | None = None,
        on_click: Callable[[str], None] | None = None,
        source: Callable[[SettingsStore], ReleaseInfo | None] = default_source,
        state: UiState | None = None,
    ) -> None:
        self.c = controller
        self.file = state_file
        self.notifier = notifier
        self.on_click = on_click
        self.source = source
        self.started = controller.mono()
        self.last_check: float | None = None
        # Shared with the notification center, which saves the same object.
        self.state = state if state is not None else state_file.load()

    def due(self) -> bool:
        now = self.c.mono()
        if self.last_check is None:
            return now - self.started >= FIRST_CHECK_AFTER_S
        return now - self.last_check >= CHECK_EVERY_S

    def status_changed(self) -> None:
        if self.c.recovery:
            return
        if self.due() and not self.c.is_busy():  # background: never a message
            self.last_check = self.c.mono()
            self.c.run_command([Command.CHECK_UPDATE.value], lambda _r: self.read(), quiet=True)
        self.read()

    def read(self) -> None:
        try:
            release = self.source(self.c.s.settings)
        except Exception:
            log.exception("could not read the cached update check")
            return
        changed = release != self.c.release
        self.c.release = release
        if release is not None:
            self._tell_once(release)
        if changed:
            self.c.emit_status()

    def _tell_once(self, release: ReleaseInfo) -> None:
        if self.state.update_told == release.version:
            return
        self.state.update_told = release.version
        self.file.save(self.state)
        if self.notifier is None or not wants_update_notice(self.c.s.settings):
            return
        try:
            self.notifier.notify(
                NotificationKind.WEEKLY_SUMMARY,  # informational, like the summary
                "update.notify.title",
                "update.notify.body",
                {"version": release.version},
                on_click=self._clicker(),
            )
        except Exception:
            log.exception("update notification failed")

    def _clicker(self) -> Callable[[], None] | None:
        click = self.on_click
        if click is None:
            return None
        return lambda: click("tab:general")

    def progress_changed(self) -> None:
        pass

    def message(self, msg: object) -> None:
        pass
