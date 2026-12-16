# SPDX-License-Identifier: Apache-2.0
"""First-run wizard (F29): Plaid keys if missing, backup passphrase (at least
MIN_BACKUP_PASSPHRASE_LENGTH) and folder, sync times, then the first bank. Steps
already done (keys stored by the installer, passphrase kept) are skipped. Secret
values are handled by secretforms; this module holds only the order and the
non-secret choices."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from tallyport.contracts.settings import SettingsStore
from tallyport.ui import options
from tallyport.ui.glossary import t
from tallyport.ui.services import KeyService
from tallyport.ui.uistate import UiState

log = logging.getLogger(__name__)


class Step(StrEnum):
    WELCOME = "welcome"
    PLAID_KEYS = "plaid_keys"
    PASSPHRASE = "passphrase"  # noqa: S105 (a step name)
    BACKUP = "backup"
    SCHEDULE = "schedule"
    FINISH = "finish"


def environment(settings: SettingsStore) -> str:
    try:
        return str(settings.get("plaid.environment"))
    except Exception:
        return "sandbox"


def needed(state: UiState) -> bool:
    return not state.wizard_done


def steps(keys: KeyService | None, settings: SettingsStore) -> list[Step]:
    out = [Step.WELCOME]
    if keys is not None:
        try:
            if not keys.has_plaid_keys(environment(settings)):
                out.append(Step.PLAID_KEYS)
            if not keys.has_backup_passphrase():
                out.append(Step.PASSPHRASE)
        except Exception:
            log.exception("could not check stored keys")
            out += [Step.PLAID_KEYS, Step.PASSPHRASE]
    out += [Step.BACKUP, Step.SCHEDULE, Step.FINISH]
    return out


def default_backup_folder(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Documents" / t("wizard.backup_folder_name")  # glossary: ok


@dataclass
class Choices:
    backup_folder: str = ""
    backup_schedule: str = "daily"
    times: list[str] = field(default_factory=lambda: ["00:00", "06:00", "12:00", "18:00"])
    add_bank: bool = True

    def problems(self) -> list[str]:
        out = []
        for key, value in (
            ("backup.folder", self.backup_folder),
            ("backup.schedule", self.backup_schedule),
            ("schedule.times", self.times),
        ):
            problem = options.validate(key, value)
            if problem:
                out.append(problem)
        if not self.backup_folder.strip():
            out.append(t("backup.no_folder"))
        return out


def finish(settings: SettingsStore, state: UiState, choices: Choices) -> set[options.Effect]:
    """Store the choices; mark the wizard done. Returns the effects to carry out."""
    folder = Path(choices.backup_folder.strip())
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        log.warning("could not create the backup folder")
    settings.set("backup.folder", str(folder))
    settings.set("backup.schedule", choices.backup_schedule)
    settings.set("schedule.times", list(choices.times))
    state.wizard_done = True
    return {options.Effect.RESCHEDULE}
