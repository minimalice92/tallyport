# SPDX-License-Identifier: Apache-2.0
"""The daily release check, against a mocked transport (never the network)."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Mapping
from typing import Any

import httpx
import pytest

from tallyport import branding
from tallyport.contracts.services import UpdateChecker
from tallyport.contracts.settings import BY_KEY, Group
from tallyport.worker import update_check as uc

FEED = branding.UPDATE_FEED_URL
SHA = "ab" * 32


class DictSettings:
    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    def get(self, key: str) -> Any:
        return self.values.get(key, BY_KEY[key].default)

    def set(self, key: str, value: Any) -> None:
        self.values[key] = value

    def restore_defaults(self, group: Group | None = None) -> None:
        self.values.clear()

    def export(self) -> dict[str, Any]:
        return dict(self.values)

    def import_(self, values: Mapping[str, Any]) -> list[str]:
        return []


def release(tag: str = "v1.2.0", **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "tag_name": tag,
        "html_url": "https://github.com/o/r/releases/tag/" + tag,
        "published_at": "2026-12-01T10:00:00Z",
        "draft": False,
        "prerelease": False,
        "body": "## Changes\n- things",
        "assets": [
            {"name": "notes.txt", "browser_download_url": "https://github.com/o/r/n.txt"},
            {
                "name": "App-Setup-1.2.0.exe",
                "browser_download_url": "https://github.com/o/r/releases/download/x/setup.exe",
                "digest": "sha256:" + SHA,
            },
        ],
    }
    base.update(kw)
    return base


class Feed:
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def client(self) -> httpx.Client:
        def h(req: httpx.Request) -> httpx.Response:
            self.requests.append(req)
            return self.handler(req)

        return httpx.Client(transport=httpx.MockTransport(h), timeout=uc.TIMEOUT)


class Clock:
    def __init__(self) -> None:
        self.now = dt.datetime(2026, 12, 15, 12, tzinfo=dt.UTC)

    def __call__(self) -> dt.datetime:
        return self.now


def make(
    handler: Callable[[httpx.Request], httpx.Response], current: str = "1.1.0"
) -> tuple[uc.GitHubUpdateChecker, Feed, DictSettings, Clock]:
    feed, settings, clock = Feed(handler), DictSettings(), Clock()
    checker = uc.GitHubUpdateChecker(
        settings, current_version=current, client_factory=feed.client, clock=clock
    )
    return checker, feed, settings, clock


def test_newer_release_found_cached_for_a_day_then_etag() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.headers.get("If-None-Match") == '"e1"':
            return httpx.Response(304)
        return httpx.Response(200, json=release(), headers={"ETag": '"e1"'})

    checker, feed, settings, clock = make(handler)
    assert isinstance(checker, UpdateChecker)
    assert checker.due()
    rel = checker.check()
    assert rel is not None and rel.version == "1.2.0"
    assert rel.url.endswith("/setup.exe") and rel.installer_sha256 == SHA
    assert rel.notes_markdown.startswith("## Changes")
    req = feed.requests[0]
    assert str(req.url) == FEED
    assert req.headers["User-Agent"].startswith(branding.APP_ID + "-update-check/")
    assert "If-None-Match" not in req.headers
    assert not checker.due()

    clock.now += dt.timedelta(hours=23)
    assert checker.check() == rel  # from the cache, no request
    assert len(feed.requests) == 1

    clock.now += dt.timedelta(hours=2)
    assert checker.check() == rel  # 304 with the stored ETag
    assert feed.requests[-1].headers["If-None-Match"] == '"e1"'
    assert uc.cached_release(settings, "1.1.0") == rel
    assert uc.cached_release(settings, "1.2.0") is None


def test_same_or_older_release_is_not_an_update() -> None:
    checker, _, _, _ = make(lambda r: httpx.Response(200, json=release("v1.1.0")))
    assert checker.check() is None
    checker, _, _, _ = make(lambda r: httpx.Response(200, json=release("v1.0.9")))
    assert checker.check() is None


@pytest.mark.parametrize(
    "body",
    [
        release(draft=True),
        release(prerelease=True),
        release(tag_name="nightly"),
        release(html_url="http://github.com/o/r"),
        release(html_url="https://evil.example/o/r"),
        release(published_at="yesterday"),
        ["not", "an", "object"],
    ],
)
def test_unusable_releases_are_ignored(body: Any) -> None:
    checker, _, _, _ = make(lambda r: httpx.Response(200, json=body))
    assert checker.check(force=True) is None


def test_installer_link_must_be_github_and_digest_optional() -> None:
    assets = [
        "junk",
        {"name": "setup.exe", "browser_download_url": "https://evil.example/setup.exe"},
        {"name": "x-installer.exe", "browser_download_url": "https://github.com/o/r/i.exe"},
    ]
    rel = uc.parse_release(release(assets=assets, body=None))
    assert rel is not None
    assert rel.url == "https://github.com/o/r/i.exe" and rel.installer_sha256 is None
    assert rel.notes_markdown == ""
    rel = uc.parse_release(release(assets=None))
    assert rel is not None and rel.url.startswith("https://github.com/o/r/releases/tag/")


@pytest.mark.parametrize("status", [403, 404, 500])
def test_http_errors_keep_last_result_and_retry_next_run(status: int) -> None:
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, json=release(), headers={"ETag": '"e"'})
        return httpx.Response(status)

    checker, _, settings, clock = make(handler)
    first = checker.check()
    stored = settings.values[uc.SETTING_KEY]
    clock.now += dt.timedelta(days=2)
    assert checker.check() == first
    assert settings.values[uc.SETTING_KEY] == stored  # not marked as checked
    assert checker.due()


def test_network_failure_and_bad_json() -> None:
    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=req)

    checker, _, settings, _ = make(boom)
    assert checker.check() is None
    assert uc.SETTING_KEY not in settings.values

    checker, _, _, _ = make(lambda r: httpx.Response(200, content=b"{not json"))
    assert checker.check() is None


def test_oversized_and_off_github_redirects_are_ignored() -> None:
    checker, _, _, _ = make(lambda r: httpx.Response(200, content=b" " * (uc.MAX_BODY_BYTES + 1)))
    assert checker.check() is None

    def redirect(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.github.com":
            return httpx.Response(302, headers={"Location": "https://evil.example/latest"})
        return httpx.Response(200, json=release("v9.0.0"))

    checker, feed, _, _ = make(redirect)
    assert checker.check() is None
    assert [r.url.host for r in feed.requests] == ["api.github.com"]  # never followed


def test_redirect_within_the_api_is_followed_once() -> None:
    def moved(req: httpx.Request) -> httpx.Response:
        if req.url.path.startswith("/repos/old/"):
            return httpx.Response(301, headers={"Location": "https://api.github.com/repos/new/r"})
        if req.url.path == "/repos/new/r":
            return httpx.Response(200, json=release())
        return httpx.Response(301, headers={"Location": "https://api.github.com/repos/old/r"})

    checker, feed, _, _ = make(moved)
    assert checker.check() is None  # feed -> old -> (second redirect not followed)
    assert len(feed.requests) == 2
    checker, feed, _, _ = make(
        lambda r: (
            httpx.Response(200, json=release())
            if r.url.path == "/repos/new/r"
            else httpx.Response(301, headers={"Location": "https://api.github.com/repos/new/r"})
        )
    )
    rel = checker.check()
    assert rel is not None and rel.version == "1.2.0"


def test_feed_url_must_be_https_github_api() -> None:
    with pytest.raises(ValueError):
        uc.GitHubUpdateChecker(DictSettings(), feed_url="http://api.github.com/x")
    with pytest.raises(ValueError):
        uc.GitHubUpdateChecker(DictSettings(), feed_url="https://example.com/x")


def test_state_round_trip_and_junk() -> None:
    rel = uc.parse_release(release())
    st = uc.CheckState(dt.datetime(2026, 1, 1, tzinfo=dt.UTC), '"e"', rel)
    assert uc.CheckState.from_json(st.to_json()) == st
    assert uc.CheckState.from_json("") == uc.CheckState()
    assert uc.CheckState.from_json("{bad") == uc.CheckState()
    assert uc.CheckState.from_json(json.dumps({"checked_at": None, "release": {"x": 1}})) == (
        uc.CheckState()
    )
    assert uc.CheckState.from_json(uc.CheckState().to_json()) == uc.CheckState()


@pytest.mark.parametrize(
    ("a", "b", "newer"),
    [
        ("v1.10.0", "1.9.9", True),
        ("1.0", "1.0.0", False),
        ("2.0.0rc1", "1.9", True),
        ("junk", "0.0.0", False),
        ("0.0.1", "0.0.0", True),
    ],
)
def test_version_compare(a: str, b: str, newer: bool) -> None:
    assert uc.is_newer(a, b) is newer
