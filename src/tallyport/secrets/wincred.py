# SPDX-License-Identifier: Apache-2.0
"""Windows Credential Manager store (contracts.platform.SecretStore), rule 14.

The only module that calls the Windows credential API. It uses pywin32's win32cred
directly (plan: Storage and secrets) so target names are exact and shared with the
installer's credhelper.dll:

- Type CRED_TYPE_GENERIC, Persist CRED_PERSIST_LOCAL_MACHINE.
- TargetName: one of the branding.Identity cred_* names, `<app-id>/...`.
- CredentialBlob: the value as UTF-16-LE bytes with no terminator, which is what
  CredWriteW stores for a wide string of `wcslen(s) * 2` bytes. At most
  CREDENTIAL_MAX_BYTES (2560) bytes, so 1280 UTF-16 code units.

Safety:

- The store refuses any target outside its own `<app-id>/` namespace, so no code
  path can read, overwrite or delete another program's credentials.
- Every value read or written is registered with the log scrubber first.
- No exception message, log line or repr contains a value; errors name the target
  and the Windows error number only.
"""

from __future__ import annotations

import importlib
import logging
from typing import Any, Final, Protocol

from tallyport import branding
from tallyport.contracts.platform import CREDENTIAL_MAX_BYTES, SecretUnavailable
from tallyport.secrets.scrubber import Scrubber, default_scrubber

ERROR_NOT_FOUND: Final = 1168  # winerror.ERROR_NOT_FOUND
CRED_TYPE_GENERIC: Final = 1
CRED_PERSIST_LOCAL_MACHINE: Final = 2
BLOB_ENCODING: Final = "utf-16-le"

log = logging.getLogger(__name__)


class SecretWriteError(OSError):
    """Credential Manager refused to store or delete a credential. The message names
    the target and the Windows error number, never the value."""


class CredApi(Protocol):
    """The three credential calls, as bytes. `read` returns None when the credential
    does not exist and raises SecretUnavailable when it exists but can't be read."""

    def read(self, target: str) -> bytes | None: ...
    def write(self, target: str, blob: bytes) -> None: ...
    def delete(self, target: str) -> bool: ...


class Win32CredApi:
    """CredApi over pywin32. The modules are loaded on first use, and tests pass
    stand-ins instead of touching the real Credential Manager."""

    def __init__(self, win32cred: Any = None, error_type: type[BaseException] | None = None):
        self._win32cred = win32cred
        self._error_type = error_type

    def _modules(self) -> tuple[Any, type[BaseException]]:
        if self._win32cred is None:
            self._win32cred = importlib.import_module("win32cred")
        if self._error_type is None:
            self._error_type = importlib.import_module("pywintypes").error
        assert self._error_type is not None
        return self._win32cred, self._error_type

    @staticmethod
    def _winerror(ex: BaseException) -> int:
        code = getattr(ex, "winerror", None)
        if code is None and ex.args and isinstance(ex.args[0], int):
            code = ex.args[0]
        return int(code) if code is not None else -1

    def read(self, target: str) -> bytes | None:
        cred, error = self._modules()
        try:
            found = cred.CredRead(target, CRED_TYPE_GENERIC, 0)
        except error as ex:
            code = self._winerror(ex)
            if code == ERROR_NOT_FOUND:
                return None
            raise SecretUnavailable(
                f"Credential Manager could not read {target} (Windows error {code})"
            ) from None
        blob = found.get("CredentialBlob")
        if blob is None:
            return b""
        if isinstance(blob, str):  # defensive: some pywin32 builds hand back text
            return blob.encode(BLOB_ENCODING)
        return bytes(blob)

    def write(self, target: str, blob: bytes) -> None:
        cred, error = self._modules()
        # pywin32's CredWrite takes the blob as text and stores it as UTF-16-LE (it
        # rejects bytes with a TypeError); CredRead hands back those bytes. So pass the
        # text form of our UTF-16-LE blob: the stored bytes are exactly `blob`, the same
        # as the installer's credhelper.dll writes.
        text = blob.decode(BLOB_ENCODING)
        try:
            cred.CredWrite(
                {
                    "Type": CRED_TYPE_GENERIC,
                    "TargetName": target,
                    "CredentialBlob": text,
                    "Persist": CRED_PERSIST_LOCAL_MACHINE,
                },
                0,
            )
        except error as ex:
            raise SecretWriteError(
                f"Credential Manager could not store {target} (Windows error {self._winerror(ex)})"
            ) from None

    def delete(self, target: str) -> bool:
        cred, error = self._modules()
        try:
            cred.CredDelete(target, CRED_TYPE_GENERIC, 0)
        except error as ex:
            code = self._winerror(ex)
            if code == ERROR_NOT_FOUND:
                return False
            raise SecretWriteError(
                f"Credential Manager could not delete {target} (Windows error {code})"
            ) from None
        return True


def encode_value(value: str) -> bytes:
    """A secret as the credential blob. ValueError (without the value) if it can't be
    stored: empty, not text, or larger than a credential holds."""
    if not isinstance(value, str) or not value:
        raise ValueError("a secret must be a non-empty string")
    blob = value.encode(BLOB_ENCODING)
    if len(blob) > CREDENTIAL_MAX_BYTES:
        raise ValueError(
            f"a secret may be at most {CREDENTIAL_MAX_BYTES} bytes as UTF-16 "
            f"(this one is {len(blob)})"
        )
    return blob


def decode_value(target: str, blob: bytes) -> str:
    if len(blob) % 2:
        raise SecretUnavailable(f"{target} holds data that is not a UTF-16 string")
    try:
        return blob.decode(BLOB_ENCODING)
    except UnicodeDecodeError:
        raise SecretUnavailable(f"{target} holds data that is not a UTF-16 string") from None


class WinCredStore:
    """SecretStore over Windows Credential Manager, confined to one app ID's targets."""

    def __init__(
        self,
        identity: branding.Identity | None = None,
        *,
        api: CredApi | None = None,
        scrubber: Scrubber | None = None,
    ) -> None:
        self.identity = identity or branding.identity()
        self._prefix = f"{self.identity.app_id}/"
        self._api: CredApi = api or Win32CredApi()
        self._scrubber = scrubber or default_scrubber()

    def __repr__(self) -> str:
        return f"WinCredStore(namespace={self._prefix!r})"

    def _check_target(self, target: str) -> None:
        if (
            not isinstance(target, str)
            or not target.startswith(self._prefix)
            or len(target) == len(self._prefix)
        ):
            # The target is not echoed: a caller passing a value by mistake must not
            # see it in an exception message or a log.
            raise ValueError("target outside this app's credential namespace")

    def get(self, target: str) -> str | None:
        self._check_target(target)
        blob = self._api.read(target)
        if blob is None:
            return None
        if not blob:
            raise SecretUnavailable(f"{target} is empty")
        value = decode_value(target, blob)
        self._scrubber.register(value)
        return value

    def set(self, target: str, value: str) -> None:
        self._check_target(target)
        blob = encode_value(value)
        self._scrubber.register(value)
        self._api.write(target, blob)
        log.info("stored credential %s", target)

    def delete(self, target: str) -> bool:
        self._check_target(target)
        removed = self._api.delete(target)
        if removed:
            log.info("deleted credential %s", target)
        return removed
