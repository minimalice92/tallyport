# SPDX-License-Identifier: Apache-2.0
"""Live Plaid Sandbox: the new SDK path end to end, plus response-drift detection.

Runs only with `-m sandbox` (weekly CI job, or locally). Creates one Sandbox Item,
records every response into a temporary folder, removes the Item, then compares
the JSON field paths with the committed recordings and fails on any new or
missing field, so Plaid API changes surface before users see them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
RECORDED = ROOT / "tests" / "fixtures" / "recorded"
pytestmark = pytest.mark.sandbox


def paths(node: Any, prefix: str = "$") -> set[str]:
    out = {prefix}
    if isinstance(node, dict):
        for k, v in node.items():
            out |= paths(v, f"{prefix}.{k}")
    elif isinstance(node, list):
        for v in node:
            out |= paths(v, f"{prefix}[]")
    return out


def endpoint_paths(folder: Path) -> dict[str, set[str]]:
    by_endpoint: dict[str, set[str]] = {}
    for f in sorted(folder.glob("*.json")):
        name = f.stem.split("_", 1)[1]
        by_endpoint.setdefault(name, set()).update(paths(json.loads(f.read_text(encoding="utf-8"))))
    return by_endpoint


@pytest.mark.skipif(not os.environ.get("PLAID_SECRET"), reason="needs Sandbox keys")
def test_sdk_spike_and_drift(tmp_path: Path) -> None:
    user = "user_good"
    r = subprocess.run(
        [sys.executable, "spikes/plaid_sdk_spike.py", "--user", user, "--record", str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    assert "transactions_recurring_get" in r.stdout
    assert "the SDK model gives float" in r.stdout  # why the provider keeps raw bodies

    fresh, known = endpoint_paths(tmp_path), endpoint_paths(RECORDED / user)
    drift = []
    for ep in sorted(set(fresh) | set(known)):
        new = fresh.get(ep, set()) - known.get(ep, set())
        gone = known.get(ep, set()) - fresh.get(ep, set())
        drift += [f"{ep}: new field {p}" for p in sorted(new)]
        drift += [f"{ep}: missing field {p}" for p in sorted(gone)]
    assert drift == [], "Plaid response drift:\n" + "\n".join(drift)
