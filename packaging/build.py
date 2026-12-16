# SPDX-License-Identifier: Apache-2.0
"""Build the three one-file executables and, optionally, the installer.

    python packaging/build.py generate              # generated files only
    python packaging/build.py exes [--roles worker] [--entry worker=pkg.mod:main]
    python packaging/build.py installer [--iscc PATH] [--credhelper PATH]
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
CREDHELPER_DEFAULT = bi.ROOT / "build" / "credhelper" / "credhelper.dll"
ISS_SCRIPT = bi.ROOT / "installer" / "setup.iss"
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


def generate_installer_inputs(credhelper: Path) -> Path:
    """Write the license page text and the Inno Setup defines; returns the defines."""
    ident, version = bi.current()
    bi.BUILD_DIR.mkdir(parents=True, exist_ok=True)
    license_page = bi.BUILD_DIR / "license.txt"
    license_page.write_text(bi.license_page_text(), encoding="utf-8")
    defines = bi.BUILD_DIR / "defines.iss"
    paths = {
        "RepoRoot": bi.ROOT,
        "BinDir": BIN_DIR,
        "OutputDir": bi.DIST_DIR,
        "LicensePage": license_page,
        "CredhelperDll": credhelper,
        "IconApp": bi.ICON_APP,
        "WizardSmall55": bi.ROOT / bi.branding.ASSETS_ICONS / "wizard-small-55.bmp",
        "WizardSmall110": bi.ROOT / bi.branding.ASSETS_ICONS / "wizard-small-110.bmp",
    }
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


def find_iscc(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    found = shutil.which("ISCC")
    if found:
        return Path(found)
    for base in ISCC_CANDIDATES:
        for candidate in sorted(base.glob("Inno Setup */ISCC.exe"), reverse=True):
            return candidate
    raise SystemExit("ISCC.exe (Inno Setup) not found; pass --iscc")


def build_installer(iscc: Path, credhelper: Path) -> Path:
    if not credhelper.is_file():
        raise SystemExit(f"credhelper.dll not found at {credhelper}; build native/credhelper")
    defines = generate_installer_inputs(credhelper)
    cmd = [str(iscc), "/Q", f"/DDefinesFile={defines}", str(ISS_SCRIPT)]
    if os.environ.get("SIGNTOOL_COMMAND"):
        # The release workflow sets this only when signing secrets exist.
        cmd.insert(1, f"/Ssigntool={os.environ['SIGNTOOL_COMMAND']}")
        cmd.insert(2, "/DUseSignTool")
    subprocess.run(cmd, check=True, cwd=bi.ROOT)  # noqa: S603
    ident, version = bi.current()
    return bi.DIST_DIR / f"{bi.installer_basename(ident, version)}.exe"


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
    inst.add_argument("--credhelper", default=str(CREDHELPER_DEFAULT))
    info = sub.add_parser("info", help="print a build value")
    info.add_argument("field", choices=["installer-name", "version", "app-id"])
    args = parser.parse_args(argv)

    if args.command == "generate":
        for role in bi.ROLES:
            generate_role(role)
        generate_installer_inputs(CREDHELPER_DEFAULT)
    elif args.command == "exes":
        keys = [k.strip() for k in args.roles.split(",") if k.strip()]
        unknown = [k for k in keys if k not in bi.ROLE_BY_KEY]
        if unknown:
            parser.error(f"unknown roles: {', '.join(unknown)}")
        build_exes([bi.ROLE_BY_KEY[k] for k in keys], dict(args.entry))
    elif args.command == "installer":
        out = build_installer(find_iscc(args.iscc), Path(args.credhelper))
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
