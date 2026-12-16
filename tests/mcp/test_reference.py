# SPDX-License-Identifier: Apache-2.0
"""docs/ai-access.md carries the tool reference generated from the registry, and it
is current (plan: Documentation, "CI fails if a generated file is out of date")."""

from __future__ import annotations

import io
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from tallyport.mcp import reference, tools


def test_the_doc_reference_is_current() -> None:
    text = reference.DOC.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert reference.START in text and reference.END in text
    assert reference.updated(text) == text, (
        "docs/ai-access.md is out of date: run python -m tallyport.mcp.reference --write"
    )


def test_reference_covers_every_tool_and_argument() -> None:
    out = reference.render()
    for t in tools.TOOLS:
        assert f"### `{t.name}`" in out
        for p in t.params:
            assert f"| `{p.name}` |" in out
    assert "Allow SQL" in out


def test_doc_has_fifteen_examples() -> None:
    text = reference.DOC.read_text(encoding="utf-8")
    section = text.split("## Example questions", 1)[1].split("## ", 1)[0]
    rows = [r for r in section.splitlines() if r.startswith("| ") and "`" in r]
    assert len(rows) == 15
    used = {name for name in (t.name for t in tools.TOOLS) if f"`{name}`" in section}
    assert used == {t.name for t in tools.TOOLS} - {"sql"}


def test_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert reference.main([]) == 0
    assert buf.getvalue().startswith(reference.START)
    doc = tmp_path / "doc.md"
    doc.write_text(f"intro\n{reference.START}\nold\n{reference.END}\noutro\n", encoding="utf-8")
    monkeypatch.setattr(reference, "DOC", doc)
    assert reference.main(["--write"]) == 0
    assert doc.read_text(encoding="utf-8") == f"intro\n{reference.render()}\noutro\n"
    doc.write_text("no markers", encoding="utf-8")
    assert reference.main(["--write"]) == 1
