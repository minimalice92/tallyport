# SPDX-License-Identifier: Apache-2.0
"""Branding: the one place the display name and the stable app ID are written (rule 25).

Every internal identifier (credential targets, mutexes, the AppData folder, the
scheduled task, the notification app ID, the installer AppId) derives from
APP_ID, never from DISPLAY_NAME, so a rename or a branded build changes only
the display fields here. CONTRACT: frozen at the contracts step; changes go
through the coordinator.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Final

APP_ID: Final = "tallyport"  # stable; never changes, even if the display name does
DISPLAY_NAME: Final = "Tallyport"
PUBLISHER: Final = "The Tallyport contributors"
SOURCE_URL: Final = "https://github.com/minimalice92/tallyport"
UPDATE_FEED_URL: Final = "https://api.github.com/repos/minimalice92/tallyport/releases/latest"
NOT_AFFILIATED: Final = "Not affiliated with or endorsed by Plaid Inc."
LICENSE_ID: Final = "Apache-2.0"

# Plaid Link shows "This Application" for client names over 30 characters.
LINK_CLIENT_NAME_MAX: Final = 30

ASSETS_ICONS: Final = Path("assets") / "icons"
ICON_APP: Final = "tallyport.ico"
ICON_TRAY: Final = {
    "ok": "tray-ok.ico",
    "syncing": "tray-syncing.ico",
    "warning": "tray-warning.ico",
    "error": "tray-error.ico",
}


@dataclass(frozen=True)
class Identity:
    """Identifiers derived from an app ID. Use `identity()` for the real one."""

    app_id: str
    display_name: str

    # --- Windows Credential Manager targets (plan: Storage and secrets) -------------
    @property
    def cred_client_id(self) -> str:
        return f"{self.app_id}/client-id"

    def cred_secret(self, environment: str) -> str:
        if environment not in ("sandbox", "production"):
            raise ValueError(f"unknown Plaid environment: {environment!r}")
        return f"{self.app_id}/secret/{environment}"

    def cred_item(self, item_id: str) -> str:
        if not item_id or "/" in item_id:
            raise ValueError("item_id must be non-empty and contain no '/'")
        return f"{self.app_id}/item/{item_id}"

    @property
    def cred_db_key(self) -> str:
        return f"{self.app_id}/db-key"

    @property
    def cred_backup_passphrase(self) -> str:
        return f"{self.app_id}/backup-passphrase"

    @property
    def cred_hosted_prefix(self) -> str:
        """Namespace reserved for a future Hosted provider."""
        return f"{self.app_id}/hosted/"

    @property
    def cred_mcp_token(self) -> str:
        return f"{self.app_id}/mcp-http-token"

    # --- Processes, files and Windows objects -------------------------------------
    @property
    def mutex_app(self) -> str:
        """Tray single instance; matched by Inno Setup's AppMutex."""
        return f"{self.app_id}-app"

    @property
    def mutex_sync(self) -> str:
        """Held by the worker for the whole of a sync run."""
        return f"Local\\{self.app_id}-sync"

    @property
    def task_name(self) -> str:
        return f"{self.app_id}-sync"

    @property
    def app_user_model_id(self) -> str:
        """Notification AppUserModelID, carried by the Start menu shortcut."""
        return f"{self.app_id}.tray"

    @property
    def installer_app_id(self) -> str:
        """Inno Setup AppId: a GUID fixed by the app ID alone."""
        return "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, f"urn:app:{self.app_id}")).upper() + "}"

    @property
    def exe_tray(self) -> str:
        return f"{self.app_id}.exe"

    @property
    def exe_worker(self) -> str:
        return f"{self.app_id}-worker.exe"

    @property
    def exe_cli(self) -> str:
        return f"{self.app_id}-cli.exe"

    @property
    def link_client_name(self) -> str:
        return self.display_name[:LINK_CLIENT_NAME_MAX]

    def data_dir(self, local_appdata: str | None = None) -> Path:
        """Per-user data folder: %LOCALAPPDATA%\\<app-id> (F26)."""
        base = (
            local_appdata
            or os.environ.get("LOCALAPPDATA")
            or str(Path.home() / "AppData" / "Local")
        )
        return Path(base) / self.app_id

    def database_path(self, local_appdata: str | None = None) -> Path:
        return self.data_dir(local_appdata) / f"{self.app_id}.sqlcipher"

    def progress_path(self, local_appdata: str | None = None) -> Path:
        return self.data_dir(local_appdata) / "progress.json"

    def cancel_path(self, local_appdata: str | None = None) -> Path:
        return self.data_dir(local_appdata) / "cancel.request"

    def log_dir(self, local_appdata: str | None = None) -> Path:
        return self.data_dir(local_appdata) / "logs"


def identity() -> Identity:
    return Identity(app_id=APP_ID, display_name=DISPLAY_NAME)
