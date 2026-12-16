# SPDX-License-Identifier: Apache-2.0
"""Per-build values come from the branding module (rule 25) and render correctly."""

from __future__ import annotations

import ast
import fnmatch
from pathlib import Path

import build_info as bi
import pytest

from tallyport import branding

RENAMED = branding.Identity(app_id="acme-sync", display_name="Acme Sync")


def test_roles_cover_the_three_executables() -> None:
    ident = branding.identity()
    names = {r.exe_name(ident) for r in bi.ROLES}
    assert names == {ident.exe_tray, ident.exe_worker, ident.exe_cli}
    consoles = [r.key for r in bi.ROLES if r.console]
    assert consoles == ["cli"], "only the CLI is a console build (rule 19, D10)"
    for role in bi.ROLES:
        assert role.entry_module().startswith(bi.PACKAGE + ".")


def test_worker_entry_is_lane_d_main() -> None:
    assert bi.ROLE_BY_KEY["worker"].entry_module() == f"{bi.PACKAGE}.worker.main"


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.0.0", (0, 0, 0, 0)),
        ("1.2.3", (1, 2, 3, 0)),
        ("1.2", (1, 2, 0, 0)),
        ("2.0.0b1", (2, 0, 0, 0)),
        ("10.20.30rc2", (10, 20, 30, 0)),
    ],
)
def test_version_tuple(version: str, expected: tuple[int, int, int, int]) -> None:
    assert bi.version_tuple(version) == expected


@pytest.mark.parametrize("bad", ["", "v1.0", "70000.0.0"])
def test_version_tuple_rejects(bad: str) -> None:
    with pytest.raises(ValueError):
        bi.version_tuple(bad)


def test_installer_name_matches_the_update_check_pattern() -> None:
    ident = branding.identity()
    name = bi.installer_basename(ident, "1.4.0") + ".exe"
    assert name == f"{ident.app_id}-1.4.0-setup.exe"
    assert fnmatch.fnmatch(name, "*setup*.exe")  # lane D's update check


def test_version_file_evaluates_in_pyinstaller() -> None:
    versioninfo = pytest.importorskip("PyInstaller.utils.win32.versioninfo")
    ident = branding.identity()
    for role in bi.ROLES:
        text = bi.render_version_file(ident, role, "1.2.3")
        vs = eval(text, vars(versioninfo).copy())
        rendered = str(vs)
        assert role.exe_name(ident) in rendered
        assert ident.display_name in rendered
        assert "(1, 2, 3, 0)" in rendered


def test_version_file_strings() -> None:
    ident = branding.identity()
    text = bi.render_version_file(ident, bi.ROLE_BY_KEY["worker"], "1.0.0")
    assert f"StringStruct('ProductName', {ident.display_name!r})" in text
    assert f"StringStruct('OriginalFilename', {ident.exe_worker!r})" in text
    assert f"StringStruct('CompanyName', {branding.PUBLISHER!r})" in text
    assert branding.NOT_AFFILIATED in text


def test_launcher_is_a_static_import() -> None:
    text = bi.render_launcher("pkg.worker.main", "main")
    tree = ast.parse(text)
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert [(i.module, i.names[0].name) for i in imports] == [("pkg.worker.main", "main")]
    assert "sys.exit(_entry())" in text


@pytest.mark.parametrize(("module", "function"), [("os; import x", "main"), ("a.b", "x y")])
def test_launcher_rejects_odd_entries(module: str, function: str) -> None:
    with pytest.raises(ValueError):
        bi.render_launcher(module, function)


def test_spec_stub_calls_the_shared_body(tmp_path: Path) -> None:
    text = bi.render_spec(bi.ROLE_BY_KEY["cli"], tmp_path / "l.py", tmp_path / "v.txt")
    ast.parse(text)
    assert "pyi_spec.build(globals(), role='cli'" in text
    assert repr(str(tmp_path / "l.py")) in text


def test_iss_defines_come_from_the_identity() -> None:
    ident = branding.identity()
    d = bi.iss_defines(ident, "1.0.0")
    assert d["InstallerAppId"] == ident.installer_app_id
    assert d["InstallerAppIdSetup"] == "{" + ident.installer_app_id
    assert d["MutexApp"] == ident.mutex_app
    assert d["AppUserModelId"] == ident.app_user_model_id
    assert d["CredClientId"] == ident.cred_client_id
    assert d["CredSecretSandbox"] == ident.cred_secret("sandbox")
    assert d["CredSecretProduction"] == ident.cred_secret("production")
    assert d["CredPrefix"] == ident.app_id + "/"
    assert d["OutputBase"] == bi.installer_basename(ident, "1.0.0")
    assert d["NotAffiliated"] == branding.NOT_AFFILIATED


def test_rename_changes_display_fields_only() -> None:
    """Rule 25: a new display name leaves every internal identifier alone."""
    base = bi.iss_defines(branding.Identity(RENAMED.app_id, "Something Else"), "1.0.0")
    renamed = bi.iss_defines(RENAMED, "1.0.0")
    changed = {k for k in base if base[k] != renamed[k]}
    assert changed == {"AppName"}


def test_renamed_identity_leaves_no_trace_of_the_real_one() -> None:
    text = bi.render_iss_defines(RENAMED, "1.0.0")
    for role in bi.ROLES:
        text += bi.render_version_file(RENAMED, role, "1.0.0")
    # The source URL and publisher are branding constants of their own, edited there.
    text = text.replace(branding.SOURCE_URL, "").replace(branding.PUBLISHER, "")
    assert branding.APP_ID not in text.lower()
    assert branding.DISPLAY_NAME not in text


def test_iss_strings_are_escaped(tmp_path: Path) -> None:
    path = tmp_path / 'a"b'
    text = bi.render_iss_defines(branding.identity(), "1.0.0", {"Weird": path})
    line = next(ln for ln in text.splitlines() if ln.startswith("#define Weird "))
    literal = line.removeprefix("#define Weird ")
    assert literal.startswith('"') and literal.endswith('"')
    assert ast.literal_eval(literal) == str(path)  # C-style escapes, like ISPP's


def test_iss_strings_refuse_control_characters() -> None:
    with pytest.raises(ValueError):
        bi.render_iss_defines(branding.identity(), "1.0.0", {"Bad": Path("a\nb")})


def test_license_page_carries_every_notice() -> None:
    text = bi.license_page_text()
    for name in bi.LICENSE_FILES:
        assert f"===== {name} =====" in text
    assert "Apache License" in text


def test_numpy_is_excluded() -> None:
    assert "numpy" in bi.EXCLUDES
    assert f"{bi.PACKAGE}.testing" in bi.EXCLUDES


def test_packaging_sources_name_nothing_literally() -> None:
    """Rule 25 beyond .py files: specs and launchers are generated, so the tracked
    packaging files never spell the display name or app ID."""
    import_line = f"from {bi.PACKAGE} import"
    for path in sorted((bi.ROOT / "packaging").glob("*")):
        if path.is_file() and path.suffix in {".py", ".spec", ".iss", ".txt", ".yml"}:
            text = path.read_text(encoding="utf-8")
            assert branding.DISPLAY_NAME not in text, path
            assert branding.APP_ID not in text.replace(import_line, ""), path
