# SPDX-License-Identifier: Apache-2.0
"""Which Plaid environment the worker's provider uses (docs/architecture.md, v4).

The installer's keys page stores a Sandbox or a Production secret. While
`plaid.environment` is at its registry default, the environment whose secret exists
is used when exactly one does; with both (or neither) stored, the setting decides
(default Sandbox) until the user changes it in Options. Nothing else ever switches
to Production. Wiring calls `resolve_environment` when it builds the provider.
"""

from __future__ import annotations

from tallyport.branding import Identity
from tallyport.contracts.platform import SecretStore
from tallyport.contracts.provider import Environment
from tallyport.contracts.settings import BY_KEY, SettingsStore

SETTING_KEY = "plaid.environment"


def choose_environment(setting: str, *, has_sandbox: bool, has_production: bool) -> Environment:
    """The rule itself, without any store. An unknown setting value is refused."""
    chosen = Environment(setting)  # ValueError for anything but sandbox/production
    if setting == BY_KEY[SETTING_KEY].default and has_sandbox != has_production:
        return Environment.PRODUCTION if has_production else Environment.SANDBOX
    return chosen


def resolve_environment(
    settings: SettingsStore, store: SecretStore, identity: Identity
) -> Environment:
    """Reads the setting and checks which secrets exist (never reads them into logs).
    SecretUnavailable from the store propagates: the recovery screen handles it."""
    return choose_environment(
        str(settings.get(SETTING_KEY)),
        has_sandbox=store.get(identity.cred_secret(Environment.SANDBOX.value)) is not None,
        has_production=store.get(identity.cred_secret(Environment.PRODUCTION.value)) is not None,
    )
