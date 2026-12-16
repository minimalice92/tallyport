# SPDX-License-Identifier: Apache-2.0
"""Forms that take secrets: Plaid keys, the backup passphrase and Restore (F29, F31).

Every value is handed to `KeyService.note_typed_secret` as soon as it is typed, so
the log scrubber knows it before it is checked, stored or used (lane B). Values
never reach a log, a message or a file; they go only to Credential Manager through
the key service, or to the backup service for a restore.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from tallyport.contracts.platform import SecretUnavailable
from tallyport.contracts.services import BackupInfo, BackupService
from tallyport.contracts.settings import SettingsStore
from tallyport.ui.errors import UserMessage
from tallyport.ui.glossary import t
from tallyport.ui.services import KeyService

log = logging.getLogger(__name__)

ENVIRONMENTS = ("sandbox", "production")


def typed(keys: KeyService | None, value: str) -> None:
    """Call from every input handler of a secret field."""
    if keys is not None and value:
        keys.note_typed_secret(value)


@dataclass
class PlaidKeysForm:
    client_id: str = ""
    secret: str = ""
    environment: str = "sandbox"

    def problems(self) -> list[str]:
        out = []
        if not self.client_id.strip():
            out.append(t("keys.need_client_id"))
        if not self.secret.strip():
            out.append(t("keys.need_secret"))
        if self.environment not in ENVIRONMENTS:
            out.append(t("keys.bad_environment"))
        return out

    def save(self, keys: KeyService, settings: SettingsStore | None) -> UserMessage | None:
        """Store the keys; None on success, else what to tell the user."""
        typed(keys, self.client_id.strip())
        typed(keys, self.secret.strip())
        if self.problems():
            return UserMessage(self.problems()[0], "", is_error=False)
        try:
            keys.save_plaid_keys(self.environment, self.client_id.strip(), self.secret.strip())
        except (SecretUnavailable, OSError, ValueError) as ex:
            log.error("could not store the Plaid keys: %s", type(ex).__name__)
            return UserMessage(t("keys.save_failed"), "", "KEYS_SAVE")
        if settings is not None:
            settings.set("plaid.environment", self.environment)
        return None


@dataclass
class PassphraseForm:
    passphrase: str = ""
    confirm: str = ""
    min_length: int = 12

    def problems(self) -> list[str]:
        out = []
        if len(self.passphrase) < self.min_length:
            out.append(t("passphrase.too_short", n=self.min_length))
        if self.passphrase != self.confirm:
            out.append(t("passphrase.mismatch"))
        return out

    def save(self, keys: KeyService) -> UserMessage | None:
        typed(keys, self.passphrase)
        typed(keys, self.confirm)
        if self.problems():
            return UserMessage(self.problems()[0], "", is_error=False)
        try:
            keys.save_backup_passphrase(self.passphrase)
        except (SecretUnavailable, OSError, ValueError) as ex:
            log.error("could not store the backup passphrase: %s", type(ex).__name__)
            return UserMessage(t("passphrase.save_failed"), "", "PASSPHRASE_SAVE")
        return None


@dataclass
class RestoreForm:
    path: str = ""
    passphrase: str = ""

    def problems(self) -> list[str]:
        out = []
        if not self.path or not Path(self.path).is_file():
            out.append(t("restore.need_file"))
        if not self.passphrase:
            out.append(t("restore.need_passphrase"))
        return out

    def restore(
        self, backup: BackupService | None, keys: KeyService | None
    ) -> tuple[BackupInfo | None, UserMessage | None]:
        typed(keys, self.passphrase)
        if backup is None:
            return None, UserMessage(t("backup.unavailable"), "", "NO_BACKUP")
        if self.problems():
            return None, UserMessage(self.problems()[0], "", is_error=False)
        try:
            info = backup.restore(Path(self.path), self.passphrase)
        except Exception as ex:  # wrong passphrase, corrupt file, newer format...
            log.error("restore failed: %s", type(ex).__name__)
            return None, UserMessage(t("restore.failed"), "", f"RESTORE_{type(ex).__name__}")
        return info, None
