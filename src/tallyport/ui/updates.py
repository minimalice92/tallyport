# SPDX-License-Identifier: Apache-2.0
"""App updates (F17): once a day the tray runs `worker check-update` hidden (the
worker itself skips when not due), reads lane D's cached result, and shows a quiet
line on the General tab with What's new and Download. Download fetches the
installer, checks its SHA-256 against the release (ui.download) and only then runs
it; if that fails it says why and opens the release page instead. Nothing is ever
installed without that click. One notification per new version."""

from __future__ import annotations

import logging
import threading
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from tallyport import branding
from tallyport.contracts.platform import NotificationKind, Notifier
from tallyport.contracts.services import ReleaseInfo
from tallyport.contracts.settings import SettingsStore
from tallyport.contracts.worker import Command
from tallyport.ui import download
from tallyport.ui.errors import UserMessage
from tallyport.ui.glossary import t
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


def release_page(release: ReleaseInfo) -> str:
    """The release's page on GitHub (never the installer link itself)."""
    return f"{branding.SOURCE_URL}/releases/tag/v{release.version}"


def open_release_page(
    release: ReleaseInfo, opener: Callable[[str], object] = webbrowser.open
) -> bool:
    page = release_page(release)
    if not safe_url(page):
        log.warning("refused to open an unexpected update link")
        return False
    opener(page)
    return True


def _thread(fn: Callable[[], None]) -> None:  # pragma: no cover (real thread)
    threading.Thread(target=fn, name="update-download", daemon=True).start()


class UpdateInstall:
    """Download → verify → run, off the UI thread. `post` runs a callable on the UI
    thread (wx.CallAfter); `tell` shows a message; `on_finish` runs when it is over,
    whatever the outcome."""

    def __init__(
        self,
        folder: Path,
        post: Callable[[Callable[[], None]], object],
        tell: Callable[[UserMessage], None],
        *,
        fetch: Callable[..., Path] = download.fetch_verified,
        run: Callable[[Path], None] = download.run_installer,
        opener: Callable[[str], object] = webbrowser.open,
        spawn: Callable[[Callable[[], None]], None] = _thread,
    ) -> None:
        self.folder = folder
        self.post = post
        self.tell = tell
        self.fetch = fetch
        self.run = run
        self.opener = opener
        self.spawn = spawn
        self.running = False

    def start(
        self,
        release: ReleaseInfo,
        *,
        on_progress: Callable[[int, int | None], None] | None = None,
        on_finish: Callable[[], None] | None = None,
    ) -> bool:
        if self.running:
            return False
        self.running = True

        def work() -> None:
            path: Path | None = None
            code: str | None = None
            try:
                path = self.fetch(release, self.folder, on_progress=on_progress)
            except download.UpdateDownloadError as ex:
                code = ex.code
            except Exception:
                log.exception("update download failed")
                code = "UPDATE_FAILED"
            self.post(lambda: self._done(release, path, code, on_finish))

        self.spawn(work)
        return True

    def _done(
        self,
        release: ReleaseInfo,
        path: Path | None,
        code: str | None,
        on_finish: Callable[[], None] | None,
    ) -> None:
        self.running = False
        if path is not None:
            try:
                self.run(path)
            except OSError:
                log.exception("could not start the installer")
                code = "UPDATE_START_FAILED"
        if code is not None:
            self.tell(UserMessage(t("update.failed"), t("update.failed_action"), code))
            open_release_page(release, self.opener)
        if on_finish is not None:
            on_finish()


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
