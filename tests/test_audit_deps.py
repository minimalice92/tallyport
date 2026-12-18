# SPDX-License-Identifier: Apache-2.0
"""tools/audit_deps.py (R6 I2) with fake OSV and PyPI answers: no network."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import audit_deps  # noqa: E402


def test_pins_read_every_requirements_file(tmp_path: Path) -> None:
    f = tmp_path / "r.txt"
    f.write_text(
        "# comment\nhttpx==0.28.1 \\\n    --hash=sha256:ab\nPlaid_Python==48.2.0\n-r other.txt\n",
        encoding="utf-8",
    )
    assert audit_deps.pins([f]) == {"httpx": "0.28.1", "plaid-python": "48.2.0"}
    real = audit_deps.pins()
    assert real["sqlcipher3-wheels"] and real["plaid-python"]


def test_findings_and_ignores() -> None:
    sent: list[object] = []

    def post(url: str, body: dict[str, list[dict[str, object]]]) -> object:
        sent.append(body)
        return {"results": [{"vulns": [{"id": "GHSA-1"}, {"id": "PYSEC-2"}]}, {}]}

    pkgs = {"b-pkg": "2.0", "a-pkg": "1.0"}
    assert audit_deps.findings(pkgs, post=post) == [
        ("a-pkg", "1.0", "GHSA-1"),
        ("a-pkg", "1.0", "PYSEC-2"),
    ]
    assert audit_deps.findings(pkgs, post=post, skip={"GHSA-1"}) == [("a-pkg", "1.0", "PYSEC-2")]
    assert sent[0] == {
        "queries": [
            {"package": {"name": "a-pkg", "ecosystem": "PyPI"}, "version": "1.0"},
            {"package": {"name": "b-pkg", "ecosystem": "PyPI"}, "version": "2.0"},
        ]
    }
    with pytest.raises(SystemExit):
        audit_deps.findings(pkgs, post=lambda u, b: {"results": [{}]})


def test_ignore_file_needs_reasons(tmp_path: Path) -> None:
    f = tmp_path / "ignore.txt"
    f.write_text("# header\nGHSA-1  not reachable: backlog item X\n", encoding="utf-8")
    assert audit_deps.ignored(f) == {"GHSA-1"}
    f.write_text("GHSA-2\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        audit_deps.ignored(f)
    assert audit_deps.ignored(tmp_path / "missing.txt") == set()


def test_watch_flags_a_newer_wheel() -> None:
    pkgs = {"sqlcipher3-wheels": "0.5.7", "httpx": "1"}
    assert audit_deps.newer(pkgs, get=lambda u: {"info": {"version": "0.5.7"}}) == []
    assert audit_deps.newer(pkgs, get=lambda u: {"info": {"version": "0.5.8"}}) == [
        ("sqlcipher3-wheels", "0.5.7", "0.5.8")
    ]
