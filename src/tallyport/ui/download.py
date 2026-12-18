# SPDX-License-Identifier: Apache-2.0
"""Download an update's installer and verify it before it runs (plan: App updates;
threat table: a tampered update).

The installer is fetched over HTTPS from the release asset link, following redirects
only to GitHub's download hosts, with a size cap. Its SHA-256 must equal the digest
GitHub recorded for the asset (`ReleaseInfo.installer_sha256`, from the release feed
over HTTPS); a release without one is never run. Only a verified file is renamed
into place and started. On a signed channel the publisher check is added here too;
community builds are unsigned (D4), so there is none yet.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Final
from urllib.parse import urljoin, urlsplit

import httpx

from tallyport.contracts.services import ReleaseInfo

log = logging.getLogger(__name__)

ASSET_HOSTS: Final = frozenset({"github.com"})
REDIRECT_HOSTS: Final = frozenset(
    {"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
)
MAX_REDIRECTS: Final = 5
MAX_INSTALLER_BYTES: Final = 400 * 1024 * 1024
CHUNK: Final = 1 << 16
TIMEOUT: Final = httpx.Timeout(30.0, connect=10.0)
_NAME: Final = re.compile(r"^[A-Za-z0-9._-]+\.exe$")
_SHA256: Final = re.compile(r"^[0-9a-f]{64}$")


class UpdateDownloadError(Exception):
    """The installer was not downloaded or did not verify. `code` is for Copy
    details; nothing here carries the URL's query or any file content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _host(url: str) -> str:
    parts = urlsplit(url)
    return (parts.hostname or "") if parts.scheme == "https" else ""


def installer_name(release: ReleaseInfo) -> str:
    name = urlsplit(release.url).path.rsplit("/", 1)[-1]
    if not _NAME.match(name) or not ("setup" in name.lower() or "installer" in name.lower()):
        raise UpdateDownloadError("UPDATE_NOT_INSTALLER")
    return name


def default_client() -> httpx.Client:  # pragma: no cover (real network)
    return httpx.Client(timeout=TIMEOUT, follow_redirects=False, trust_env=True)


def fetch_verified(
    release: ReleaseInfo,
    folder: Path,
    *,
    client_factory: Callable[[], httpx.Client] = default_client,
    on_progress: Callable[[int, int | None], None] | None = None,
) -> Path:
    """Download the release's installer into `folder` and return its path, only if
    its SHA-256 matches the release. Raises UpdateDownloadError otherwise."""
    expected = (release.installer_sha256 or "").lower()
    if not _SHA256.match(expected):
        raise UpdateDownloadError("UPDATE_NO_CHECKSUM")
    if _host(release.url) not in ASSET_HOSTS:
        raise UpdateDownloadError("UPDATE_BAD_HOST")
    name = installer_name(release)
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*"):  # earlier downloads, finished or not
        with contextlib.suppress(OSError):
            old.unlink()
    part = folder / (name + ".part")
    url = release.url
    try:
        with client_factory() as client:
            for _ in range(MAX_REDIRECTS + 1):
                with client.stream("GET", url) as r:
                    if r.is_redirect:
                        target = urljoin(url, r.headers.get("location", ""))
                        if _host(target) not in REDIRECT_HOSTS:
                            raise UpdateDownloadError("UPDATE_BAD_HOST")
                        url = target
                        continue
                    if r.status_code != 200:
                        raise UpdateDownloadError(f"UPDATE_HTTP_{r.status_code}")
                    total = _length(r.headers.get("content-length"))
                    if total is not None and total > MAX_INSTALLER_BYTES:
                        raise UpdateDownloadError("UPDATE_TOO_LARGE")
                    digest = _write(r, part, total, on_progress)
                    break
            else:
                raise UpdateDownloadError("UPDATE_TOO_MANY_REDIRECTS")
    except httpx.HTTPError as ex:
        _discard(part)
        raise UpdateDownloadError("UPDATE_NETWORK") from ex
    except BaseException:
        _discard(part)
        raise
    if not hmac.compare_digest(digest, expected):
        _discard(part)
        log.warning("update %s failed its SHA-256 check; deleted", release.version)
        raise UpdateDownloadError("UPDATE_CHECKSUM_MISMATCH")
    final = folder / name
    os.replace(part, final)
    log.info("update %s downloaded and verified", release.version)
    return final


def _length(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _write(
    r: httpx.Response,
    part: Path,
    total: int | None,
    on_progress: Callable[[int, int | None], None] | None,
) -> str:
    h = hashlib.sha256()
    done = 0
    with part.open("wb") as f:
        for chunk in r.iter_bytes(CHUNK):
            done += len(chunk)
            if done > MAX_INSTALLER_BYTES:
                raise UpdateDownloadError("UPDATE_TOO_LARGE")
            h.update(chunk)
            f.write(chunk)
            if on_progress is not None:
                on_progress(done, total)
    return h.hexdigest()


def _discard(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink()


def run_installer(path: Path, start: Callable[[str], object] | None = None) -> None:
    """Start the verified installer. Its own wizard asks the user, and it closes the
    tray through `--quit` before installing."""
    if start is None:  # pragma: no cover (starts a process)
        start = os.startfile  # type: ignore[attr-defined,unused-ignore]
    start(str(path))
