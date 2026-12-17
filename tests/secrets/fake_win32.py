# SPDX-License-Identifier: Apache-2.0
"""Stand-ins for pywin32's win32cred and pywintypes.error, behaving like the real
calls (positional TargetName, Type, Flags; error carries winerror). Nothing here
touches the real Credential Manager."""

from __future__ import annotations

from typing import Any


class FakeWinError(Exception):
    def __init__(self, winerror: int, funcname: str, strerror: str) -> None:
        super().__init__(winerror, funcname, strerror)
        self.winerror = winerror
        self.funcname = funcname
        self.strerror = strerror


class FakeWin32Cred:
    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2

    def __init__(self) -> None:
        self.creds: dict[str, dict[str, Any]] = {}
        self.fail_read: dict[str, int] = {}  # target -> winerror
        self.fail_write: int | None = None
        self.fail_delete: int | None = None
        self.calls: list[tuple[str, str]] = []

    def CredRead(self, target: str, type_: int, flags: int = 0) -> dict[str, Any]:
        self.calls.append(("read", target))
        assert type_ == self.CRED_TYPE_GENERIC and flags == 0
        if target in self.fail_read:
            raise FakeWinError(self.fail_read[target], "CredRead", "fake failure")
        if target not in self.creds:
            raise FakeWinError(1168, "CredRead", "Element not found.")
        return dict(self.creds[target])

    def CredWrite(self, cred: dict[str, Any], flags: int = 0) -> None:
        self.calls.append(("write", cred["TargetName"]))
        assert flags == 0
        if self.fail_write is not None:
            raise FakeWinError(self.fail_write, "CredWrite", "fake failure")
        assert cred["Type"] == self.CRED_TYPE_GENERIC
        assert cred["Persist"] == self.CRED_PERSIST_LOCAL_MACHINE
        blob = cred["CredentialBlob"]
        if isinstance(blob, bytes):  # what the real pywin32 does
            raise TypeError("Objects of type 'bytes' can not be converted to Unicode.")
        assert isinstance(blob, str)
        # Windows stores the text as UTF-16-LE, and CredRead returns those bytes.
        self.creds[cred["TargetName"]] = {**cred, "CredentialBlob": blob.encode("utf-16-le")}

    def CredDelete(self, target: str, type_: int, flags: int = 0) -> None:
        self.calls.append(("delete", target))
        if self.fail_delete is not None:
            raise FakeWinError(self.fail_delete, "CredDelete", "fake failure")
        if target not in self.creds:
            raise FakeWinError(1168, "CredDelete", "Element not found.")
        del self.creds[target]
