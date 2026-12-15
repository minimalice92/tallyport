# SPDX-License-Identifier: Apache-2.0
"""A small declaration form for tables and views, so DDL and catalog come from one
source and can't drift (rule 8). CONTRACT: frozen; later migrations may also use
plain SQL plus explicit CatalogEntry rows."""

from __future__ import annotations

from dataclasses import dataclass, field

# Catalog kinds
TABLE, VIEW, COLUMN, RESERVED = "table", "view", "column", "reserved"


@dataclass(frozen=True)
class Col:
    name: str
    type: str  # STRICT type: TEXT, INTEGER, ANY (never REAL for money)
    desc: str
    constraint: str = ""  # e.g. "NOT NULL", "PRIMARY KEY", "REFERENCES items(item_id)"
    unit: str = ""
    sign: str = ""
    example: str = ""
    values: str = ""  # known values, comma separated; unknown ones are stored as received


@dataclass(frozen=True)
class Table:
    name: str
    desc: str
    cols: tuple[Col, ...]
    extra: tuple[str, ...] = ()  # table constraints, e.g. "PRIMARY KEY (a, b)"
    indexes: tuple[str, ...] = ()  # full CREATE INDEX statements
    owner: str = "sync"  # sync | user | operational | reference

    def ddl(self) -> str:
        parts = [
            f"  {c.name} {c.type}{' ' + c.constraint if c.constraint else ''}" for c in self.cols
        ]
        parts += [f"  {e}" for e in self.extra]
        return f"CREATE TABLE {self.name} (\n" + ",\n".join(parts) + "\n) STRICT;"


@dataclass(frozen=True)
class View:
    name: str
    desc: str
    sql: str  # the SELECT
    cols: tuple[Col, ...]  # type here is the declared result type, for the catalog

    def ddl(self) -> str:
        return f"CREATE VIEW {self.name} AS\n{self.sql.strip()};"


@dataclass(frozen=True)
class CatalogEntry:
    object: str
    column_name: str  # '' for the object itself
    kind: str
    data_type: str
    description: str
    unit: str = ""
    sign_convention: str = ""
    example: str = ""
    known_values: str = ""
    owner: str = ""


@dataclass
class Schema:
    tables: list[Table] = field(default_factory=list)
    views: list[View] = field(default_factory=list)
    reserved: list[tuple[str, str]] = field(default_factory=list)  # (name, why)

    def catalog(self) -> list[CatalogEntry]:
        out: list[CatalogEntry] = []
        for t in self.tables:
            out.append(CatalogEntry(t.name, "", TABLE, "", t.desc, owner=t.owner))
            out += [
                CatalogEntry(
                    t.name,
                    c.name,
                    COLUMN,
                    c.type,
                    c.desc,
                    c.unit,
                    c.sign,
                    c.example,
                    c.values,
                    t.owner,
                )
                for c in t.cols
            ]
        for v in self.views:
            out.append(CatalogEntry(v.name, "", VIEW, "", v.desc, owner="view"))
            out += [
                CatalogEntry(
                    v.name,
                    c.name,
                    COLUMN,
                    c.type,
                    c.desc,
                    c.unit,
                    c.sign,
                    c.example,
                    c.values,
                    "view",
                )
                for c in v.cols
            ]
        out += [CatalogEntry(n, "", RESERVED, "", why) for n, why in self.reserved]
        return out


# --- SQL helpers for views --------------------------------------------------------------

_SCALE = "CASE {e} " + " ".join(f"WHEN {i} THEN {10**i}" for i in range(9)) + " END"


def money_text(minor: str, exponent: str) -> str:
    """Exact decimal text from integer minor units, in plain SQL (no float, no UDF)."""
    p = _SCALE.format(e=exponent)
    return (
        f"(CASE WHEN {exponent} = 0 THEN CAST({minor} AS TEXT) "
        f"ELSE (CASE WHEN {minor} < 0 THEN '-' ELSE '' END) || CAST(abs({minor}) / {p} AS TEXT)"
        f" || '.' || substr(CAST({p} + abs({minor}) % {p} AS TEXT), 2) END)"
    )
