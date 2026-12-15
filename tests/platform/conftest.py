# SPDX-License-Identifier: Apache-2.0
"""Opt-in tests against real Windows APIs (Task Scheduler, named mutexes).

They never run in CI: they need WINDOWS_LIVE_TESTS=1 and use a throwaway Identity
(`<app-id>-test-<random>`), so they never touch the real task, mutex or AppData.
"""

from __future__ import annotations

import os
import uuid

import pytest

from tallyport import branding

LIVE_ENV = "WINDOWS_LIVE_TESTS"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "windows_live: uses real Windows APIs with a test-only identity; "
        f"runs only with {LIVE_ENV}=1, never in CI",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get(LIVE_ENV) == "1":
        return
    skip = pytest.mark.skip(reason=f"opt-in: set {LIVE_ENV}=1 on a Windows PC")
    for item in items:
        if "windows_live" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def test_identity() -> branding.Identity:
    return branding.Identity(
        app_id=f"{branding.APP_ID}-test-{uuid.uuid4().hex[:8]}",
        display_name="Test build",
    )
