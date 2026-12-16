# SPDX-License-Identifier: Apache-2.0
"""The database key: a random 256-bit key kept only in the secret store (rule 4, D7).

It is stored under `Identity.cred_db_key` as 64 lower-case hex characters, the
format every reader of that credential (the app, backups, the recovery screen)
agrees on. The key never appears in a message, a log line or an exception.
"""

from __future__ import annotations

import re
import secrets
from typing import Final

from tallyport.branding import Identity, identity
from tallyport.contracts.platform import SecretStore
from tallyport.storage.cipher import KEY_BYTES

KEY_TEXT_RE: Final = re.compile(r"[0-9a-f]{64}")


class KeyMissing(Exception):
    """No database key is stored, but a database exists: the recovery screen (F31)
    restores it from a backup. Never solved by making a new key."""


class KeyRotationInProgress(KeyMissing):
    """The stored value is a key rotation in progress (`rotating:<new>:<old>`, written by
    tallyport.secrets.dbkey). Open the database through that module, which tries both
    keys and settles the rotation. The message never holds the value."""


ROTATING_PREFIX: Final = "rotating:"


class KeyInvalid(Exception):
    """A stored key is not 64 hex characters. The message never holds the value."""


def new_key() -> bytes:
    return secrets.token_bytes(KEY_BYTES)


def encode_key(key: bytes) -> str:
    if len(key) != KEY_BYTES:
        raise ValueError("database key must be 32 bytes")
    return key.hex()


def decode_key(text: str) -> bytes:
    value = text.strip().lower()
    if value.startswith(ROTATING_PREFIX):
        raise KeyRotationInProgress("database key rotation in progress: open via secrets.dbkey")
    if not KEY_TEXT_RE.fullmatch(value):
        raise KeyInvalid("the stored database key is not 64 hex characters")
    return bytes.fromhex(value)


def load_key(store: SecretStore, ident: Identity | None = None) -> bytes | None:
    """The stored key, or None if none is stored. SecretUnavailable propagates."""
    text = store.get((ident or identity()).cred_db_key)
    return None if text is None else decode_key(text)


def create_key(store: SecretStore, ident: Identity | None = None) -> bytes:
    """Make and store a new key. Refuses if one is already stored, so an existing
    database can never be orphaned by a second key."""
    target = (ident or identity()).cred_db_key
    if store.get(target) is not None:
        raise FileExistsError("a database key is already stored")
    key = new_key()
    store.set(target, encode_key(key))
    return key
