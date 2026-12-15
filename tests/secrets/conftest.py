# SPDX-License-Identifier: Apache-2.0
"""Lane B test settings.

Tests marked `wincred_live` call the real Windows credential API. They run only when
the environment variable LIVE_WINCRED_TESTS is "1" (never in CI), and use a throwaway
`<app-id>-test-<random>` namespace that they delete afterwards; they never read,
write or delete the app's own credentials or anything else in Credential Manager.
"""

from __future__ import annotations

import os

import pytest

LIVE_ENV = "LIVE_WINCRED_TESTS"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"wincred_live: uses the real Windows Credential Manager (opt-in: {LIVE_ENV}=1)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get(LIVE_ENV) == "1":
        return
    skip = pytest.mark.skip(reason=f"real Credential Manager; set {LIVE_ENV}=1 to run")
    for item in items:
        if "wincred_live" in item.keywords:
            item.add_marker(skip)
