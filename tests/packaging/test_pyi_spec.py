# SPDX-License-Identifier: Apache-2.0
"""What the tray bundle carries (icons, notices, Help docs)."""

from __future__ import annotations

from pathlib import Path

import build_info as bi
import pyi_spec
import pytest


def test_tray_bundles_icons_notices_and_docs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path
    (root / "docs").mkdir()
    (root / "docs" / "user-guide.md").write_text("# Help\n", encoding="utf-8")
    monkeypatch.setattr(bi, "ROOT", root)
    out = pyi_spec.datas(bi.ROLE_BY_KEY["tray"])
    assert (str(root / "docs" / "user-guide.md"), "docs") in out
    assert (str(root / "LICENSE"), ".") in out
    icons = bi.branding.ASSETS_ICONS.as_posix()
    assert (str(root / bi.branding.ASSETS_ICONS / bi.branding.ICON_APP), icons) in out


def test_missing_docs_warn_but_build(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(bi, "ROOT", tmp_path)
    with pytest.warns(UserWarning, match="user-guide.md"):
        out = pyi_spec.datas(bi.ROLE_BY_KEY["tray"])
    assert not any(dest == "docs" for _, dest in out)


def test_worker_and_cli_carry_no_help(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(bi, "ROOT", tmp_path)
    for key in ("worker", "cli"):
        dests = {dest for _, dest in pyi_spec.datas(bi.ROLE_BY_KEY[key])}
        assert dests == {"."}
