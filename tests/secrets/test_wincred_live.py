# SPDX-License-Identifier: Apache-2.0
"""Opt-in checks against the real Windows Credential Manager (see conftest.py).

Run on Windows only, by hand:  set LIVE_WINCRED_TESTS=1, then
    python -m pytest tests/secrets/test_wincred_live.py -v
Every credential is written under a fresh `<app-id>-test-<random>/` namespace and
deleted at the end, pass or fail.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Iterator

import pytest

from tallyport import branding
from tallyport.contracts.platform import CREDENTIAL_MAX_BYTES
from tallyport.secrets.wincred import WinCredStore

pytestmark = [
    pytest.mark.wincred_live,
    pytest.mark.skipif(sys.platform != "win32", reason="Windows only"),
]


@pytest.fixture
def live() -> Iterator[tuple[WinCredStore, branding.Identity]]:
    ident = branding.Identity(
        app_id=f"{branding.APP_ID}-test-{uuid.uuid4().hex[:12]}", display_name="Live Test"
    )
    assert ident.app_id != branding.APP_ID
    store = WinCredStore(ident)
    targets = [
        ident.cred_client_id,
        ident.cred_secret("sandbox"),
        ident.cred_item("live-item"),
        ident.cred_db_key,
        ident.cred_backup_passphrase,
    ]
    try:
        yield store, ident
    finally:
        for t in targets:
            store.delete(t)
        assert all(store.get(t) is None for t in targets)


def test_round_trip_absent_and_delete(live: tuple[WinCredStore, branding.Identity]) -> None:
    store, ident = live
    target = ident.cred_item("live-item")
    assert store.get(target) is None
    assert store.delete(target) is False
    store.set(target, "access-sandbox-live-test-not-real")
    assert store.get(target) == "access-sandbox-live-test-not-real"
    store.set(target, "access-sandbox-live-test-2-not-real")  # overwrite
    assert store.get(target) == "access-sandbox-live-test-2-not-real"
    assert store.delete(target) is True
    assert store.get(target) is None


def test_non_ascii_and_maximum_size(live: tuple[WinCredStore, branding.Identity]) -> None:
    store, ident = live
    store.set(ident.cred_backup_passphrase, "pässwörd ☃ not real")
    assert store.get(ident.cred_backup_passphrase) == "pässwörd ☃ not real"
    biggest = "k" * (CREDENTIAL_MAX_BYTES // 2)
    store.set(ident.cred_db_key, biggest)
    assert store.get(ident.cred_db_key) == biggest


def test_blob_is_utf16_as_credhelper_writes_it(
    live: tuple[WinCredStore, branding.Identity],
) -> None:
    import win32cred

    store, ident = live
    store.set(ident.cred_client_id, "fake-client-not-real")
    raw = win32cred.CredRead(ident.cred_client_id, win32cred.CRED_TYPE_GENERIC, 0)
    assert raw["Type"] == win32cred.CRED_TYPE_GENERIC
    assert raw["Persist"] == win32cred.CRED_PERSIST_LOCAL_MACHINE
    assert bytes(raw["CredentialBlob"]) == "fake-client-not-real".encode("utf-16-le")
