# SPDX-License-Identifier: Apache-2.0
"""Frozen contracts between lanes (plan: Parallel execution, contracts session).

Only the coordinator changes these files, and every change bumps CONTRACT_VERSION
and gets a changelog line. Lane agents that need a change stop and describe it.
"""

from __future__ import annotations

from typing import Final

CONTRACT_VERSION: Final = 6
# v2: Command.ROTATE_KEY, cipher.DatabaseBusy.
# v3: Commands REBUILD and IMPORT_UPSTREAM, BankProgress.retry_in_s, record_failure
#     call details, SyncEngine run ownership.
# v4: Commands REGISTER_TASK, UNREGISTER_TASK and UNINSTALL_CLEANUP (installer).
# v5: Command PURGE_ACCOUNT; BackupService.restore(drop_newer_connections=).
# v6: ProviderError is no longer frozen (it survived no context manager).

# Files under the freeze (paths relative to src/tallyport). tests/contracts checks them.
FROZEN_FILES: Final = (
    "branding.py",
    "money.py",
    "contracts/__init__.py",
    "contracts/platform.py",
    "contracts/products.py",
    "contracts/provider.py",
    "contracts/services.py",
    "contracts/settings.py",
    "contracts/storage.py",
    "contracts/worker.py",
    "storage/cipher.py",
    "storage/migrations/__init__.py",
    "storage/migrations/schema_dsl.py",
    "storage/migrations/m0001_initial.py",
    "providers/hosted.py",
)
