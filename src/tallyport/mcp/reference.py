# SPDX-License-Identifier: Apache-2.0
"""The tool reference in docs/ai-access.md, generated from the tool registry so it
never drifts (plan: Documentation). A test fails when the file is out of date.

    python -m tallyport.mcp.reference            print the reference
    python -m tallyport.mcp.reference --write    update docs/ai-access.md in place
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Final

from tallyport.mcp.tools import TOOLS

START: Final = "<!-- tool-reference:start (generated from the tool registry; do not edit) -->"
END: Final = "<!-- tool-reference:end -->"
DOC: Final = Path(__file__).resolve().parents[3] / "docs" / "ai-access.md"


def render() -> str:
    lines = [START, ""]
    for t in TOOLS:
        lines.append(f"### `{t.name}`")
        lines.append("")
        lines.append(t.description)
        if t.needs_sql:
            lines.append("")
            lines.append("Offered only when **Allow SQL** is on (it is off by default).")
        lines.append("")
        if t.params:
            lines.append("| Argument | Type | Meaning |")
            lines.append("| --- | --- | --- |")
            for p in t.params:
                meaning = p.description or "text to match"
                if p.enum:
                    meaning += ": " + ", ".join(f"`{e}`" for e in p.enum)
                if p.required:
                    meaning += " (required)"
                lines.append(f"| `{p.name}` | {p.type} | {meaning} |")
        else:
            lines.append("No arguments.")
        lines.append("")
    lines.append(END)
    return "\n".join(lines)


def updated(text: str) -> str:
    """The document with its generated section replaced (line endings as LF)."""
    text = text.replace("\r\n", "\n")
    head, _, rest = text.partition(START)
    _, _, tail = rest.partition(END)
    return head + render() + tail


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate the MCP tool reference.")
    ap.add_argument("--write", action="store_true", help=f"update {DOC.name} in place")
    args = ap.parse_args(argv)
    if not args.write:
        sys.stdout.write(render() + "\n")
        return 0
    text = DOC.read_text(encoding="utf-8")
    if START not in text or END not in text:
        sys.stderr.write(f"{DOC} has no generated section markers\n")
        return 1
    DOC.write_text(updated(text), encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
