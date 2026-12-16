# SPDX-License-Identifier: Apache-2.0
"""Repository checks that fail the build (docs/PLAN.md, Guardrails in CI).

    python tools/repo_checks.py all                    # every check below except dco
    python tools/repo_checks.py private|spdx|names|schema|catalog|settings|docs|glossary
    python tools/repo_checks.py dco --range BASE..HEAD

schema: no schema statement outside migrations. catalog: every table, view and
column has a described catalog entry. settings: the settings registry is
consistent. docs: docs/schema.md matches the catalog. glossary: no user-visible
text in src/tallyport/ui/ outside glossary.py (mark a false positive with
`# glossary: ok`). PENDING lists any check whose module does not exist yet.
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
    # editor lock files hold the editing user's name (Word/Excel ~$*, LibreOffice .~lock.*)
    "~$*",
    "*/~$*",
    ".~lock.*",
    "*/.~lock.*",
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


PENDING: dict[str, str] = {}

UI_DIR = "src/tallyport/ui/"
GLOSSARY = UI_DIR + "glossary.py"
GLOSSARY_OK = "glossary: ok"  # line comment for a string that is not user-visible
LOG_NAMES = {"log", "logger", "logging", "_log", "LOG"}


def _ui_text_like(text: str) -> bool:
    """Looks like words a user reads: a letter, and a space or a capitalised word."""
    t = text.strip()
    if not any(c.isalpha() for c in t):
        return False
    if " " in t:
        return True
    return t[:1].isupper() and t[1:].islower() and len(t) > 1


def check_glossary(files: list[str]) -> list[str]:
    """User-visible text lives only in the glossary file (rule 22). Heuristic: in
    src/tallyport/ui/, any non-docstring string literal that reads like words, outside
    logging calls, is an error unless its line says `# glossary: ok`."""
    import ast

    errs = []
    for f in files:
        if not (f.startswith(UI_DIR) and f.endswith(".py")) or f == GLOSSARY:
            continue
        source = (ROOT / f).read_text(encoding="utf-8")
        lines = source.splitlines()
        tree = ast.parse(source)
        skip: set[int] = set()
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
                v = body[0].value
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    skip.add(id(v))  # docstring
            if isinstance(node, ast.Call):
                fn = node.func
                base = fn.value if isinstance(fn, ast.Attribute) else None
                if isinstance(base, ast.Name) and base.id in LOG_NAMES:
                    for sub in ast.walk(node):
                        skip.add(id(sub))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in skip
                and _ui_text_like(node.value)
                and GLOSSARY_OK not in lines[node.lineno - 1]
            ):
                errs.append(f"{f}:{node.lineno}: user-visible text outside the glossary (rule 22)")
    return errs


MIGRATIONS_DIR = "src/tallyport/storage/migrations/"
# Schema statements may appear only in migrations (and in tests and tools that build
# throwaway databases from them).
DDL = re.compile(
    r"\b(CREATE\s+(TABLE|VIEW|INDEX|UNIQUE\s+INDEX|TRIGGER)|ALTER\s+TABLE|"
    r"DROP\s+(TABLE|VIEW|INDEX))\b",
    re.I,
)
DDL_ALLOWED = [
    MIGRATIONS_DIR + "*",
    "tests/*",
    "spikes/*",
    "tools/*",
    # Builds tokens.db, a private SQLCipher file inside each backup, not the app database.
    "src/tallyport/backup/format.py",
    "plaid-sync.py",
    "transactionsdb.py",
]  # upstream files keep their own schema


def check_pending() -> list[str]:
    for name, path in PENDING.items():
        state = "ACTIVE CHECK MISSING" if (ROOT / path).exists() else "not yet active"
        print(f"  {name}: {state} (activates with {path})")
    # Once the path exists, the coordinator must replace the entry with a real check.
    return [
        f"{n}: {p} exists but its check is not implemented"
        for n, p in PENDING.items()
        if (ROOT / p).exists()
    ]


def check_schema_ddl(files: list[str]) -> list[str]:
    errs = []
    for f in files:
        if not f.endswith(".py") or match(f, DDL_ALLOWED):
            continue
        for line, text in string_literals((ROOT / f).read_text(encoding="utf-8")):
            if DDL.search(text):
                errs.append(f"{f}:{line}: schema statement outside a migration (rule 9)")
    return errs


def _src_path() -> None:
    src = str(ROOT / "src")
    if src not in sys.path:
        sys.path.insert(0, src)


def check_catalog() -> list[str]:
    _src_path()
    from tallyport.storage import migrations
    from tallyport.storage.cipher import open_plain_for_tests

    conn = open_plain_for_tests()
    migrations.apply_pending(conn, "check")
    catalog = {(o, c) for o, c in conn.execute("SELECT object, column_name FROM catalog")}
    errs = []
    names = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
            " AND name NOT LIKE 'sqlite_%'"
        )
    ]
    for name in names:
        if (name, "") not in catalog:
            errs.append(f"catalog: {name} has no entry (rule 8)")
        for col in conn.execute(f"PRAGMA table_info({name})"):
            if (name, col[1]) not in catalog:
                errs.append(f"catalog: {name}.{col[1]} has no entry (rule 8)")
    blank = conn.execute("SELECT object, column_name FROM catalog WHERE trim(description) = ''")
    errs += [f"catalog: {o}.{c} has no description" for o, c in blank]
    return errs


def check_settings() -> list[str]:
    _src_path()
    from tallyport.contracts.settings import BY_KEY, REGISTRY, Group

    errs = []
    if len(BY_KEY) != len(REGISTRY):
        errs.append("settings: duplicate keys in the registry")
    groups = {g.value for g in Group}
    for st in REGISTRY:
        if not isinstance(st.default, st.type):
            errs.append(f"settings: {st.key} default is not a {st.type.__name__}")
        if st.key.split(".")[0] not in groups or st.key.split(".")[0] != st.group.value:
            errs.append(f"settings: {st.key} prefix does not match its group")
        if not st.description.strip():
            errs.append(f"settings: {st.key} has no description")
    return errs


def check_generated_docs() -> list[str]:
    _src_path()
    sys.path.insert(0, str(ROOT / "tools"))
    import schema_doc

    current = schema_doc.OUT.read_text(encoding="utf-8") if schema_doc.OUT.exists() else ""
    if current != schema_doc.render():
        return ["docs/schema.md is out of date: run python tools/schema_doc.py"]
    return []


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
    ap.add_argument(
        "check",
        choices=[
            "all",
            "private",
            "spdx",
            "names",
            "schema",
            "catalog",
            "settings",
            "docs",
            "glossary",
            "pending",
            "dco",
        ],
    )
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
    if a.check in ("all", "schema"):
        errs += check_schema_ddl(files)
    if a.check in ("all", "catalog"):
        errs += check_catalog()
    if a.check in ("all", "settings"):
        errs += check_settings()
    if a.check in ("all", "docs"):
        errs += check_generated_docs()
    if a.check in ("all", "glossary"):
        errs += check_glossary(files)
    if a.check in ("all", "pending"):
        errs += check_pending()
    for e in errs:
        print(e)
    print(f"{a.check}: {'FAIL' if errs else 'OK'} ({len(errs)} problem(s))")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
