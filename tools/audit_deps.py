# SPDX-License-Identifier: Apache-2.0
"""Dependency audit (plan: Security; R6 I2). Standard library only.

    python tools/audit_deps.py           # every pinned package against OSV.dev
    python tools/audit_deps.py --watch   # is there a newer sqlcipher3-wheels?

The audit sends each `name==version` from requirements/*.txt to the OSV.dev batch
API (which covers the GitHub Advisory Database and PyPA advisories) and fails if any
has a known vulnerability not listed in tools/audit_ignore.txt with a reason.

The watch covers what no advisory feed sees: SQLCipher and OpenSSL are linked inside
sqlcipher3-wheels, so a fix there only shows as a new wheel release. It fails when
PyPI has a newer version than the pinned one, so the monthly job opens a reminder.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = sorted((ROOT / "requirements").glob("*.txt"))
IGNORE_FILE = ROOT / "tools" / "audit_ignore.txt"
OSV_BATCH = "https://api.osv.dev/v1/querybatch"
PYPI_JSON = "https://pypi.org/pypi/{name}/json"
WATCHED = ("sqlcipher3-wheels",)
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")
TIMEOUT_S = 30


def pins(files: list[Path] = REQUIREMENTS) -> dict[str, str]:
    found: dict[str, str] = {}
    for f in files:
        for line in f.read_text(encoding="utf-8").splitlines():
            m = PIN.match(line.strip())
            if m:
                found[m.group(1).lower().replace("_", "-")] = m.group(2)
    return found


def ignored(path: Path = IGNORE_FILE) -> set[str]:
    """Advisory IDs accepted on purpose: `ID  reason` per line; a reason is required."""
    if not path.exists():
        return set()
    out: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) < 2:
            raise SystemExit(f"{path.name}: {parts[0]} needs a reason")
        out.add(parts[0])
    return out


def _https(url: str) -> str:
    if not url.startswith("https://"):
        raise SystemExit(f"refusing a non-https URL: {url}")
    return url


def _post(url: str, body: object) -> object:
    req = urllib.request.Request(  # noqa: S310 (https only, checked)
        _https(url),
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "tallyport-audit"},
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:  # noqa: S310 (https only, checked)
        return json.load(r)


def _get(url: str) -> object:
    req = urllib.request.Request(  # noqa: S310 (https only, checked)
        _https(url), headers={"User-Agent": "tallyport-audit"}
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:  # noqa: S310 (https only, checked)
        return json.load(r)


def findings(
    packages: dict[str, str], post=_post, skip: set[str] | None = None
) -> list[tuple[str, str, str]]:
    names = sorted(packages)
    queries = [{"package": {"name": n, "ecosystem": "PyPI"}, "version": packages[n]} for n in names]
    data = post(OSV_BATCH, {"queries": queries})
    results = data.get("results", []) if isinstance(data, dict) else []
    if len(results) != len(names):
        raise SystemExit("OSV answered for a different number of packages")
    out = []
    for n, res in zip(names, results, strict=True):
        for v in (res or {}).get("vulns") or []:
            vid = str(v.get("id", "?"))
            if vid not in (skip or set()):
                out.append((n, packages[n], vid))
    return out


def newer(packages: dict[str, str], get=_get) -> list[tuple[str, str, str]]:
    out = []
    for name in WATCHED:
        if name not in packages:
            continue
        data = get(PYPI_JSON.format(name=name))
        latest = str(data.get("info", {}).get("version", "")) if isinstance(data, dict) else ""
        if latest and latest != packages[name]:
            out.append((name, packages[name], latest))
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--watch", action="store_true", help="check watched packages for releases")
    args = p.parse_args(argv)
    packages = pins()
    if args.watch:
        found = newer(packages)
        for name, have, latest in found:
            print(f"{name}: pinned {have}, PyPI has {latest}: check its SQLCipher/OpenSSL notes")
        print(f"watch: {len(found)} newer release(s)")
        return 1 if found else 0
    vulns = findings(packages, skip=ignored())
    for name, version, vid in vulns:
        print(f"{name}=={version}: {vid} (https://osv.dev/vulnerability/{vid})")
    print(f"audit: {len(packages)} pinned packages, {len(vulns)} known vulnerabilities")
    return 1 if vulns else 0


if __name__ == "__main__":
    sys.exit(main())
