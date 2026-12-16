# SPDX-License-Identifier: Apache-2.0
"""Developer commands for the secret store. Never prints a value.

python -m tallyport.secrets import-env-keys [--overwrite]
    Move the Sandbox keys from PLAID_CLIENT_ID / PLAID_SECRET into Credential
    Manager (M2). Exit 0 when stored, 1 when absent or already stored.
python -m tallyport.secrets status
    Say which of the app's fixed credentials exist (present / absent / unreadable).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from tallyport import branding
from tallyport.contracts.platform import SecretStore, SecretUnavailable
from tallyport.secrets.keys import import_env_keys
from tallyport.secrets.wincred import WinCredStore


def _state(store: SecretStore, target: str) -> str:
    try:
        return "present" if store.get(target) is not None else "absent"
    except SecretUnavailable:
        return "unreadable"


def main(argv: Sequence[str] | None = None, store: SecretStore | None = None) -> int:
    parser = argparse.ArgumentParser(prog=f"python -m {__package__}")
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import-env-keys", help="store the Sandbox keys from the environment")
    imp.add_argument("--overwrite", action="store_true", help="replace stored Sandbox keys")
    sub.add_parser("status", help="which fixed credentials exist")
    args = parser.parse_args(argv)

    ident = branding.identity()
    store = store or WinCredStore(ident)
    if args.command == "import-env-keys":
        stored = import_env_keys(store, identity=ident, overwrite=args.overwrite)
        print("stored the Sandbox keys" if stored else "nothing stored (absent or already stored)")
        return 0 if stored else 1
    targets = [
        ident.cred_client_id,
        ident.cred_secret("sandbox"),
        ident.cred_secret("production"),
        ident.cred_db_key,
        ident.cred_backup_passphrase,
    ]
    for target in targets:
        print(f"{target}: {_state(store, target)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
