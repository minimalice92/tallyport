# SPDX-License-Identifier: Apache-2.0
"""Declarative field maps: applying `contracts.products.TableMap` to Plaid objects.

One normalized column is one FieldMap line (plan: Extending without debt):
`FieldMap("amount_minor", "$.amount", "INTEGER", "decimal_to_minor")`. Paths are
relative to the Plaid object the row is built from (the object kept whole in
`plaid_json`):

- `$` is the object itself, `$.a.b` a nested key, `$.a[0].b` an array element;
- `@name` reads a context value the product module supplies per row (the item_id,
  the snapshot date, the currency resolved for the row, a stream's direction...).

Converters take (value, context). `decimal_to_minor` uses `money.plaid_to_minor`
with the row's `currency_exponent` (rounds half-to-even; never floats). The same
maps and converters re-derive rows from `plaid_json` in `rebuild` (N9), given the
same context.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from decimal import Decimal
from typing import Any, Final

from tallyport.contracts.products import FieldMap, TableMap
from tallyport.money import plaid_to_minor_opt

Context = Mapping[str, Any]
Converter = Callable[[Any, Context], Any]

_STEP = re.compile(r"\.([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]")
_MISSING: Final = object()


class FieldMapError(ValueError):
    """A required field is missing, or a path or converter is malformed."""


def _decimal(value: Any) -> Decimal | int | None:
    if value is None:
        return None
    if isinstance(value, bool | float):
        raise FieldMapError("amounts must be parsed with parse_float=Decimal")
    if isinstance(value, Decimal | int):
        return value
    return Decimal(str(value))


def _decimal_to_minor(value: Any, ctx: Context) -> int | None:
    return plaid_to_minor_opt(_decimal(value), int(ctx["currency_exponent"]))


def _decimal_text(value: Any, ctx: Context) -> str | None:
    d = _decimal(value)
    return None if d is None else str(d)


def _bool_to_int(value: Any, ctx: Context) -> int | None:
    return None if value is None else int(bool(value))


def _text(value: Any, ctx: Context) -> str | None:
    return None if value is None else str(value)


def _text_or_empty(value: Any, ctx: Context) -> str:
    return "" if value is None else str(value)


def _text_or_unknown(value: Any, ctx: Context) -> str:
    return "UNKNOWN" if value in (None, "") else str(value)


def _json_text(value: Any, ctx: Context) -> str:
    return exact_json([] if value is None else value)


def _purchase_apr(value: Any, ctx: Context) -> str | None:
    """The purchase APR from Plaid's `aprs` array, as exact decimal text."""
    for apr in value or ():
        if isinstance(apr, Mapping) and apr.get("apr_type") == "purchase_apr":
            return _decimal_text(apr.get("apr_percentage"), ctx)
    return None


CONVERTERS: Final[Mapping[str, Converter]] = {
    "identity": lambda value, ctx: value,
    "text": _text,
    "text_or_empty": _text_or_empty,
    "text_or_unknown": _text_or_unknown,
    "decimal_to_minor": _decimal_to_minor,
    "decimal_text": _decimal_text,
    "bool_to_int": _bool_to_int,
    "json_text": _json_text,
    "purchase_apr": _purchase_apr,
}


def get_path(obj: Any, path: str, ctx: Context | None = None) -> Any:
    """Value at `path` (see module docstring); None when absent."""
    if path.startswith("@"):
        return (ctx or {}).get(path[1:])
    if not path.startswith("$"):
        raise FieldMapError(f"bad path {path!r}")
    rest = path[1:]
    node: Any = obj
    pos = 0
    while pos < len(rest):
        m = _STEP.match(rest, pos)
        if m is None:
            raise FieldMapError(f"bad path {path!r}")
        pos = m.end()
        key, index = m.group(1), m.group(2)
        if key is not None:
            node = node.get(key, _MISSING) if isinstance(node, Mapping) else _MISSING
        else:
            i = int(index)
            node = node[i] if isinstance(node, list) and i < len(node) else _MISSING
        if node is _MISSING:
            return None
    return node


def apply(fields: Iterable[FieldMap], obj: Mapping[str, Any], ctx: Context) -> dict[str, Any]:
    """One row from one Plaid object."""
    row: dict[str, Any] = {}
    for f in fields:
        try:
            conv = CONVERTERS[f.converter]
        except KeyError:
            raise FieldMapError(f"unknown converter {f.converter!r} for {f.column}") from None
        value = conv(get_path(obj, f.path, ctx), ctx)
        if value is None and f.required:
            raise FieldMapError(f"required field {f.path} for {f.column} is missing")
        row[f.column] = value
    return row


def rows_of(table: TableMap, response: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The objects at `table.rows_path` (`$.key[*]` or `$.a.b[*]`)."""
    path = table.rows_path
    if not path.endswith("[*]"):
        raise FieldMapError(f"rows_path must end in [*]: {path!r}")
    found = get_path(response, path[:-3])
    return [r for r in found or () if isinstance(r, Mapping)]


def _marker(value: Any) -> str:
    if isinstance(value, Decimal):
        return f"\x00D{value}\x00"
    raise TypeError(type(value).__name__)


_MARK = re.compile(r'"\\u0000D([-0-9.eE+]+)\\u0000"')


def exact_json(value: Any) -> str:
    """JSON text with every Decimal written as its exact digits (never via float), keys
    in the order Plaid sent them. Used for plaid_json."""
    return _MARK.sub(r"\1", json.dumps(value, default=_marker, ensure_ascii=False))


def field_paths(node: Any, prefix: str = "$") -> set[str]:
    """Every JSON path in a response, arrays as `[]` (schema_drift.field_path form)."""
    out = {prefix}
    if isinstance(node, Mapping):
        for k, v in node.items():
            out |= field_paths(v, f"{prefix}.{k}")
    elif isinstance(node, list):
        for v in node:
            out |= field_paths(v, f"{prefix}[]")
    return out


def columns(table: TableMap) -> list[str]:
    return [f.column for f in table.fields]


__all__ = [
    "CONVERTERS",
    "Context",
    "FieldMapError",
    "apply",
    "columns",
    "exact_json",
    "field_paths",
    "get_path",
    "rows_of",
]
