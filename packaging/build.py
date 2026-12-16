# SPDX-License-Identifier: Apache-2.0
"""Build the three one-file executables and, optionally, the installer.

    python packaging/build.py generate              # generated files only
    python packaging/build.py exes [--roles worker] [--entry worker=pkg.mod:main]
    python packaging/build.py installer [--iscc PATH] [--credhelper-dir DIR]
    python packaging/build.py info installer-name   # e.g. for the release workflow

Output: `dist/bin/` holds the executables with LICENSE, NOTICE and
THIRD-PARTY-NOTICES.txt beside them; `dist/<app-id>-<version>-setup.exe` is the
installer. Generated specs, launchers, version files and the Inno Setup defines go to
`build/packaging/`. Signing is not done here: the release workflow signs only when
signing secrets exist.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_info as bi

BIN_DIR = bi.DIST_DIR / "bin"
# native/credhelper/build.ps1 writes <dir>/x86/credhelper.dll and <dir>/x64/credhelper.dll.
CREDHELPER_DIR = bi.ROOT / "build" / "credhelper"
CREDHELPER_ARCHES = ("x86", "x64")
ISS_SCRIPT = bi.ROOT / "installer" / "setup.iss"
# Path defines generate_installer_inputs adds to build_info.iss_defines.
INSTALLER_PATHS = (
    "RepoRoot",
    "BinDir",
    "OutputDir",
    "LicensePage",
    "CredhelperX86",
    "CredhelperX64",
    "IconApp",
    "WizardSmall55",
    "WizardSmall110",
)
ISCC_CANDIDATES = (
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")),
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")),
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
)


def generate_role(role: bi.Role, entry: tuple[str, str] | None = None) -> Path:
    """Write the launcher, version file and spec stub for one executable."""
    ident, version = bi.current()
    out = bi.BUILD_DIR / role.key
    out.mkdir(parents=True, exist_ok=True)
    module, function = entry or (role.entry_module(), role.function)
    launcher = out / "launcher.py"
    launcher.write_text(bi.render_launcher(module, function), encoding="utf-8")
    version_file = out / "version_info.txt"
    version_file.write_text(bi.render_version_file(ident, role, version), encoding="utf-8")
    spec = bi.BUILD_DIR / f"{role.key}.spec"
    spec.write_text(bi.render_spec(role, launcher, version_file), encoding="utf-8")
    return spec


def generate_installer_inputs(
    credhelper_dir: Path,
    *,
    bin_dir: Path = BIN_DIR,
    out_dir: Path = bi.DIST_DIR,
    build_dir: Path = bi.BUILD_DIR,
) -> Path:
    """Write the license page text and the Inno Setup defines; returns the defines."""
    ident, version = bi.current()
    build_dir.mkdir(parents=True, exist_ok=True)
    license_page = build_dir / "license.txt"
    license_page.write_text(bi.license_page_text(), encoding="utf-8")
    defines = build_dir / "defines.iss"
    paths = {
        "RepoRoot": bi.ROOT,
        "BinDir": bin_dir,
        "OutputDir": out_dir,
        "LicensePage": license_page,
        "CredhelperX86": credhelper_dir / "x86" / "credhelper.dll",
        "CredhelperX64": credhelper_dir / "x64" / "credhelper.dll",
        "IconApp": bi.ICON_APP,
        "WizardSmall55": bi.ROOT / bi.branding.ASSETS_ICONS / "wizard-small-55.bmp",
        "WizardSmall110": bi.ROOT / bi.branding.ASSETS_ICONS / "wizard-small-110.bmp",
    }
    assert tuple(paths) == INSTALLER_PATHS
    # Inno Setup reads .iss includes as UTF-8 when they carry a BOM.
    defines.write_text(bi.render_iss_defines(ident, version, paths), encoding="utf-8-sig")
    return defines


def build_exes(roles: Sequence[bi.Role], entries: dict[str, tuple[str, str]]) -> None:
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    for role in roles:
        spec = generate_role(role, entries.get(role.key))
        cmd = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(BIN_DIR),
            "--workpath",
            str(bi.ROOT / "build" / "pyinstaller" / role.key),
            str(spec),
        ]
        subprocess.run(cmd, check=True, cwd=bi.ROOT)  # noqa: S603
    for name in bi.LICENSE_FILES:
        shutil.copy2(bi.ROOT / name, BIN_DIR / name)


def iscc_path(explicit: str | None = None) -> Path | None:
    """ISCC.exe: the one named, on PATH, or the newest Inno Setup install found."""
    if explicit:
        return Path(explicit)
    found = shutil.which("ISCC")
    if found:
        return Path(found)
    for base in ISCC_CANDIDATES:
        for candidate in sorted(base.glob("Inno Setup */ISCC.exe"), reverse=True):
            return candidate
    return None


def find_iscc(explicit: str | None) -> Path:
    found = iscc_path(explicit)
    if found is None:
        raise SystemExit("ISCC.exe (Inno Setup) not found; pass --iscc")
    return found


def build_installer(iscc: Path, credhelper_dir: Path) -> Path:
    for arch in CREDHELPER_ARCHES:
        dll = credhelper_dir / arch / "credhelper.dll"
        if not dll.is_file():
            raise SystemExit(f"{dll} not found; run native/credhelper/build.ps1")
    compile_installer(iscc, generate_installer_inputs(credhelper_dir))
    ident, version = bi.current()
    return bi.DIST_DIR / f"{bi.installer_basename(ident, version)}.exe"


def compile_installer(iscc: Path, defines: Path) -> None:
    cmd = [str(iscc), "/Q", f"/DDefinesFile={defines}", str(ISS_SCRIPT)]
    signtool = os.environ.get("SIGNTOOL_COMMAND")
    if signtool:
        # The release workflow sets this only when signing secrets exist.
        cmd[1:1] = [f"/Ssigntool={signtool}", "/DUseSignTool"]
    subprocess.run(cmd, check=True, cwd=bi.ROOT)  # noqa: S603


def _parse_entry(text: str) -> tuple[str, tuple[str, str]]:
    role, _, target = text.partition("=")
    module, _, function = target.partition(":")
    if role not in bi.ROLE_BY_KEY or not module or not function:
        raise argparse.ArgumentTypeError("use ROLE=module.path:function")
    return role, (module, function)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("generate", help="write generated files only")
    exes = sub.add_parser("exes", help="build the executables with PyInstaller")
    exes.add_argument("--roles", default=",".join(bi.ROLE_BY_KEY))
    exes.add_argument(
        "--entry",
        action="append",
        type=_parse_entry,
        default=[],
        help="override an entry point, ROLE=module.path:function (smoke builds)",
    )
    inst = sub.add_parser("installer", help="compile the Inno Setup installer")
    inst.add_argument("--iscc")
    inst.add_argument("--credhelper-dir", default=str(CREDHELPER_DIR))
    info = sub.add_parser("info", help="print a build value")
    info.add_argument("field", choices=["installer-name", "version", "app-id"])
    args = parser.parse_args(argv)

    if args.command == "generate":
        for role in bi.ROLES:
            generate_role(role)
        generate_installer_inputs(CREDHELPER_DIR)
    elif args.command == "exes":
        keys = [k.strip() for k in args.roles.split(",") if k.strip()]
        unknown = [k for k in keys if k not in bi.ROLE_BY_KEY]
        if unknown:
            parser.error(f"unknown roles: {', '.join(unknown)}")
        build_exes([bi.ROLE_BY_KEY[k] for k in keys], dict(args.entry))
    elif args.command == "installer":
        out = build_installer(find_iscc(args.iscc), Path(args.credhelper_dir))
        print(out)
    else:
        ident, version = bi.current()
        value = {
            "installer-name": f"{bi.installer_basename(ident, version)}.exe",
            "version": version,
            "app-id": ident.app_id,
        }[args.field]
        print(value)
    return 0


if __name__ == "__main__":
    sys.exit(main())
