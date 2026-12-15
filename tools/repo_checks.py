# SPDX-License-Identifier: Apache-2.0
"""Repository checks that fail the build (docs/PLAN.md, Guardrails in CI).

    python tools/repo_checks.py all                    # every check below except dco
    python tools/repo_checks.py private|spdx|names|pending
    python tools/repo_checks.py dco --range BASE..HEAD

Checks that depend on the contracts step (schema without migration, catalog
coverage, settings registry, glossary, generated docs) are listed in PENDING and
report as not yet active until the modules they inspect exist.
"""

from __future__ import annotations

import argparse
import fnmatch
import io
import re
import subprocess
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Never tracked: owner notes, databases, backups, diagnostics, env files, upstream INI.
PRIVATE_PATTERNS = [
    "docs/private/*",
    "*.sqlite",
    "*.sqlcipher",
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "backups/*",
    "*/backups/*",
    "diagnostics-*.zip",
    "*/diagnostics-*.zip",
    ".env",
    "*.env",
    "config/*.ini",
    "*.bkp",
    "progress.json",
]

SPDX_SUFFIXES = {
    ".py",
    ".ps1",
    ".sh",
    ".c",
    ".h",
    ".iss",
    ".js",
    ".css",
    ".html",
    ".toml",
    ".yml",
    ".yaml",
}
SPDX_EXEMPT = ["requirements/*.txt", ".github/ISSUE_TEMPLATE/*", "tests/fixtures/*"]

# The display name and app ID may appear as string literals only here (rule 25).
NAME_RE = re.compile(r"tallyport", re.I)
NAME_ALLOWED = [
    "src/tallyport/branding.py",  # the branding module (contracts step)
    "tests/*branding*",  # tests of the branding derivation
    "tools/*",  # repository tooling and checks
    "assets/icons/make_icons.py",  # owner-supplied icon generator (asset file names)
    "spikes/*",  # M0 spikes, not shipped
]


def tracked() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True
    ).stdout.decode("utf-8")
    return [p for p in out.split("\0") if p]


def match(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def check_private(files: list[str]) -> list[str]:
    return [f"private or data file is tracked: {f}" for f in files if match(f, PRIVATE_PATTERNS)]


def check_spdx(files: list[str]) -> list[str]:
    errs = []
    for f in files:
        p = ROOT / f
        if p.suffix.lower() not in SPDX_SUFFIXES or match(f, SPDX_EXEMPT) or not p.is_file():
            continue
        head = "\n".join(p.read_text(encoding="utf-8", errors="replace").splitlines()[:6])
        if "SPDX-License-Identifier:" not in head:
            errs.append(f"missing SPDX-License-Identifier in the first lines: {f}")
    return errs


def string_literals(source: str) -> list[tuple[int, str]]:
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type in (tokenize.STRING, tokenize.FSTRING_MIDDLE):
                out.append((tok.start[0], tok.string))
    except tokenize.TokenError, SyntaxError:
        pass
    return out


def check_names(files: list[str]) -> list[str]:
    errs = []
    for f in files:
        if not f.endswith(".py") or match(f, NAME_ALLOWED):
            continue
        src = (ROOT / f).read_text(encoding="utf-8", errors="replace")
        for line, lit in string_literals(src):
            if NAME_RE.search(lit) and not lit.lstrip("rbuRBUfF").startswith(('"""', "'''")):
                errs.append(f"{f}:{line}: app name or ID as a literal; use the branding module")
    return errs


PENDING = {
    "schema-needs-migration": "src/tallyport/storage/migrations",
    "catalog-coverage": "src/tallyport/storage/migrations",
    "settings-registry": "src/tallyport/settings.py",
    "glossary-strings": "src/tallyport/ui/glossary.py",
    "generated-docs": "docs/schema.md",
}


def check_pending() -> list[str]:
    for name, path in PENDING.items():
        state = "ACTIVE CHECK MISSING" if (ROOT / path).exists() else "not yet active"
        print(f"  {name}: {state} (activates with {path})")
    # Once the path exists, the contracts step must replace the entry with a real check.
    return [
        f"{n}: {p} exists but its check is not implemented"
        for n, p in PENDING.items()
        if (ROOT / p).exists()
    ]


def check_dco(rev_range: str) -> list[str]:
    out = subprocess.run(
        ["git", "log", "--no-merges", "--format=%H%x00%B%x01", rev_range],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    errs = []
    for rec in filter(str.strip, out.split("\x01")):
        sha, _, body = rec.strip().partition("\x00")
        if not re.search(r"^Signed-off-by: .+ <.+@.+>$", body, re.M):
            errs.append(f"commit {sha[:10]} has no DCO sign-off (git commit -s)")
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("check", choices=["all", "private", "spdx", "names", "pending", "dco"])
    ap.add_argument("--range", help="commit range for dco, e.g. origin/master..HEAD")
    a = ap.parse_args()
    files = tracked()
    errs: list[str] = []
    if a.check == "dco":
        if not a.range:
            ap.error("dco needs --range")
        errs += check_dco(a.range)
    if a.check in ("all", "private"):
        errs += check_private(files)
    if a.check in ("all", "spdx"):
        errs += check_spdx(files)
    if a.check in ("all", "names"):
        errs += check_names(files)
    if a.check in ("all", "pending"):
        errs += check_pending()
    for e in errs:
        print(e)
    print(f"{a.check}: {'FAIL' if errs else 'OK'} ({len(errs)} problem(s))")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
