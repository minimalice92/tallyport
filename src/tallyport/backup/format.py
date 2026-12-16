# SPDX-License-Identifier: Apache-2.0
"""Backup file format (rule 16): one zip per backup, readable by every later release.

Format 1 holds three members:

- ``manifest.json``: plain metadata (format, schema and app version, creation time,
  number of bank connections, the scrypt salt and parameters, and the SHA-256 of
  each other member). It holds no secret, no item_id and no bank data, so a backup
  can be listed and checked for corruption without the passphrase.
- ``database.db``: the whole database, exported by SQLCipher with a raw key derived
  from the backup passphrase.
- ``tokens.db``: a small SQLCipher database, under a second derived key, holding
  each bank connection's access token and an authenticated copy of the manifest
  fields plus the database member's hash. SQLCipher's per-page HMAC means a wrong
  passphrase or any tampering fails to open, and the copy binds the plain manifest
  and the database member to this backup.

Keys: scrypt (hashlib, standard library) turns the passphrase into 64 bytes, split
into the database key and the token key. The parameters are recorded per backup,
so a later release can raise them and still read older backups.

Adding a format: bump contracts.services.BACKUP_FORMAT_VERSION (coordinator), add
a reader for the new version, keep every older reader, and check in a synthetic
backup of the new format under tests/backup/data.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from tallyport.branding import Identity

MANIFEST: Final = "manifest.json"
DATABASE: Final = "database.db"
TOKENS: Final = "tokens.db"
MEMBERS: Final = (DATABASE, TOKENS)  # what this release writes (format 1)
KDF_NAME: Final = "scrypt"
SALT_BYTES: Final = 16
KEY_BYTES: Final = 32

# Bounds accepted from a manifest, so a crafted file can't make restore allocate
# or compute without limit before anything else is checked. The default
# (2^17, 8, 1: 128 MiB) sits inside them. Raising any bound needs a new format
# version, so an older release refuses such a backup cleanly as too new.
MIN_LOG2_N: Final = 10
MAX_LOG2_N: Final = 18
MAX_R: Final = 16
MAX_P: Final = 4
MAX_KDF_MEMORY: Final = 256 * 1024 * 1024  # 128 * r * N bytes

# Size limits checked from the zip directory before anything is read or extracted.
MAX_MANIFEST_BYTES: Final = 64 * 1024
MAX_TOKENS_BYTES: Final = 64 * 1024 * 1024
MAX_DATABASE_BYTES: Final = 64 * 1024 * 1024 * 1024
MAX_COUNT: Final = 1_000_000  # schema version, item count: sane upper bound

_STAMP_FORMAT: Final = "%Y%m%dT%H%M%SZ"

# Schema of tokens.db, a private container inside each backup file. It is not the
# app's database, so it is not a migration; it changes only with a new format.
TOKEN_STORE_SCHEMA: Final = (
    "CREATE TABLE tokens (item_id TEXT PRIMARY KEY, access_token TEXT NOT NULL)",
    "CREATE TABLE meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)",
)


class BackupError(Exception):
    """Base class. Messages never contain a passphrase, key or token."""


class BackupCorrupt(BackupError):
    """The file is not a readable backup, or a member does not match its hash."""


class BackupTooNew(BackupError):
    """Written by a newer release (format or schema): update the app first."""


class WrongPassphrase(BackupError):
    """The passphrase does not open this backup (or the backup was tampered with)."""


class PassphraseMissing(BackupError):
    """No backup passphrase is stored, so a backup can't run unattended."""


@dataclass(frozen=True)
class KdfParams:
    log2_n: int = 17
    r: int = 8
    p: int = 1
    salt: bytes = b""

    def check(self) -> None:
        if not (MIN_LOG2_N <= self.log2_n <= MAX_LOG2_N):
            raise BackupCorrupt("backup key parameters are out of range")
        if not (1 <= self.r <= MAX_R and 1 <= self.p <= MAX_P):
            raise BackupCorrupt("backup key parameters are out of range")
        if 128 * self.r * (1 << self.log2_n) > MAX_KDF_MEMORY:
            raise BackupCorrupt("backup key parameters are out of range")
        if len(self.salt) != SALT_BYTES:
            raise BackupCorrupt("backup salt has the wrong length")

    def to_json(self) -> dict[str, Any]:
        return {
            "name": KDF_NAME,
            "log2_n": self.log2_n,
            "r": self.r,
            "p": self.p,
            "salt": self.salt.hex(),
        }

    @classmethod
    def from_json(cls, data: Any) -> KdfParams:
        if not isinstance(data, dict) or data.get("name") != KDF_NAME:
            raise BackupCorrupt("unknown backup key derivation")
        try:
            params = cls(
                log2_n=_int(data["log2_n"], MIN_LOG2_N, MAX_LOG2_N),
                r=_int(data["r"], 1, MAX_R),
                p=_int(data["p"], 1, MAX_P),
                salt=bytes.fromhex(str(data["salt"])),
            )
        except BackupCorrupt:
            raise
        except KeyError, TypeError, ValueError:
            raise BackupCorrupt("backup key parameters are unreadable") from None
        params.check()
        return params


@dataclass(frozen=True)
class DerivedKeys:
    database: bytes
    tokens: bytes

    def __repr__(self) -> str:  # never print key material
        return "DerivedKeys(<hidden>)"


def normalize_passphrase(passphrase: str) -> bytes:
    """NFC, so the same typed passphrase gives the same bytes on every PC."""
    return unicodedata.normalize("NFC", passphrase).encode("utf-8")


def derive_keys(passphrase: str, params: KdfParams) -> DerivedKeys:
    params.check()
    n = 1 << params.log2_n
    out = hashlib.scrypt(
        normalize_passphrase(passphrase),
        salt=params.salt,
        n=n,
        r=params.r,
        p=params.p,
        maxmem=256 * n * params.r + (1 << 20),
        dklen=2 * KEY_BYTES,
    )
    return DerivedKeys(database=out[:KEY_BYTES], tokens=out[KEY_BYTES:])


@dataclass(frozen=True)
class Manifest:
    format_version: int
    schema_version: int
    app_version: str
    created_at: dt.datetime
    item_count: int
    kdf: KdfParams
    sha256: dict[str, str]

    def authenticated_fields(self) -> dict[str, str]:
        """Fields copied into tokens.db, where SQLCipher authenticates them."""
        return {
            "format_version": str(self.format_version),
            "schema_version": str(self.schema_version),
            "app_version": self.app_version,
            "created_at": iso(self.created_at),
            "item_count": str(self.item_count),
            "database_sha256": self.sha256[DATABASE],
        }

    def to_json(self) -> str:
        return json.dumps(
            {
                "format_version": self.format_version,
                "schema_version": self.schema_version,
                "app_version": self.app_version,
                "created_at": iso(self.created_at),
                "item_count": self.item_count,
                "kdf": self.kdf.to_json(),
                "sha256": self.sha256,
            },
            indent=2,
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, text: bytes, current_format: int) -> Manifest:
        """Parse and range-check a manifest. Any failure is BackupCorrupt (or
        BackupTooNew), never another exception, so one bad file can't stop the
        listing or pruning of the others."""
        try:
            data = json.loads(text)
            if not isinstance(data, dict):
                raise BackupCorrupt("backup manifest is unreadable")
            version = _int(data["format_version"], 1, MAX_COUNT)
            spec = spec_for(version, current_format)
            sha = data["sha256"]
            if not isinstance(sha, dict) or set(sha) != set(spec.members):
                raise BackupCorrupt("backup manifest lacks member hashes")
            if not all(isinstance(v, str) and _SHA256.fullmatch(v) for v in sha.values()):
                raise BackupCorrupt("backup manifest has malformed hashes")
            app_version = data["app_version"]
            if not isinstance(app_version, str) or len(app_version) > 64:
                raise BackupCorrupt("backup manifest is unreadable")
            return cls(
                format_version=version,
                schema_version=_int(data["schema_version"], 0, MAX_COUNT),
                app_version=app_version,
                created_at=parse_iso(str(data["created_at"])),
                item_count=_int(data["item_count"], 0, MAX_COUNT),
                kdf=KdfParams.from_json(data["kdf"]),
                sha256={m: sha[m] for m in spec.members},
            )
        except BackupError:
            raise
        except Exception:  # RecursionError, OverflowError, KeyError, ...: all corrupt
            raise BackupCorrupt("backup manifest is unreadable") from None


_SHA256 = re.compile(r"[0-9a-f]{64}")


def _int(value: Any, low: int, high: int) -> int:
    """A JSON integer in [low, high]; bools, floats and strings are refused."""
    if type(value) is not int or not (low <= value <= high):
        raise BackupCorrupt("backup manifest has a value out of range")
    return value


@dataclass(frozen=True)
class FormatSpec:
    """What a format version's file holds. Every version ever written stays in
    FORMATS, so restore picks its reader by the recorded version (rule 16)."""

    version: int
    members: tuple[str, ...]
    max_bytes: dict[str, int]


FORMATS: Final[dict[int, FormatSpec]] = {
    1: FormatSpec(
        version=1,
        members=(DATABASE, TOKENS),
        max_bytes={DATABASE: MAX_DATABASE_BYTES, TOKENS: MAX_TOKENS_BYTES},
    ),
}


def spec_for(version: int, current_format: int) -> FormatSpec:
    if version > current_format:
        raise BackupTooNew("this backup comes from a newer version of the app")
    spec = FORMATS.get(version)
    if spec is None:
        raise BackupCorrupt("unknown backup format")
    return spec


def iso(ts: dt.datetime) -> str:
    return ts.astimezone(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(text: str) -> dt.datetime:
    ts = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if ts.tzinfo is None:
        raise ValueError("timestamp without a zone")
    return ts.astimezone(dt.UTC)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# --- File names ---------------------------------------------------------------------


def name_pattern(ident: Identity) -> re.Pattern[str]:
    return re.compile(
        re.escape(ident.app_id) + r"-backup-(?P<stamp>\d{8}T\d{6}Z)(?:-(?P<seq>\d+))?\.zip"
    )


def backup_name(ident: Identity, created_at: dt.datetime, seq: int = 0) -> str:
    stamp = created_at.astimezone(dt.UTC).strftime(_STAMP_FORMAT)
    suffix = f"-{seq}" if seq else ""
    return f"{ident.app_id}-backup-{stamp}{suffix}.zip"


def sort_key(ident: Identity, path: Path) -> tuple[str, int]:
    """Order by the time in the name (then the collision counter), never by mtime,
    which a copy to another PC changes."""
    m = name_pattern(ident).fullmatch(path.name)
    if m is None:
        return ("", 0)
    return (m["stamp"], int(m["seq"] or 0))


def backup_files(ident: Identity, folder: Path) -> list[Path]:
    """This app's backup files in `folder`, newest first. Other files are ignored."""
    if not folder.is_dir():
        return []
    pattern = name_pattern(ident)
    found = [p for p in folder.iterdir() if p.is_file() and pattern.fullmatch(p.name)]
    return sorted(found, key=lambda p: sort_key(ident, p), reverse=True)


# --- Reading -----------------------------------------------------------------------


def _manifest_info(z: zipfile.ZipFile) -> zipfile.ZipInfo:
    info = z.getinfo(MANIFEST)
    if info.compress_type != zipfile.ZIP_STORED or info.file_size > MAX_MANIFEST_BYTES:
        raise BackupCorrupt("backup manifest is too large or compressed")
    return info


def read_manifest(path: Path, current_format: int) -> Manifest:
    """The manifest only (for listing), size-capped before it is read. Any failure
    is a BackupError."""
    try:
        with zipfile.ZipFile(path) as z:
            return Manifest.from_json(z.read(_manifest_info(z)), current_format)
    except BackupError:
        raise
    except Exception:  # BadZipFile, OSError, zlib.error, NotImplementedError, ...
        raise BackupCorrupt("not a readable backup file") from None


def check_structure(path: Path, current_format: int) -> Manifest:
    """Passphrase-free check: exactly the expected members, all stored (never
    compressed, so sizes can't balloon) and within their caps, and each member's
    SHA-256 as recorded. Catches truncation, bit rot and crafted files; the
    passphrase check happens at restore. Any failure is a BackupError."""
    try:
        with zipfile.ZipFile(path) as z:
            manifest = Manifest.from_json(z.read(_manifest_info(z)), current_format)
            spec = FORMATS[manifest.format_version]
            infos = z.infolist()
            if sorted(i.filename for i in infos) != sorted([MANIFEST, *spec.members]):
                raise BackupCorrupt("the backup holds unexpected members")
            for info in infos:
                if info.compress_type != zipfile.ZIP_STORED or info.flag_bits & 0x1:
                    raise BackupCorrupt("a backup member is compressed or encrypted")
                limit = spec.max_bytes.get(info.filename, MAX_MANIFEST_BYTES)
                if info.file_size > limit or info.file_size != info.compress_size:
                    raise BackupCorrupt("a backup member is too large")
            for member in spec.members:
                h = hashlib.sha256()
                with z.open(member) as f:
                    for block in iter(lambda: f.read(1 << 20), b""):
                        h.update(block)
                if h.hexdigest() != manifest.sha256[member]:
                    raise BackupCorrupt("a backup member does not match its hash")
    except BackupError:
        raise
    except Exception:
        raise BackupCorrupt("not a readable backup file") from None
    return manifest


def extract(path: Path, manifest: Manifest, dest: Path) -> None:
    """Extract the members of a backup that passed check_structure, by name only."""
    with zipfile.ZipFile(path) as z:
        for member in FORMATS[manifest.format_version].members:
            with z.open(member) as src, (dest / member).open("wb") as out:
                for block in iter(lambda: src.read(1 << 20), b""):
                    out.write(block)
