# SPDX-License-Identifier: Apache-2.0
"""Per-build values for the executables and the installer, derived from branding.

Rule 25: the display name and the app ID are written only in the branding module.
Everything the PyInstaller specs and the Inno Setup script need (executable names,
version info, the installer AppId GUID, the setup file name, mutex and credential
target names) is rendered here from `branding.Identity` and the package version, into
generated files under `build/packaging/`. Nothing here imports PyInstaller, so the
tests run in plain CI.

The release asset is `<app-id>-<version>-setup.exe`: lane D's update check looks for
a release asset matching `*setup*.exe`.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from tallyport import __version__, branding  # noqa: E402

PACKAGE: Final = branding.__name__.split(".")[0]
BUILD_DIR: Final = ROOT / "build" / "packaging"
DIST_DIR: Final = ROOT / "dist"
ICON_APP: Final = ROOT / branding.ASSETS_ICONS / branding.ICON_APP
# Files that ship beside the executables and on the installer's license page.
LICENSE_FILES: Final = ("LICENSE", "NOTICE", "THIRD-PARTY-NOTICES.txt")
# Built-in Help renders these Markdown files (lane E), bundled at the same relative
# path under the tray's bundle root. Lane G writes them; a build without one warns.
TRAY_DOCS: Final = ("docs/user-guide.md",)
# Declared by wxPython but unused; the M0 spike showed the app runs without it.
EXCLUDES: Final = ("numpy", "tkinter", f"{PACKAGE}.testing")
# Loaded with importlib (lane B's wincred, lane D's log set-up), so PyInstaller's
# import analysis can't see them. pywin32 itself imports win32timezone from C when
# CredRead converts a credential's LastWritten time: without it every credential read
# in a built executable fails with ModuleNotFoundError.
WIN32_HIDDEN_IMPORTS: Final = (
    "win32cred",
    "pywintypes",
    "win32api",
    "win32con",
    "win32timezone",
)

# Worker commands the installer runs. PENDING contract (contracts/worker.py has no such
# commands yet): the coordinator adds them or tells lane H the real names.
WORKER_REGISTER_TASK: Final = "register-task"
WORKER_UNREGISTER_TASK: Final = "unregister-task"
WORKER_UNINSTALL_CLEANUP: Final = "uninstall-cleanup"
# Tray switch that closes a running tray cleanly before an upgrade (plan: Failure
# modes). PENDING lane E.
TRAY_QUIT_SWITCH: Final = "--quit"


@dataclass(frozen=True)
class Role:
    """One of the three one-file executables (D10)."""

    key: str
    module: str  # entry module, relative to the package
    function: str  # entry function; returns the process exit code
    console: bool  # only the CLI is a console build (stdio MCP and `query`)
    description: str  # FileDescription, after the display name

    def entry_module(self) -> str:
        return f"{PACKAGE}.{self.module}"

    def exe_name(self, ident: branding.Identity) -> str:
        return {
            "tray": ident.exe_tray,
            "worker": ident.exe_worker,
            "cli": ident.exe_cli,
        }[self.key]


# Entry points. The worker's is lane D's `worker/main.py`; the tray (lane E) and the
# CLI (lane I) entry modules are the names lane H expects; adjust here if they differ.
ROLES: Final = (
    Role("tray", "ui.app", "main", console=False, description="tray app"),
    Role("worker", "worker.main", "main", console=False, description="sync worker"),
    Role("cli", "cli.main", "main", console=True, description="command line"),
)
ROLE_BY_KEY: Final = {r.key: r for r in ROLES}

_VERSION_RE: Final = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def version_tuple(version: str, build: int = 0) -> tuple[int, int, int, int]:
    """Windows version resources hold four 16-bit numbers. Pre-release suffixes
    ("1.2.0b1") keep only their numeric part."""
    m = _VERSION_RE.match(version)
    if not m:
        raise ValueError(f"not a version: {version!r}")
    parts = (*(int(g or 0) for g in m.groups()), build)
    if any(not 0 <= p <= 0xFFFF for p in parts):
        raise ValueError(f"version part out of range for Windows: {version!r}")
    a, b, c, d = parts
    return a, b, c, d


def installer_basename(ident: branding.Identity, version: str) -> str:
    """Inno Setup's OutputBaseFilename; the asset matches lane D's `*setup*.exe`."""
    return f"{ident.app_id}-{version}-setup"


def credhelper_targets(ident: branding.Identity) -> dict[str, str]:
    """Credential Manager targets the installer writes or deletes, exactly as the app
    names them (lane B's wincred store: CRED_TYPE_GENERIC, LOCAL_MACHINE, UTF-16-LE)."""
    return {
        "CredClientId": ident.cred_client_id,
        "CredSecretSandbox": ident.cred_secret("sandbox"),
        "CredSecretProduction": ident.cred_secret("production"),
        "CredPrefix": f"{ident.app_id}/",
    }


def render_version_file(ident: branding.Identity, role: Role, version: str) -> str:
    """PyInstaller `--version-file` text (a VSVersionInfo expression)."""
    nums = version_tuple(version)
    dotted = ".".join(str(n) for n in nums)
    strings = {
        "CompanyName": branding.PUBLISHER,
        "FileDescription": f"{ident.display_name} {role.description}",
        "FileVersion": dotted,
        "InternalName": Path(role.exe_name(ident)).stem,
        "LegalCopyright": f"Copyright {branding.PUBLISHER}. {branding.LICENSE_ID}.",
        "OriginalFilename": role.exe_name(ident),
        "ProductName": ident.display_name,
        "ProductVersion": version,
        "Comments": branding.NOT_AFFILIATED,
    }
    structs = ",\n".join(f"          StringStruct({k!r}, {v!r})" for k, v in strings.items())
    return (
        "# Generated by packaging/build_info.py; do not edit.\n"
        "VSVersionInfo(\n"
        "  ffi=FixedFileInfo(\n"
        f"    filevers={nums!r},\n"
        f"    prodvers={nums!r},\n"
        "    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),\n"
        "  kids=[\n"
        "    StringFileInfo([\n"
        "      StringTable('040904B0', [\n"
        f"{structs}])]),\n"
        "    VarFileInfo([VarStruct('Translation', [1033, 1200])])])\n"
    )


def render_launcher(module: str, function: str) -> str:
    """The script PyInstaller analyses: a static import, so the entry module and
    everything it imports are found, then the exit code."""
    if not re.fullmatch(r"[A-Za-z_][\w.]*", module) or not function.isidentifier():
        raise ValueError("entry must be module.path:function")
    return (
        "# Generated by packaging/build_info.py; do not edit.\n"
        "import sys\n\n"
        f"from {module} import {function} as _entry\n\n"
        "sys.exit(_entry())\n"
    )


def render_spec(role: Role, launcher: Path, version_file: Path) -> str:
    """A spec stub; the shared body is packaging/pyi_spec.py."""
    here = Path(__file__).resolve().parent
    return (
        "# Generated by packaging/build_info.py; do not edit.\n"
        "import sys\n\n"
        f"sys.path.insert(0, {str(here)!r})\n"
        "import pyi_spec  # noqa: E402\n\n"
        f"pyi_spec.build(globals(), role={role.key!r}, launcher={str(launcher)!r}, "
        f"version_file={str(version_file)!r})\n"
    )


def _iss_string(value: str) -> str:
    """An ISPP string literal (default C-style parsing: backslash escapes)."""
    if any(ord(ch) < 0x20 for ch in value):
        raise ValueError("control characters can't go into an Inno Setup define")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def iss_defines(
    ident: branding.Identity, version: str, paths: dict[str, Path] | None = None
) -> dict[str, str]:
    guid = ident.installer_app_id
    values = {
        "AppIdName": ident.app_id,
        "AppName": ident.display_name,
        "AppVersion": version,
        "AppVersionNumeric": ".".join(str(n) for n in version_tuple(version)),
        "AppPublisher": branding.PUBLISHER,
        "AppURL": branding.SOURCE_URL,
        "NotAffiliated": branding.NOT_AFFILIATED,
        "InstallerAppId": guid,
        # [Setup] AppId needs the opening brace doubled.
        "InstallerAppIdSetup": "{" + guid,
        "OutputBase": installer_basename(ident, version),
        "ExeTray": ident.exe_tray,
        "ExeWorker": ident.exe_worker,
        "ExeCli": ident.exe_cli,
        "MutexApp": ident.mutex_app,
        "MutexSync": ident.mutex_sync,
        "AppUserModelId": ident.app_user_model_id,
        "TaskName": ident.task_name,
        "WorkerRegisterTask": WORKER_REGISTER_TASK,
        "WorkerUnregisterTask": WORKER_UNREGISTER_TASK,
        "WorkerUninstallCleanup": WORKER_UNINSTALL_CLEANUP,
        "TrayQuitSwitch": TRAY_QUIT_SWITCH,
        **credhelper_targets(ident),
    }
    for key, path in (paths or {}).items():
        values[key] = str(path)
    return values


def render_iss_defines(
    ident: branding.Identity, version: str, paths: dict[str, Path] | None = None
) -> str:
    lines = ["; Generated by packaging/build_info.py; do not edit.\n"]
    for key, value in iss_defines(ident, version, paths).items():
        lines.append(f"#define {key} {_iss_string(value)}\n")
    return "".join(lines)


def license_page_text(root: Path = ROOT) -> str:
    """The installer's one scrollable license page: the project license, the NOTICE
    and the third-party notices."""
    parts = []
    for name in LICENSE_FILES:
        text = (root / name).read_text(encoding="utf-8")
        parts.append(f"===== {name} =====\n\n{text.rstrip()}\n")
    return "\n\n".join(parts)


def current() -> tuple[branding.Identity, str]:
    return branding.identity(), __version__
