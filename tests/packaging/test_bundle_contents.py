# SPDX-License-Identifier: Apache-2.0
"""Every hidden import is really inside each built executable. The development
environment has every module installed, so a missing one only shows in the packed
build (win32timezone once crashed every Credential Manager read there).

Runs after `packaging/build.py exes`, with BUNDLE_DIR set to the folder holding the
executables; skipped otherwise."""

from __future__ import annotations

import os
from pathlib import Path

import build_info as bi
import pytest

BUNDLE_DIR = os.environ.get("BUNDLE_DIR")

pytestmark = pytest.mark.skipif(not BUNDLE_DIR, reason="set BUNDLE_DIR to the built exes")


def bundled_modules(exe: Path) -> tuple[set[str], set[str]]:
    """The pure-Python modules in the executable's PYZ, and its other entries."""
    from PyInstaller.archive.readers import CArchiveReader

    reader = CArchiveReader(str(exe))
    entries = set(reader.toc)
    pyz = [name for name in entries if name.endswith(".pyz")]
    assert len(pyz) == 1, pyz
    return set(reader.open_embedded_archive(pyz[0]).toc), entries


def test_every_hidden_import_is_bundled() -> None:
    assert BUNDLE_DIR
    exes = sorted(Path(BUNDLE_DIR).glob("*.exe"))
    assert len(exes) == len(bi.ROLES), exes
    required = (*bi.WIN32_HIDDEN_IMPORTS, f"{bi.PACKAGE}.secrets.wincred")
    for exe in exes:
        modules, entries = bundled_modules(exe)
        binaries = {Path(e.replace("\\", "/")).name for e in entries}
        missing = [m for m in required if m not in modules and f"{m}.pyd" not in binaries]
        assert not missing, f"{exe.name} lacks {missing}"
