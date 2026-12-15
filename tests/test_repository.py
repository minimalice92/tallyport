# SPDX-License-Identifier: Apache-2.0
"""Repository-wide guarantees that hold from M0 on."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import tallyport

ROOT = Path(__file__).resolve().parents[1]
TOKEN = re.compile(
    r"(access|public|link)-(sandbox|production|development)-(?!REDACTED)[0-9a-f-]{8,}"
)


def test_package_has_a_version() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", tallyport.__version__)


def test_fixtures_hold_no_plaid_tokens() -> None:
    hits = [
        p
        for p in (ROOT / "tests" / "fixtures").rglob("*")
        if p.is_file() and TOKEN.search(p.read_text(encoding="utf-8", errors="replace"))
    ]
    assert hits == []


def test_repository_checks_pass() -> None:
    r = subprocess.run(
        [sys.executable, "tools/repo_checks.py", "all"], cwd=ROOT, capture_output=True, text=True
    )
    assert r.returncode == 0, r.stdout
