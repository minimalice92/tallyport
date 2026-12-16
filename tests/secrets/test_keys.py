# SPDX-License-Identifier: Apache-2.0
"""Named secrets over a SecretStore (in-memory fake)."""

from __future__ import annotations

import pytest

from tallyport.branding import Identity
from tallyport.contracts.platform import SecretUnavailable
from tallyport.contracts.provider import Environment
from tallyport.secrets import keys
from tallyport.secrets.__main__ import main
from tallyport.testing.fakes import MemorySecretStore

IDENT = Identity(app_id="keytest", display_name="Key Test")
ENV = {keys.ENV_CLIENT_ID: "fake-client-not-real", keys.ENV_SECRET: "test-secret-not-real"}


def test_plaid_keys_round_trip_and_hide_in_repr() -> None:
    store = MemorySecretStore()
    assert keys.load_plaid_keys(store, Environment.SANDBOX, IDENT) is None
    keys.save_plaid_keys(
        store, Environment.SANDBOX, " fake-client-not-real ", "s-not-real\n", IDENT
    )
    assert store.values == {
        "keytest/client-id": "fake-client-not-real",
        "keytest/secret/sandbox": "s-not-real",
    }
    got = keys.load_plaid_keys(store, Environment.SANDBOX, IDENT)
    assert got is not None and got.secret == "s-not-real"
    assert "not-real" not in repr(got)
    assert keys.load_plaid_keys(store, Environment.PRODUCTION, IDENT) is None


def test_save_plaid_keys_needs_both() -> None:
    with pytest.raises(ValueError):
        keys.save_plaid_keys(MemorySecretStore(), Environment.SANDBOX, "id", "  ", IDENT)


def test_delete_plaid_keys_counts_what_existed() -> None:
    store = MemorySecretStore()
    keys.save_plaid_keys(store, Environment.SANDBOX, "id-not-real", "s-not-real", IDENT)
    assert keys.delete_plaid_keys(store, IDENT) == 2
    assert store.values == {}


def test_import_env_keys_is_sandbox_only_and_idempotent() -> None:
    store = MemorySecretStore()
    assert keys.import_env_keys(store, {}, IDENT) is False
    assert keys.import_env_keys(store, ENV, IDENT) is True
    assert set(store.values) == {"keytest/client-id", "keytest/secret/sandbox"}
    assert keys.import_env_keys(store, ENV, IDENT) is False  # already stored
    other = dict(ENV, **{keys.ENV_SECRET: "test-secret-2-not-real"})
    assert keys.import_env_keys(store, other, IDENT, overwrite=True) is True
    assert store.values["keytest/secret/sandbox"] == "test-secret-2-not-real"


def test_import_env_keys_reads_os_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(keys.ENV_CLIENT_ID, raising=False)
    monkeypatch.delenv(keys.ENV_SECRET, raising=False)
    assert keys.import_env_keys(MemorySecretStore(), identity=IDENT) is False


def test_access_tokens() -> None:
    store = MemorySecretStore()
    keys.save_access_token(store, "item-1", "access-sandbox-not-real", IDENT)
    assert store.values == {"keytest/item/item-1": "access-sandbox-not-real"}
    assert keys.load_access_token(store, "item-1", IDENT) == "access-sandbox-not-real"
    assert keys.delete_access_token(store, "item-1", IDENT) is True
    assert keys.load_access_token(store, "item-1", IDENT) is None


def test_backup_passphrase() -> None:
    store = MemorySecretStore()
    for short in ("", "x" * (keys.MIN_BACKUP_PASSPHRASE_LENGTH - 1)):
        with pytest.raises(ValueError) as info:
            keys.save_backup_passphrase(store, short, IDENT)
        assert str(keys.MIN_BACKUP_PASSPHRASE_LENGTH) in str(info.value)
    assert store.values == {}
    keys.save_backup_passphrase(store, "passphrase not real", IDENT)
    assert keys.load_backup_passphrase(store, IDENT) == "passphrase not real"


def test_unavailable_store_propagates() -> None:
    with pytest.raises(SecretUnavailable):
        keys.load_plaid_keys(MemorySecretStore(unavailable=True), Environment.SANDBOX, IDENT)


def test_default_identity_is_the_real_app_id() -> None:
    store = MemorySecretStore()
    keys.save_access_token(store, "item-1", "access-sandbox-not-real")
    from tallyport.branding import identity

    assert list(store.values) == [identity().cred_item("item-1")]


def test_cli_import_and_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = MemorySecretStore()
    monkeypatch.setenv(keys.ENV_CLIENT_ID, "fake-client-not-real")
    monkeypatch.setenv(keys.ENV_SECRET, "test-secret-not-real")
    assert main(["import-env-keys"], store) == 0
    assert main(["import-env-keys"], store) == 1
    assert main(["status"], store) == 0
    out = capsys.readouterr().out
    assert "not-real" not in out
    assert "/client-id: present" in out and "/db-key: absent" in out
    assert main(["status"], MemorySecretStore(unavailable=True)) == 0
    assert "unreadable" in capsys.readouterr().out


def test_typed_secrets_are_registered_with_the_scrubber() -> None:
    from tallyport.secrets.scrubber import REDACTED, scrub

    keys.note_typed_secret("typed passphrase 0001 not real")
    assert scrub("x typed passphrase 0001 not real y") == f"x {REDACTED} y"
    with pytest.raises(ValueError):  # even a rejected passphrase is registered first
        keys.save_backup_passphrase(MemorySecretStore(), "short 0002", IDENT)
    assert "short 0002" not in scrub("short 0002")
    keys.save_plaid_keys(
        MemorySecretStore(), Environment.SANDBOX, " typed-client-0003 ", "typed-secret-0003", IDENT
    )
    assert "typed-client-0003" not in scrub("typed-client-0003 typed-secret-0003")
    assert "typed-secret-0003" not in scrub("typed-client-0003 typed-secret-0003")
