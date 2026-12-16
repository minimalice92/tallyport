# SPDX-License-Identifier: Apache-2.0
"""Shared body of the three PyInstaller specs (D10: one packed .exe each).

`packaging/build.py` writes a stub spec per executable into `build/packaging/` (the
repository ignores `*.spec`) that imports this module and calls `build(globals(), ...)`
with PyInstaller's spec namespace, so Analysis, PYZ and EXE come from PyInstaller
itself. All names, the icon and the version info come from build_info, which reads
the branding module (rule 25).

- One-file, no UPX (packed executables trip antivirus heuristics often enough).
- Tray and worker are windowed: no console (rule 19); the worker runs from Task
  Scheduler, so it also turns off the bootloader's traceback dialog, which would wait
  for a click on an unattended run. The CLI is a console build.
- numpy is excluded (M0 spike), and so are the in-memory fakes in `<package>.testing`.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_info as bi


def hidden_imports() -> list[str]:
    from PyInstaller.utils.hooks import collect_submodules

    testing = f"{bi.PACKAGE}.testing"
    own = collect_submodules(
        bi.PACKAGE, filter=lambda name: name != testing and not name.startswith(testing + ".")
    )
    return [*own, *bi.WIN32_HIDDEN_IMPORTS]


def datas(role: bi.Role) -> list[tuple[str, str]]:
    """Files the executable reads at run time from `sys._MEIPASS`."""
    out = [(str(bi.ROOT / name), ".") for name in bi.LICENSE_FILES]
    if role.key == "tray":
        icons = bi.ROOT / bi.branding.ASSETS_ICONS
        dest = bi.branding.ASSETS_ICONS.as_posix()
        out.append((str(icons / bi.branding.ICON_APP), dest))
        out.extend((str(icons / name), dest) for name in bi.branding.ICON_TRAY.values())
        for doc in bi.TRAY_DOCS:
            path = bi.ROOT / doc
            if path.is_file():
                out.append((str(path), Path(doc).parent.as_posix()))
            else:
                warnings.warn(f"{doc} not found; the tray's Help will lack it", stacklevel=2)
    return out


def build(spec: dict[str, Any], *, role: str, launcher: str, version_file: str) -> None:
    r = bi.ROLE_BY_KEY[role]
    ident = bi.branding.identity()
    analysis = spec["Analysis"](
        [launcher],
        pathex=[str(bi.ROOT / "src")],
        hiddenimports=hidden_imports(),
        excludes=list(bi.EXCLUDES),
        datas=datas(r),
        noarchive=False,
    )
    pyz = spec["PYZ"](analysis.pure)
    exe = spec["EXE"](
        pyz,
        analysis.scripts,
        analysis.binaries,
        analysis.datas,
        [],
        name=Path(r.exe_name(ident)).stem,
        console=r.console,
        disable_windowed_traceback=(r.key == "worker"),
        icon=str(bi.ICON_APP),
        version=version_file,
        upx=False,
        strip=False,
        debug=False,
        runtime_tmpdir=None,
    )
    spec["exe"] = exe
