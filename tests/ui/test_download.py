# SPDX-License-Identifier: Apache-2.0
"""The update download (plan: App updates; R6 I1): only a file whose SHA-256 matches
the release is kept, redirects stay on GitHub's download hosts, and size is capped."""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from tallyport import branding
from tallyport.contracts.services import ReleaseInfo
from tallyport.ui import download as d

BODY = b"MZ" + b"installer bytes " * 1000
SHA = hashlib.sha256(BODY).hexdigest()
NAME = f"{branding.APP_ID}-9.9.9-setup.exe"
URL = f"{branding.SOURCE_URL}/releases/download/v9.9.9/{NAME}"
CDN = "https://release-assets.githubusercontent.com/github-production-release-asset/1/abc?sig=x"


def rel(sha: str | None = SHA, url: str = URL) -> ReleaseInfo:
    return ReleaseInfo("9.9.9", url, dt.datetime(2026, 12, 1, tzinfo=dt.UTC), sha, "")


def client(handler: Callable[[httpx.Request], httpx.Response]) -> Callable[[], httpx.Client]:
    return lambda: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


def github(body: bytes = BODY, cdn: str = CDN) -> Callable[[httpx.Request], httpx.Response]:
    def handler(req: httpx.Request) -> httpx.Response:
        if str(req.url) == URL:
            return httpx.Response(302, headers={"location": cdn})
        return httpx.Response(200, content=body, headers={"content-length": str(len(body))})

    return handler


def test_verified_download(tmp_path: Path) -> None:
    (tmp_path / "old-setup.exe.part").write_bytes(b"left over")
    seen: list[tuple[int, int | None]] = []
    path = d.fetch_verified(
        rel(),
        tmp_path,
        client_factory=client(github()),
        on_progress=lambda a, b: seen.append((a, b)),
    )
    assert path == tmp_path / NAME and path.read_bytes() == BODY
    assert sorted(p.name for p in tmp_path.iterdir()) == [path.name]  # old files gone
    assert seen[-1] == (len(BODY), len(BODY))


@pytest.mark.parametrize(
    ("release", "handler", "code"),
    [
        (rel(sha=None), github(), "UPDATE_NO_CHECKSUM"),
        (rel(sha="0" * 64), github(), "UPDATE_CHECKSUM_MISMATCH"),
        (rel(), github(body=BODY + b"x"), "UPDATE_CHECKSUM_MISMATCH"),
        (rel(), github(cdn="https://evil.example/setup.exe"), "UPDATE_BAD_HOST"),
        (rel(), github(cdn="http://objects.githubusercontent.com/x"), "UPDATE_BAD_HOST"),
        (rel(url="https://evil.example/tallyport-setup.exe"), github(), "UPDATE_BAD_HOST"),
        (rel(url=URL.replace("-setup.exe", ".zip")), github(), "UPDATE_NOT_INSTALLER"),
        (rel(), lambda req: httpx.Response(404), "UPDATE_HTTP_404"),
        (
            rel(),
            lambda req: httpx.Response(302, headers={"location": URL}),
            "UPDATE_TOO_MANY_REDIRECTS",
        ),
    ],
)
def test_refused(tmp_path: Path, release: ReleaseInfo, handler: object, code: str) -> None:
    with pytest.raises(d.UpdateDownloadError) as err:
        d.fetch_verified(release, tmp_path, client_factory=client(handler))  # type: ignore[arg-type]
    assert err.value.code == code
    assert not [p for p in tmp_path.glob("*") if p.is_file()]  # nothing left to run


def test_size_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(d, "MAX_INSTALLER_BYTES", 100)
    with pytest.raises(d.UpdateDownloadError) as err:
        d.fetch_verified(rel(), tmp_path, client_factory=client(github()))
    assert err.value.code == "UPDATE_TOO_LARGE"

    def no_length(req: httpx.Request) -> httpx.Response:
        if str(req.url) == URL:
            return httpx.Response(302, headers={"location": CDN})
        return httpx.Response(200, content=iter([BODY]))  # streamed, no Content-Length

    with pytest.raises(d.UpdateDownloadError) as err:
        d.fetch_verified(rel(), tmp_path, client_factory=client(no_length))
    assert err.value.code == "UPDATE_TOO_LARGE"
    assert not list(tmp_path.glob("*.part"))


def test_network_error(tmp_path: Path) -> None:
    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network")

    with pytest.raises(d.UpdateDownloadError) as err:
        d.fetch_verified(rel(), tmp_path, client_factory=client(down))
    assert err.value.code == "UPDATE_NETWORK"


def test_run_installer() -> None:
    started: list[str] = []
    d.run_installer(Path("x-setup.exe"), started.append)
    assert started == ["x-setup.exe"]
