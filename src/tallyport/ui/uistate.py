# SPDX-License-Identifier: Apache-2.0
"""The tray's own small state file (`ui-state.json` in the data folder): whether the
first-run wizard finished and what has already been notified, so a restart doesn't
repeat a toast. It holds no secrets, amounts or account numbers: only flags, notice
IDs, connection IDs, health words and dates."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)
FILE_NAME = "ui-state.json"


@dataclass
class UiState:
    wizard_done: bool = False
    seeded: bool = False  # first look taken: old notices are not toasted
    last_notice_id: int = 0
    health: dict[str, str] = field(default_factory=dict)  # connection_id -> last told
    consent_told: dict[str, int] = field(default_factory=dict)  # id -> days threshold
    last_summary: str = ""  # ISO UTC of the last weekly summary
    update_told: str = ""  # the release version already notified


class UiStateFile:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> UiState:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return UiState()
        except (OSError, ValueError) as ex:
            log.warning("ui state unreadable, starting fresh: %s", type(ex).__name__)
            return UiState()
        if not isinstance(raw, dict):
            return UiState()
        state = UiState()
        for name, default in asdict(UiState()).items():
            value = raw.get(name, default)
            if isinstance(value, type(default)):
                setattr(state, name, value)
        return state

    def save(self, state: UiState) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(state), indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as ex:
            log.warning("could not save ui state: %s", type(ex).__name__)
