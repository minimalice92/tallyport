# SPDX-License-Identifier: Apache-2.0
"""WinCredStore against a stand-in win32cred: never the real Credential Manager."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tallyport.branding import Identity
from tallyport.contracts.platform import CREDENTIAL_MAX_BYTES, SecretStore, SecretUnavailable
from tallyport.secrets import wincred
from tallyport.secrets.scrubber import REDACTED, Scrubber
from tallyport.secrets.wincred import (
    SecretWriteError,
    Win32CredApi,
    WinCredStore,
    decode_value,
    encode_value,
)

from .fake_win32 import FakeWin32Cred, FakeWinError

IDENT = Identity(app_id="credtest", display_name="Cred Test")
SECRET = "test-secret-not-real"


@pytest.fixture
def cred() -> FakeWin32Cred:
    return FakeWin32Cred()


@pytest.fixture
def scrubber() -> Scrubber:
    return Scrubber()


@pytest.fixture
def store(cred: FakeWin32Cred, scrubber: Scrubber) -> WinCredStore:
    return WinCredStore(IDENT, api=Win32CredApi(cred, FakeWinError), scrubber=scrubber)


def test_implements_the_contract(store: WinCredStore) -> None:
    assert isinstance(store, SecretStore)


def test_round_trip_uses_the_exact_target_and_utf16_blob(
    store: WinCredStore, cred: FakeWin32Cred
) -> None:
    target = IDENT.cred_secret("sandbox")
    store.set(target, SECRET)
    assert target == "credtest/secret/sandbox"
    assert cred.creds[target]["CredentialBlob"] == SECRET.encode("utf-16-le")
    assert store.get(target) == SECRET


def test_absent_is_none_and_delete_reports_existence(store: WinCredStore) -> None:
    target = IDENT.cred_item("item-1")
    assert store.get(target) is None
    assert store.delete(target) is False
    store.set(target, "access-sandbox-not-real")
    assert store.delete(target) is True
    assert store.get(target) is None


def test_non_ascii_values_round_trip(store: WinCredStore) -> None:
    store.set(IDENT.cred_backup_passphrase, "pässwörd ☃ not real")
    assert store.get(IDENT.cred_backup_passphrase) == "pässwörd ☃ not real"


def test_unreadable_credential_raises_secret_unavailable(
    store: WinCredStore, cred: FakeWin32Cred
) -> None:
    target = IDENT.cred_db_key
    cred.fail_read[target] = 5  # access denied, e.g. DPAPI after an admin password reset
    with pytest.raises(SecretUnavailable) as info:
        store.get(target)
    assert "Windows error 5" in str(info.value)
    assert target in str(info.value)


@pytest.mark.parametrize("blob", [b"\x00", b"", b"\x00\xd8"])  # odd, empty, lone surrogate
def test_corrupt_blob_raises_secret_unavailable(
    store: WinCredStore, cred: FakeWin32Cred, blob: bytes
) -> None:
    target = IDENT.cred_db_key
    cred.creds[target] = {"TargetName": target, "CredentialBlob": blob}
    with pytest.raises(SecretUnavailable):
        store.get(target)


def test_missing_blob_is_treated_as_empty(store: WinCredStore, cred: FakeWin32Cred) -> None:
    cred.creds[IDENT.cred_db_key] = {"TargetName": IDENT.cred_db_key, "CredentialBlob": None}
    with pytest.raises(SecretUnavailable):
        store.get(IDENT.cred_db_key)


def test_text_blob_from_pywin32_is_accepted(store: WinCredStore, cred: FakeWin32Cred) -> None:
    cred.creds[IDENT.cred_client_id] = {"CredentialBlob": "fake-client-not-real"}
    assert store.get(IDENT.cred_client_id) == "fake-client-not-real"


def test_write_and_delete_failures_never_carry_the_value(
    store: WinCredStore, cred: FakeWin32Cred
) -> None:
    cred.fail_write = 1312
    with pytest.raises(SecretWriteError) as info:
        store.set(IDENT.cred_client_id, SECRET)
    assert SECRET not in str(info.value) and SECRET not in repr(info.value)
    assert "Windows error 1312" in str(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__
    cred.fail_write = None
    store.set(IDENT.cred_client_id, SECRET)
    cred.fail_delete = 5
    with pytest.raises(SecretWriteError):
        store.delete(IDENT.cred_client_id)


@pytest.mark.parametrize(
    "target",
    [
        "other-app/secret/sandbox",
        "credtest",
        "credtest/",
        "credtestx/db-key",
        "Microsoft_OC1:uri=someone",
        "",
    ],
)
def test_targets_outside_the_namespace_are_refused(
    store: WinCredStore, cred: FakeWin32Cred, target: str
) -> None:
    for call in (lambda: store.get(target), lambda: store.delete(target)):
        with pytest.raises(ValueError) as info:
            call()
        assert target == "" or target not in str(info.value)
    with pytest.raises(ValueError):
        store.set(target, SECRET)
    assert cred.calls == []  # nothing reached the credential API


def test_size_limit(store: WinCredStore) -> None:
    store.set(IDENT.cred_db_key, "a" * (CREDENTIAL_MAX_BYTES // 2))
    with pytest.raises(ValueError) as info:
        store.set(IDENT.cred_db_key, "b" * (CREDENTIAL_MAX_BYTES // 2 + 1))
    assert "bbbb" not in str(info.value)


@pytest.mark.parametrize("bad", ["", None, 42])
def test_empty_or_non_text_values_are_refused(store: WinCredStore, bad: object) -> None:
    with pytest.raises(ValueError):
        store.set(IDENT.cred_db_key, bad)  # type: ignore[arg-type]


def test_values_read_or_written_are_registered_with_the_scrubber(
    store: WinCredStore, cred: FakeWin32Cred, scrubber: Scrubber
) -> None:
    store.set(IDENT.cred_client_id, "fake-client-not-real")
    cred.creds[IDENT.cred_db_key] = {
        "CredentialBlob": "stored-elsewhere-not-real".encode("utf-16-le")
    }
    store.get(IDENT.cred_db_key)
    out = scrubber.scrub("a fake-client-not-real b stored-elsewhere-not-real c")
    assert out == f"a {REDACTED} b {REDACTED} c"


def test_repr_shows_only_the_namespace(store: WinCredStore) -> None:
    store.set(IDENT.cred_client_id, SECRET)
    assert repr(store) == "WinCredStore(namespace='credtest/')"


def test_log_lines_name_targets_only(store: WinCredStore, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("DEBUG"):
        store.set(IDENT.cred_client_id, SECRET)
        store.get(IDENT.cred_client_id)
        store.delete(IDENT.cred_client_id)
    assert SECRET not in caplog.text
    assert "credtest/client-id" in caplog.text


def test_error_without_winerror_attribute_is_handled(cred: FakeWin32Cred) -> None:
    class BareError(Exception):
        pass

    def broken(*args: object) -> None:
        raise BareError(31, "CredRead", "x")

    cred.CredRead = broken  # type: ignore[method-assign]
    api = Win32CredApi(cred, BareError)
    with pytest.raises(SecretUnavailable, match="Windows error 31"):
        api.read("credtest/db-key")

    def broken2(*args: object) -> None:
        raise BareError("no code")

    cred.CredRead = broken2  # type: ignore[method-assign]
    with pytest.raises(SecretUnavailable, match="Windows error -1"):
        api.read("credtest/db-key")


def test_default_api_loads_pywin32_lazily(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeWin32Cred()
    loaded: list[str] = []

    class FakePywintypes:
        error = FakeWinError

    def fake_import(name: str) -> object:
        loaded.append(name)
        return {"win32cred": fake, "pywintypes": FakePywintypes}[name]

    monkeypatch.setattr(wincred, "importlib", SimpleNamespace(import_module=fake_import))
    api = Win32CredApi()
    assert loaded == []
    assert api.read("credtest/db-key") is None
    assert loaded == ["win32cred", "pywintypes"]


def test_encode_decode_helpers() -> None:
    assert decode_value("t", encode_value("abc")) == "abc"
