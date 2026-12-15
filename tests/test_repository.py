# SPDX-License-Identifier: Apache-2.0
"""Repository-wide guarantees that hold from M0 on."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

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


def test_glossary_check_flags_ui_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sys.path.insert(0, str(ROOT / "tools"))
    import repo_checks

    ui = tmp_path / repo_checks.UI_DIR
    ui.mkdir(parents=True)
    (ui / "glossary.py").write_text('TEXT = {"x": "Sync now"}\n', encoding="utf-8")
    (ui / "window.py").write_text(
        '"""Docstring text is fine."""\n'
        "import logging\n"
        "log = logging.getLogger(__name__)\n"
        'log.info("log text is fine %s", 1)\n'
        'KEY = "step.transactions"\n'
        'label = "Sync now"\n'
        'ok = "Not shown to users"  # glossary: ok\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(repo_checks, "ROOT", tmp_path)
    errs = repo_checks.check_glossary([repo_checks.GLOSSARY, repo_checks.UI_DIR + "window.py"])
    assert len(errs) == 1
    assert "window.py:6" in errs[0]
