# SPDX-License-Identifier: Apache-2.0
"""Daily release check (plan: App updates; F17; N4).

`GitHubUpdateChecker` implements `contracts.services.UpdateChecker` against the
feed in the branding module (GitHub's "latest release" API for community builds).
It is the only network call besides Plaid:

- at most once a day: within 24 hours of the last successful check it answers
  from the cached result without any request;
- a `User-Agent` and the stored `ETag` (`If-None-Match`), so an unchanged feed costs
  a 304 that GitHub doesn't count against the unauthenticated quota;
- HTTPS only, to GitHub hosts only, with timeouts; drafts and pre-releases ignored;
- nothing about the user is sent: no identifiers, only the app version.

The result lives in the `internal.last_update_check` setting (time, ETag and the
newest release), which the tray reads to show its notice. Installing stays a
user's click: nothing here downloads or runs anything (no silent updates).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import urlsplit

import httpx

from tallyport import __version__, branding
from tallyport.contracts.services import ReleaseInfo
from tallyport.contracts.settings import SettingsStore

log = logging.getLogger(__name__)

SETTING_KEY: Final = "internal.last_update_check"
CHECK_INTERVAL: Final = dt.timedelta(hours=24)
TIMEOUT: Final = httpx.Timeout(30.0, connect=10.0)
MAX_BODY_BYTES: Final = 1_000_000
MAX_NOTES_CHARS: Final = 20_000
API_HOSTS: Final = frozenset({"api.github.com"})
DOWNLOAD_HOSTS: Final = frozenset({"github.com"})
_DIGEST = re.compile(r"^sha256:([0-9a-f]{64})$")
_NUM = re.compile(r"\d+")


def parse_version(text: str) -> tuple[int, ...]:
    """'v1.2.3' -> (1, 2, 3). Non-numeric suffixes are ignored; junk -> ()."""
    text = text.strip().lstrip("vV")
    parts: list[int] = []
    for piece in text.split("."):
        m = _NUM.match(piece)
        if not m:
            break
        parts.append(int(m.group()))
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def is_newer(candidate: str, current: str) -> bool:
    c = parse_version(candidate)
    return bool(c) and c > parse_version(current)


def _https_host(url: str, hosts: frozenset[str]) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and (parts.hostname or "") in hosts


@dataclass(frozen=True)
class CheckState:
    """What `internal.last_update_check` holds (JSON text)."""

    checked_at: dt.datetime | None = None
    etag: str | None = None
    release: ReleaseInfo | None = None

    def to_json(self) -> str:
        rel = None
        if self.release is not None:
            rel = {
                "version": self.release.version,
                "url": self.release.url,
                "published_at": self.release.published_at.isoformat(),
                "installer_sha256": self.release.installer_sha256,
                "notes_markdown": self.release.notes_markdown,
            }
        return json.dumps(
            {
                "checked_at": self.checked_at.isoformat() if self.checked_at else None,
                "etag": self.etag,
                "release": rel,
            },
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, text: str) -> CheckState:
        if not text:
            return cls()
        try:
            d = json.loads(text)
            checked = dt.datetime.fromisoformat(d["checked_at"]) if d.get("checked_at") else None
            rel = d.get("release")
            release = (
                ReleaseInfo(
                    version=str(rel["version"]),
                    url=str(rel["url"]),
                    published_at=dt.datetime.fromisoformat(rel["published_at"]),
                    installer_sha256=rel.get("installer_sha256"),
                    notes_markdown=str(rel.get("notes_markdown") or ""),
                )
                if rel
                else None
            )
            return cls(checked, d.get("etag"), release)
        except ValueError, TypeError, KeyError, AttributeError:
            return cls()  # unreadable: check again from scratch


def parse_release(data: Any) -> ReleaseInfo | None:
    """A GitHub release object to ReleaseInfo; None for drafts, pre-releases or junk.

    `url` is the installer's download link when the release has one (an `.exe` asset
    whose name says setup or installer), else the release page. `installer_sha256`
    comes from the asset's `digest`, which GitHub computes on upload.
    """
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag = data.get("tag_name")
    page = data.get("html_url")
    if not isinstance(tag, str) or not parse_version(tag) or not isinstance(page, str):
        return None
    if not _https_host(page, DOWNLOAD_HOSTS):
        return None
    try:
        published = dt.datetime.fromisoformat(str(data.get("published_at")))
    except ValueError:
        return None
    url, sha = page, None
    for asset in data.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name", "")).lower()
        link = asset.get("browser_download_url")
        if (
            name.endswith(".exe")
            and ("setup" in name or "installer" in name)
            and isinstance(link, str)
            and _https_host(link, DOWNLOAD_HOSTS)
        ):
            url = link
            m = _DIGEST.match(str(asset.get("digest") or "").lower())
            sha = m.group(1) if m else None
            break
    notes = data.get("body")
    return ReleaseInfo(
        version=tag.strip().lstrip("vV"),
        url=url,
        published_at=published,
        installer_sha256=sha,
        notes_markdown=(notes if isinstance(notes, str) else "")[:MAX_NOTES_CHARS],
    )


def cached_release(settings: SettingsStore, current: str = __version__) -> ReleaseInfo | None:
    """The tray's view: the newest release found by the last check, if newer."""
    rel = CheckState.from_json(str(settings.get(SETTING_KEY) or "")).release
    return rel if rel is not None and is_newer(rel.version, current) else None


def _default_client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT, follow_redirects=False, trust_env=True)


class GitHubUpdateChecker:
    """`contracts.services.UpdateChecker` for the branding module's release feed."""

    def __init__(
        self,
        settings: SettingsStore,
        *,
        current_version: str = __version__,
        feed_url: str = branding.UPDATE_FEED_URL,
        client_factory: Callable[[], httpx.Client] = _default_client,
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    ) -> None:
        if not _https_host(feed_url, API_HOSTS):
            raise ValueError("the update feed must be an https GitHub API URL")
        self._settings = settings
        self._current = current_version
        self._feed = feed_url
        self._client_factory = client_factory
        self._clock = clock

    def _state(self) -> CheckState:
        return CheckState.from_json(str(self._settings.get(SETTING_KEY) or ""))

    def _newer(self, release: ReleaseInfo | None) -> ReleaseInfo | None:
        return release if release is not None and is_newer(release.version, self._current) else None

    def due(self) -> bool:
        last = self._state().checked_at
        return last is None or self._clock() - last >= CHECK_INTERVAL

    def check(self, *, force: bool = False) -> ReleaseInfo | None:
        """The newest release if it is newer than this build, else None.

        Network or feed problems are logged and answered from the last good result;
        the next run tries again (no tight retry loop).
        """
        state = self._state()
        now = self._clock()
        if not force and state.checked_at is not None and now - state.checked_at < CHECK_INTERVAL:
            return self._newer(state.release)
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": f"{branding.APP_ID}-update-check/{self._current}",
        }
        if state.etag and state.checked_at is not None:
            headers["If-None-Match"] = state.etag
        try:
            with self._client_factory() as client:
                resp = client.get(self._feed, headers=headers)
                if resp.is_redirect:
                    # A renamed repository redirects; follow once, and only within the API.
                    target = str(resp.next_request.url) if resp.next_request else ""
                    if not _https_host(target, API_HOSTS):
                        log.warning("update check redirected off GitHub; ignored")
                        return self._newer(state.release)
                    resp = client.get(target, headers=headers)
                if resp.status_code == httpx.codes.NOT_MODIFIED:
                    self._save(CheckState(now, state.etag, state.release))
                    return self._newer(state.release)
                if resp.status_code != httpx.codes.OK:
                    log.info("update check: HTTP %s from the release feed", resp.status_code)
                    return self._newer(state.release)
                if len(resp.content) > MAX_BODY_BYTES:
                    log.warning("update check: feed response too large; ignored")
                    return self._newer(state.release)
                release = parse_release(resp.json())
                etag = resp.headers.get("ETag")
        except (httpx.HTTPError, ValueError) as ex:
            log.info("update check failed: %s", type(ex).__name__)
            return self._newer(state.release)
        self._save(CheckState(now, etag, release))
        newer = self._newer(release)
        if newer is not None:
            log.info("update available: %s", newer.version)
        return newer

    def _save(self, state: CheckState) -> None:
        self._settings.set(SETTING_KEY, state.to_json())
