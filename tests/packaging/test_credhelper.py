# SPDX-License-Identifier: Apache-2.0
"""credhelper.dll: the installer's credential writer (rule 15).

Source checks run everywhere. The DLL checks run when a build exists
(`native/credhelper/build.ps1`, or CREDHELPER_DLL naming one); they pass only bad
arguments, which the DLL refuses before it touches Credential Manager. The round trip
through the real Credential Manager is opt-in (WINDOWS_LIVE_TESTS=1, a throwaway
`<app-id>-test-<random>/` namespace) and proves the blob is what lane B's store reads.
"""

from __future__ import annotations

import ctypes
import os
import re
import struct
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

from tallyport import branding

ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT / "native" / "credhelper"
SOURCE = (SRC_DIR / "credhelper.c").read_text(encoding="utf-8")
EXPORTS = ("CredhelperWrite", "CredhelperExists", "CredhelperDelete", "CredhelperDeletePrefix")
ERROR_SUCCESS = 0
ERROR_INVALID_PARAMETER = 87
ERROR_NOT_FOUND = 1168
LIVE_ENV = "WINDOWS_LIVE_TESTS"


def _code_only(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def test_source_uses_the_shared_format() -> None:
    code = _code_only(SOURCE)
    assert "cred.Type = CRED_TYPE_GENERIC;" in code
    assert "cred.Persist = CRED_PERSIST_LOCAL_MACHINE;" in code
    # UTF-16-LE without a terminator: wcslen-style length times two bytes.
    assert "cred.CredentialBlobSize = (DWORD)(chars * sizeof(WCHAR));" in code
    assert "CRED_MAX_CREDENTIAL_BLOB_SIZE / sizeof(WCHAR)" in code


def test_source_names_no_app_and_writes_nowhere_else() -> None:
    code = _code_only(SOURCE)
    assert branding.APP_ID not in code.lower()
    for forbidden in ("printf", "fopen", "CreateFile", "OutputDebugString", "Reg", "getenv"):
        assert forbidden not in code, forbidden


def test_def_exports_every_function() -> None:
    text = (SRC_DIR / "credhelper.def").read_text(encoding="utf-8")
    for name in EXPORTS:
        assert re.search(rf"^\s+{name}\s*$", text, re.M), name
        assert f"DWORD WINAPI {name}(" in SOURCE


def _dll_path() -> Path | None:
    explicit = os.environ.get("CREDHELPER_DLL")
    if explicit:
        return Path(explicit)
    arch = "x64" if struct.calcsize("P") == 8 else "x86"
    built = ROOT / "build" / "credhelper" / arch / "credhelper.dll"
    return built if built.is_file() else None


@pytest.fixture(scope="module")
def dll() -> Any:
    if sys.platform != "win32":
        pytest.skip("Windows only")
    path = _dll_path()
    if path is None:
        pytest.skip("credhelper.dll not built (native/credhelper/build.ps1)")
    lib = ctypes.WinDLL(str(path))
    w, dw = ctypes.c_wchar_p, ctypes.c_uint32
    lib.CredhelperWrite.argtypes = [w, w]
    lib.CredhelperExists.argtypes = [w]
    lib.CredhelperDelete.argtypes = [w]
    lib.CredhelperDeletePrefix.argtypes = [w, ctypes.POINTER(dw)]
    for name in EXPORTS:
        getattr(lib, name).restype = dw
    return lib


@pytest.mark.parametrize(
    "target",
    [None, "", "ab", "noslash", "/leading", "trailing/", "wild/*", "ctl/\x01", "x/" + "y" * 300],
)
def test_dll_refuses_bad_targets(dll: Any, target: str | None) -> None:
    assert dll.CredhelperWrite(target, "value") == ERROR_INVALID_PARAMETER
    assert dll.CredhelperExists(target) == ERROR_INVALID_PARAMETER
    assert dll.CredhelperDelete(target) == ERROR_INVALID_PARAMETER


@pytest.mark.parametrize("value", [None, "", "x" * 1281])
def test_dll_refuses_bad_values(dll: Any, value: str | None) -> None:
    target = f"{uuid.uuid4().hex}/never-written"
    assert dll.CredhelperWrite(target, value) == ERROR_INVALID_PARAMETER


@pytest.mark.parametrize("prefix", [None, "", "/", "*", "a", "a/b/", "a*/"])
def test_dll_refuses_bad_prefixes(dll: Any, prefix: str | None) -> None:
    count = ctypes.c_uint32(99)
    assert dll.CredhelperDeletePrefix(prefix, ctypes.byref(count)) == ERROR_INVALID_PARAMETER
    assert count.value == 0


@pytest.mark.skipif(os.environ.get(LIVE_ENV) != "1", reason=f"opt-in: set {LIVE_ENV}=1")
def test_live_round_trip_matches_lane_b_format(dll: Any) -> None:
    """Write through the DLL, read back the way lane B's store does (win32cred,
    UTF-16-LE blob), then delete by prefix. A throwaway namespace only."""
    win32cred = pytest.importorskip("win32cred")
    prefix = f"{branding.APP_ID}-test-{uuid.uuid4().hex[:12]}/"
    ident = branding.Identity(app_id=prefix[:-1], display_name="Test")
    value = "s3crét-\U0001f511"
    try:
        assert dll.CredhelperExists(ident.cred_client_id) == ERROR_NOT_FOUND
        assert dll.CredhelperWrite(ident.cred_client_id, value) == ERROR_SUCCESS
        assert dll.CredhelperWrite(ident.cred_secret("sandbox"), value) == ERROR_SUCCESS
        assert dll.CredhelperExists(ident.cred_client_id) == ERROR_SUCCESS
        found = win32cred.CredRead(ident.cred_client_id, win32cred.CRED_TYPE_GENERIC, 0)
        assert found["Persist"] == win32cred.CRED_PERSIST_LOCAL_MACHINE
        blob = found["CredentialBlob"]
        blob = blob.encode("utf-16-le") if isinstance(blob, str) else bytes(blob)
        assert blob == value.encode("utf-16-le")  # no terminator
        count = ctypes.c_uint32()
        assert dll.CredhelperDeletePrefix(prefix, ctypes.byref(count)) == ERROR_SUCCESS
        assert count.value == 2
        assert dll.CredhelperDelete(ident.cred_client_id) == ERROR_NOT_FOUND
    finally:
        dll.CredhelperDeletePrefix(prefix, None)
