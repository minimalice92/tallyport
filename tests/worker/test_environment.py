# SPDX-License-Identifier: Apache-2.0
"""The Plaid environment rule (docs/architecture.md, contract v4)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from tallyport import branding
from tallyport.contracts.platform import SecretUnavailable
from tallyport.contracts.provider import Environment
from tallyport.contracts.settings import BY_KEY, Group
from tallyport.testing.fakes import MemorySecretStore
from tallyport.worker.environment import choose_environment, resolve_environment

IDENT = branding.Identity(app_id="acme", display_name="Acme")
SB, PROD = IDENT.cred_secret("sandbox"), IDENT.cred_secret("production")


class Settings:
    def __init__(self, values: Mapping[str, Any] | None = None) -> None:
        self.values = dict(values or {})

    def get(self, key: str) -> Any:
        return self.values.get(key, BY_KEY[key].default)

    def set(self, key: str, value: Any) -> None:
        self.values[key] = value

    def restore_defaults(self, group: Group | None = None) -> None:
        self.values.clear()

    def export(self) -> dict[str, Any]:
        return dict(self.values)

    def import_(self, values: Mapping[str, Any]) -> list[str]:
        return []


@pytest.mark.parametrize(
    ("setting", "sandbox", "production", "expected"),
    [
        ("sandbox", True, False, "sandbox"),
        ("sandbox", False, True, "production"),  # default + only a Production secret
        ("sandbox", True, True, "sandbox"),  # both: the setting
        ("sandbox", False, False, "sandbox"),
        ("production", True, False, "production"),  # changed in Options: the setting
        ("production", True, True, "production"),
    ],
)
def test_rule(setting: str, sandbox: bool, production: bool, expected: str) -> None:
    assert choose_environment(setting, has_sandbox=sandbox, has_production=production) == (
        Environment(expected)
    )


def test_unknown_setting_is_refused() -> None:
    with pytest.raises(ValueError):
        choose_environment("development", has_sandbox=True, has_production=False)


def test_resolve_reads_which_secrets_exist() -> None:
    assert resolve_environment(Settings(), MemorySecretStore({PROD: "x"}), IDENT) is (
        Environment.PRODUCTION
    )
    both = MemorySecretStore({SB: "x", PROD: "y"})
    assert resolve_environment(Settings(), both, IDENT) is Environment.SANDBOX
    assert resolve_environment(Settings({"plaid.environment": "production"}), both, IDENT) is (
        Environment.PRODUCTION
    )
    with pytest.raises(SecretUnavailable):
        resolve_environment(Settings(), MemorySecretStore(unavailable=True), IDENT)
