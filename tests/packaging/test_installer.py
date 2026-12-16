# SPDX-License-Identifier: Apache-2.0
"""The Inno Setup script: per-user, branded only through generated defines, and the
Plaid keys go only to Credential Manager (rules 15, 25; F16, F26, F30).

Static checks run everywhere. When Inno Setup is installed (ISCC on PATH, in a usual
install folder, or ISCC=<path>), the script is compiled against stand-in
executables; the installer is never run.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import build
import build_info as bi
import pytest

from tallyport import branding

SCRIPT = bi.ROOT / "installer" / "setup.iss"
TEXT = SCRIPT.read_text(encoding="utf-8")


def _section(name: str) -> str:
    m = re.search(rf"^\[{name}\]\n(.*?)(?=^\[|\Z)", TEXT, re.M | re.S)
    assert m, name
    return m.group(1)


def _code() -> str:
    """[Code] without { } and // comments (strings kept), so checks see what runs."""
    src, out, i, in_str = _section("Code"), [], 0, False
    while i < len(src):
        ch = src[i]
        if in_str:
            in_str = ch != "'"
        elif ch == "'":
            in_str = True
        elif ch == "{":
            i = src.index("}", i) + 1
            continue
        elif src.startswith("//", i):
            i = src.find("\n", i)
            i = len(src) if i < 0 else i
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _setup() -> dict[str, str]:
    out = {}
    for line in _section("Setup").splitlines():
        if "=" in line and not line.startswith((";", "#")):
            key, _, value = line.partition("=")
            out[key.strip()] = value.strip()
    return out


def test_script_names_nothing_literally() -> None:
    """Rule 25: names, GUID, mutexes and credential targets come from the defines."""
    assert branding.DISPLAY_NAME not in TEXT
    assert branding.APP_ID not in TEXT.lower()
    assert branding.identity().installer_app_id.strip("{}") not in TEXT


def test_every_define_used_exists() -> None:
    used = set(re.findall(r"\{#(\w+)\}", TEXT))
    known = set(bi.iss_defines(branding.identity(), "1.0.0")) | set(build.INSTALLER_PATHS)
    assert used <= known, used - known


def test_per_user_without_admin() -> None:
    s = _setup()
    assert s["PrivilegesRequired"] == "lowest"
    assert "PrivilegesRequiredOverridesAllowed" not in s
    assert s["DefaultDirName"].startswith("{autopf}")
    assert s["AppId"] == "{#InstallerAppIdSetup}"
    assert s["OutputBaseFilename"] == "{#OutputBase}"
    assert s["AppMutex"] == "{#MutexApp}"
    assert s["DisableDirPage"] == "yes"
    assert s["MinVersion"] == "10.0.19045"
    assert s["SetupIconFile"] == "{#IconApp}"
    assert s["LicenseFile"] == "{#LicensePage}"


def test_signing_only_when_asked() -> None:
    block = re.search(r"#ifdef UseSignTool\n(.*?)#endif", TEXT, re.S)
    assert block and "SignTool=" in block.group(1)
    outside = TEXT.replace(block.group(0), "")
    assert "SignTool=" not in outside


def test_welcome_says_not_affiliated() -> None:
    assert "{#NotAffiliated}" in _section("Messages")


def test_tasks_and_defaults() -> None:
    tasks = _section("Tasks")
    assert re.search(r'Name: "desktopicon";.*Flags: unchecked', tasks)
    assert re.search(r'Name: "startmenu";(?!.*unchecked)', tasks)
    assert re.search(r'Name: "startwithwindows";(?!.*unchecked)', tasks)
    icons = _section("Icons")
    # Start menu shortcut <display_name>.lnk with the toast AppUserModelID (lane E).
    assert (
        'Name: "{autoprograms}\\{#AppName}"; Filename: "{app}\\{#ExeTray}"; '
        'AppUserModelID: "{#AppUserModelId}"; Tasks: startmenu'
    ) in icons


def test_task_registered_through_the_worker() -> None:
    run = _section("Run")
    assert 'Filename: "{app}\\{#ExeWorker}"; Parameters: "{#WorkerRegisterTask}"' in run
    assert "schtasks" not in TEXT.lower()
    assert "RunWorker('{#WorkerUnregisterTask}')" in _code()


def test_keys_go_only_to_credential_manager() -> None:
    """Rule 15: the key fields reach credhelper and nothing else."""
    code = _code()
    assert "TPasswordEdit" in code
    for field in ("ClientIdEdit.Text", "SecretEdit.Text"):
        for line in code.splitlines():
            if field in line and "CredWrite(" not in line:
                # Allowed: emptiness checks, validation and clearing the field.
                assert re.search(
                    rf"Trim\({re.escape(field)}\)\s*(<>|=)\s*''|:= Trim\({re.escape(field)}\)"
                    rf"|{re.escape(field)} := ''",
                    line,
                ), line
    for forbidden in (
        "Log(",
        "SaveStringToFile",
        "SaveStringsToFile",
        "RegWriteStringValue",
        "RegWriteExpandStringValue",
        "RegWriteBinaryValue",
        "SetIniString",
        "SetPreviousData",
        "RegisterPreviousData",
    ):
        assert forbidden not in code, forbidden
    writes = re.findall(r"CredWrite\('?([^,]+?)'?, Trim\((\w+)\.Text\)\)", code)
    assert ("{#CredClientId}", "ClientIdEdit") in writes
    assert ("SecretTarget", "SecretEdit") in writes
    assert "'{#CredSecretProduction}'" in code and "'{#CredSecretSandbox}'" in code


def test_keys_never_on_a_command_line() -> None:
    for line in _code().splitlines():
        if "Exec(" in line or "ShellExec" in line:
            assert "Edit" not in line and "Secret" not in line, line


def test_credhelper_both_bitnesses() -> None:
    files = _section("Files")
    for arch in ("X86", "X64"):
        assert (
            f'Source: "{{#Credhelper{arch}}}"; DestName: "credhelper-{arch.lower()}.dll"; '
            "Flags: dontcopy"
        ) in files
    code = _section("Code")
    assert code.count("@files:credhelper-x86.dll stdcall delayload setuponly") == 2
    assert code.count("@{app}\\credhelper-x86.dll stdcall delayload uninstallonly") == 1


def test_uninstall_keeps_everything_by_default() -> None:
    code = _code()
    for flag in ("DeleteData", "DeleteBackups", "DeleteSecrets", "DisconnectBanks"):
        assert re.search(rf"{flag} := \w+\.Checked;", code), flag
        assert f"{flag} := True" not in code
    assert "DelTree(ExpandConstant('{localappdata}\\{#AppIdName}')" in code
    assert "RegDeleteValue(HKCU, RunKey, '{#AppIdName}')" in code
    assert "CredDeletePrefix('{#CredPrefix}')" in code


def test_upgrade_skips_choices_and_keeps_startup_choice() -> None:
    code = _code()
    assert "(PageID = wpWelcome) or (PageID = wpLicense)" in code
    assert "(PageID = wpSelectTasks)" in code
    assert "Check: IsFreshInstall" in _section("Registry")
    assert "QuitTray(" in code and "{#TrayQuitSwitch}" in code
    assert "CheckForMutexes('{#MutexSync}')" in code


def _stand_ins(tmp: Path) -> tuple[Path, Path]:
    ident = branding.identity()
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    for exe in (ident.exe_tray, ident.exe_worker, ident.exe_cli):
        (bin_dir / exe).write_bytes(b"MZ stand-in")
    cred = tmp / "credhelper"
    for arch in build.CREDHELPER_ARCHES:
        (cred / arch).mkdir(parents=True)
        (cred / arch / "credhelper.dll").write_bytes(b"MZ stand-in")
    return bin_dir, cred


def test_script_compiles(tmp_path: Path) -> None:
    iscc = build.iscc_path(os.environ.get("ISCC"))
    if iscc is None or not iscc.is_file():
        pytest.skip("Inno Setup (ISCC.exe) not installed")
    bin_dir, cred = _stand_ins(tmp_path)
    out = tmp_path / "out"
    defines = build.generate_installer_inputs(
        cred, bin_dir=bin_dir, out_dir=out, build_dir=tmp_path / "gen"
    )
    result = subprocess.run(
        [str(iscc), "/Q", f"/DDefinesFile={defines}", str(SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    ident, version = bi.current()
    assert (out / f"{bi.installer_basename(ident, version)}.exe").is_file()
