# SPDX-License-Identifier: Apache-2.0
"""Named secrets on top of any SecretStore: the Plaid keys, access tokens and the
backup passphrase, at the target names branding.Identity defines.

Plaid keys live in Credential Manager from M2 on. `import_env_keys` moves the
development Sandbox keys from the PLAID_CLIENT_ID / PLAID_SECRET environment
variables into the store once; Production keys are never read from the environment
(the owner enters them in the installer or the wizard, M9).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

from tallyport import branding
from tallyport.contracts.platform import SecretStore
from tallyport.contracts.provider import Environment

ENV_CLIENT_ID: Final = "PLAID_CLIENT_ID"
ENV_SECRET: Final = "PLAID_SECRET"  # noqa: S105 (a variable name, not a secret)


@dataclass(frozen=True)
class PlaidKeys:
    """The Direct provider's credentials. Never printed: repr hides both values."""

    environment: Environment
    client_id: str = field(repr=False)
    secret: str = field(repr=False)


def _ident(identity: branding.Identity | None) -> branding.Identity:
    return identity or branding.identity()


def load_plaid_keys(
    store: SecretStore, environment: Environment, identity: branding.Identity | None = None
) -> PlaidKeys | None:
    """Both keys for `environment`, or None if either is missing (the wizard asks).
    SecretUnavailable propagates: it leads to the recovery screen (F31)."""
    ident = _ident(identity)
    client_id = store.get(ident.cred_client_id)
    secret = store.get(ident.cred_secret(environment.value))
    if not client_id or not secret:
        return None
    return PlaidKeys(environment, client_id, secret)


def save_plaid_keys(
    store: SecretStore,
    environment: Environment,
    client_id: str,
    secret: str,
    identity: branding.Identity | None = None,
) -> None:
    """Store the keys as typed (surrounding spaces from a paste removed)."""
    ident = _ident(identity)
    client_id, secret = client_id.strip(), secret.strip()
    if not client_id or not secret:
        raise ValueError("both the Plaid client ID and the secret are needed")
    store.set(ident.cred_client_id, client_id)
    store.set(ident.cred_secret(environment.value), secret)


def delete_plaid_keys(store: SecretStore, identity: branding.Identity | None = None) -> int:
    """Remove the client ID and every environment's secret. Returns how many existed."""
    ident = _ident(identity)
    targets = [ident.cred_client_id] + [ident.cred_secret(e.value) for e in Environment]
    return sum(store.delete(t) for t in targets)


def import_env_keys(
    store: SecretStore,
    environ: Mapping[str, str] | None = None,
    identity: branding.Identity | None = None,
    *,
    overwrite: bool = False,
) -> bool:
    """Copy the Sandbox keys from the environment into the store (development).
    Returns True if it stored them; False if they are absent or already stored."""
    env = os.environ if environ is None else environ
    client_id, secret = env.get(ENV_CLIENT_ID, ""), env.get(ENV_SECRET, "")
    if not client_id.strip() or not secret.strip():
        return False
    if not overwrite and load_plaid_keys(store, Environment.SANDBOX, identity) is not None:
        return False
    save_plaid_keys(store, Environment.SANDBOX, client_id, secret, identity)
    return True


# --- Access tokens: one credential per bank connection --------------------------------


def save_access_token(
    store: SecretStore, item_id: str, access_token: str, identity: branding.Identity | None = None
) -> None:
    """Rule 17: called the moment a public token is exchanged, before anything else."""
    store.set(_ident(identity).cred_item(item_id), access_token)


def load_access_token(
    store: SecretStore, item_id: str, identity: branding.Identity | None = None
) -> str | None:
    return store.get(_ident(identity).cred_item(item_id))


def delete_access_token(
    store: SecretStore, item_id: str, identity: branding.Identity | None = None
) -> bool:
    return store.delete(_ident(identity).cred_item(item_id))


# --- Backup passphrase ------------------------------------------------------------------


def save_backup_passphrase(
    store: SecretStore, passphrase: str, identity: branding.Identity | None = None
) -> None:
    if not passphrase:
        raise ValueError("the backup passphrase can't be empty")
    store.set(_ident(identity).cred_backup_passphrase, passphrase)


def load_backup_passphrase(
    store: SecretStore, identity: branding.Identity | None = None
) -> str | None:
    return store.get(_ident(identity).cred_backup_passphrase)
