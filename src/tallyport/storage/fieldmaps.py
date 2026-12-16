# SPDX-License-Identifier: Apache-2.0
"""Declarative field maps (plan: Extending without debt; F34).

A product module declares each normalized column as one FieldMap line, e.g.
`amount_minor <- $.amount, decimal_to_minor`. This module evaluates them:

- `get_path` reads the JSONPath subset the maps use: `$`, `$.a.b`, `$.a[0].b`,
  `$.a[key=value].b` (first element whose `key` equals `value`), and `[*]` in a
  TableMap's rows_path.
- `CONVERTERS` turns a value into a column value. Money never goes through float:
  `decimal_to_minor` uses money.plaid_to_minor with the row's currency_exponent,
  which an earlier field or the caller's context supplies.
- `map_row` / `apply_table_map` build rows, each with the object it came from as
  exact JSON (`plaid_json`) and the Plaid API version, so `rebuild` can re-derive
  every mapped column later without calling Plaid (N9).
- `unknown_fields` is drift detection: response keys no map or known-field list
  covers, as paths and JSON types, never values.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from decimal import Decimal
from typing import Any, Final

from tallyport.contracts.products import FieldMap, TableMap
from tallyport.contracts.provider import PLAID_API_VERSION
from tallyport.money import MoneyError, currency_of, exponent_for, plaid_to_minor

Converter = Callable[[Any, Mapping[str, Any]], Any]
"""(value at the field's path, the row built so far) -> column value."""

# Converters that need other columns of the same row; they run after the rest.
LATE_CONVERTERS: Final = frozenset({"decimal_to_minor"})


class FieldMapError(ValueError):
    """A map can't be applied. Messages name columns and paths, never values."""


# --- exact JSON ----------------------------------------------------------------------


def exact_json(value: Any) -> str:
    """Compact JSON text with every Decimal written as its exact digits (never float).

    Used for `plaid_json`: the object as Plaid sent it, keys in the order received."""
    if value is None or isinstance(value, bool | int | str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise FieldMapError("a non-finite number can't be stored as JSON")
        return str(value)
    if isinstance(value, float):
        raise FieldMapError("float in a Plaid body: parse JSON with parse_float=Decimal")
    if isinstance(value, Mapping):
        items = (
            f"{json.dumps(str(k), ensure_ascii=False)}:{exact_json(v)}" for k, v in value.items()
        )
        return "{" + ",".join(items) + "}"
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        return "[" + ",".join(exact_json(v) for v in value) + "]"
    raise FieldMapError(f"value of type {type(value).__name__} can't be stored as JSON")


def parse_exact(text: str) -> Any:
    """Parse Plaid JSON text the only allowed way: numbers with a fraction as Decimal."""
    return json.loads(text, parse_float=Decimal)


# --- JSONPath subset -------------------------------------------------------------------

_STEP = re.compile(r"\.([A-Za-z_][A-Za-z0-9_]*)|\[(\*|-?\d+|[A-Za-z_][A-Za-z0-9_]*=[^\]]*)\]")
_MISSING: Final = object()


def parse_path(path: str) -> list[str]:
    """`$.a[0].b` -> ['a', '[0]', 'b']. Raises FieldMapError on anything else."""
    if not path.startswith("$"):
        raise FieldMapError(f"path must start with $: {path}")
    steps: list[str] = []
    pos = 1
    while pos < len(path):
        m = _STEP.match(path, pos)
        if not m:
            raise FieldMapError(f"unsupported path syntax: {path}")
        steps.append(m.group(1) if m.group(1) is not None else f"[{m.group(2)}]")
        pos = m.end()
    return steps


def _walk(value: Any, steps: Sequence[str]) -> Iterator[Any]:
    if not steps:
        yield value
        return
    step, rest = steps[0], steps[1:]
    if not step.startswith("["):
        if isinstance(value, Mapping) and step in value:
            yield from _walk(value[step], rest)
        return
    if not isinstance(value, list):
        return
    inner = step[1:-1]
    if inner == "*":
        for v in value:
            yield from _walk(v, rest)
    elif "=" in inner:
        key, want = inner.split("=", 1)
        for v in value:
            if isinstance(v, Mapping) and str(v.get(key)) == want:
                yield from _walk(v, rest)
                return
    else:
        i = int(inner)
        if -len(value) <= i < len(value):
            yield from _walk(value[i], rest)


def get_path(data: Any, path: str) -> Any:
    """The value at `path`, or None if any step is missing."""
    for v in _walk(data, parse_path(path)):
        return v
    return None


def has_path(data: Any, path: str) -> bool:
    return next(iter(_walk(data, parse_path(path))), _MISSING) is not _MISSING


def iter_rows(data: Any, rows_path: str) -> list[Any]:
    """Every object a TableMap's rows_path selects, e.g. `$.added[*]`."""
    return list(_walk(data, parse_path(rows_path)))


# --- converters ------------------------------------------------------------------------


def _identity(value: Any, row: Mapping[str, Any]) -> Any:
    return value


def _text(value: Any, row: Mapping[str, Any]) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Mapping | list):
        return exact_json(value)
    return str(value)


def _decimal_text(value: Any, row: Mapping[str, Any]) -> str | None:
    """Exact decimal text (quantities, prices, rates), never via float."""
    if value is None:
        return None
    if isinstance(value, float | bool):
        raise FieldMapError("decimal_text needs a Decimal, int or decimal string")
    d = value if isinstance(value, Decimal) else Decimal(str(value))
    if not d.is_finite():
        raise FieldMapError("decimal_text got a non-finite number")
    return str(d)


def _decimal_to_minor(value: Any, row: Mapping[str, Any]) -> int | None:
    if value is None:
        return None
    exponent = row.get("currency_exponent")
    if not isinstance(exponent, int) or isinstance(exponent, bool):
        raise FieldMapError("decimal_to_minor needs currency_exponent earlier in the row")
    try:
        return plaid_to_minor(value, exponent)
    except MoneyError as ex:
        raise FieldMapError(f"decimal_to_minor: {type(ex).__name__}") from None


def _codes(value: Any) -> tuple[str, bool]:
    if not isinstance(value, Mapping):
        raise FieldMapError("currency converters need the object holding the currency codes")
    try:
        return currency_of(value.get("iso_currency_code"), value.get("unofficial_currency_code"))
    except MoneyError:
        raise FieldMapError("no iso_currency_code or unofficial_currency_code") from None


def _currency(value: Any, row: Mapping[str, Any]) -> str:
    return _codes(value)[0]


def _currency_exponent(value: Any, row: Mapping[str, Any]) -> int:
    code, unofficial = _codes(value)
    return exponent_for(code, unofficial=unofficial)


def _bool_to_int(value: Any, row: Mapping[str, Any]) -> int | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise FieldMapError("bool_to_int needs true or false")
    return int(value)


def _json(value: Any, row: Mapping[str, Any]) -> str | None:
    return None if value is None else exact_json(value)


def _json_list(value: Any, row: Mapping[str, Any]) -> str:
    """A JSON array, `[]` when Plaid sends null or nothing."""
    if value is None:
        return "[]"
    if not isinstance(value, list):
        raise FieldMapError("json_list needs an array")
    return exact_json(value)


def _upper(value: Any, row: Mapping[str, Any]) -> str | None:
    return None if value is None else str(value).upper()


CONVERTERS: dict[str, Converter] = {
    "identity": _identity,
    "text": _text,
    "decimal_text": _decimal_text,
    "decimal_to_minor": _decimal_to_minor,
    "currency": _currency,
    "currency_exponent": _currency_exponent,
    "bool_to_int": _bool_to_int,
    "json": _json,
    "json_list": _json_list,
    "upper": _upper,
}


def register_converter(name: str, fn: Converter) -> None:
    """A product module may add a converter; an existing name is never replaced."""
    if name in CONVERTERS:
        raise FieldMapError(f"converter already registered: {name}")
    CONVERTERS[name] = fn


# Columns a product module supplies through map_row's `context` rather than from the
# Plaid object: the Item, and the snapshot date with the account or security a
# snapshot row belongs to. A TableMap.key column may be one of these instead of a
# mapped field (snapshot tables key on as_of_date plus account_id or security_id).
CONTEXT_KEYS: Final = frozenset({"item_id", "as_of_date", "account_id", "security_id"})


def check_map(tmap: TableMap, *, context_keys: Collection[str] = ()) -> None:
    """Fail early on an unknown converter, a bad path, a duplicated column or a key
    column that is neither mapped nor a context column (CONTEXT_KEYS, plus any the
    caller names in `context_keys`)."""
    parse_path(tmap.rows_path)
    seen: set[str] = set()
    for f in tmap.fields:
        parse_path(f.path)
        if f.converter not in CONVERTERS:
            raise FieldMapError(f"{tmap.table}.{f.column}: unknown converter {f.converter}")
        if f.type.upper() == "REAL":
            raise FieldMapError(f"{tmap.table}.{f.column}: REAL is never used")
        if f.column in seen:
            raise FieldMapError(f"{tmap.table}.{f.column}: mapped twice")
        seen.add(f.column)
    from_context = CONTEXT_KEYS | frozenset(context_keys)
    missing = [k for k in tmap.key if k not in seen and k not in from_context]
    if missing:
        raise FieldMapError(f"{tmap.table}: key column(s) not mapped: {', '.join(missing)}")


# --- applying maps ----------------------------------------------------------------------


def _coerce(f: FieldMap, value: Any) -> Any:
    """STRICT columns: no Decimal or bool reaches SQLite."""
    if value is None:
        return None
    t = f.type.upper()
    if t == "INTEGER":
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, Decimal):
            if value != value.to_integral_value():
                raise FieldMapError(f"{f.column}: INTEGER column got a fraction")
            return int(value)
        return value
    if t == "TEXT" and isinstance(value, Decimal | bool | int):
        return _text(value, {})
    return value


def map_row(
    fields: Sequence[FieldMap], obj: Any, context: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Columns from one Plaid object. `context` supplies columns the object doesn't
    hold (item_id, as_of_date, a liability's currency); mapped fields win over it."""
    row: dict[str, Any] = dict(context or {})
    ordered = [f for f in fields if f.converter not in LATE_CONVERTERS]
    ordered += [f for f in fields if f.converter in LATE_CONVERTERS]
    for f in ordered:
        try:
            convert = CONVERTERS[f.converter]
        except KeyError:
            raise FieldMapError(f"{f.column}: unknown converter {f.converter}") from None
        raw = get_path(obj, f.path)
        if raw is None and f.required:
            raise FieldMapError(f"{f.column}: required field {f.path} is missing")
        try:
            value = convert(raw, row)
        except FieldMapError as ex:
            raise FieldMapError(f"{f.column} <- {f.path}: {ex}") from None
        row[f.column] = _coerce(f, value)
    return row


def apply_table_map(
    tmap: TableMap,
    data: Any,
    *,
    context: Mapping[str, Any] | None = None,
    plaid_api_version: str = PLAID_API_VERSION,
) -> list[dict[str, Any]]:
    """Rows for `tmap.table` from one parsed response, each carrying plaid_json (its
    own object, exact) and plaid_api_version, ready for the writer."""
    rows = []
    for obj in iter_rows(data, tmap.rows_path):
        row = map_row(tmap.fields, obj, context)
        row["plaid_json"] = exact_json(obj)
        row["plaid_api_version"] = plaid_api_version
        rows.append(row)
    return rows


# --- drift detection ---------------------------------------------------------------------


def json_type(value: Any) -> str:
    """schema_drift.example_type: string, number, bool, object, array or null."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int | float | Decimal):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, Mapping):
        return "object"
    return "array"


def shape(data: Any, prefix: str = "$") -> dict[str, str]:
    """Every key path in `data` (arrays as `[]`) with the first non-null type seen."""
    out: dict[str, str] = {}

    def visit(value: Any, path: str) -> None:
        if isinstance(value, Mapping):
            for k, v in value.items():
                p = f"{path}.{k}"
                t = json_type(v)
                if out.get(p, "null") == "null":
                    out[p] = t
                visit(v, p)
        elif isinstance(value, list):
            for v in value:
                visit(v, f"{path}[]")

    visit(data, prefix)
    return out


def drift_path(path: str) -> str:
    """A map path in drift form: `$.added[*].a[0].b` -> `$.added[].a[].b`."""
    return re.sub(r"\[[^\]]*\]", "[]", path)


def known_paths(tables: Iterable[TableMap], extra: Iterable[str] = ()) -> frozenset[str]:
    """Paths the maps read, rooted at the response: rows_path + field path. `extra`
    lists fields kept only in plaid_json; an entry ending in `.*` covers a subtree."""
    out = set(extra)
    for t in tables:
        base = drift_path(t.rows_path)
        out.add(base)
        for f in t.fields:
            out.add(base + drift_path(f.path)[1:])
    return frozenset(out)


def unknown_fields(data: Any, known: Iterable[str]) -> list[tuple[str, str]]:
    """(path, type) for every key no known path covers; inside an unknown object only
    the object itself is reported. A path is covered if it is known, lies under a
    known `.*` entry, or is an ancestor of a known path."""
    exact: set[str] = set()
    subtrees: list[str] = []
    for k in known:
        if k.endswith(".*"):
            subtrees.append(k[:-2])
        else:
            exact.add(k)
    ancestors: set[str] = set()
    for k in [*exact, *subtrees]:
        for m in re.finditer(r"\.|\[\]", k):
            ancestors.add(k[: m.start()])
            if m.group() == "[]":
                ancestors.add(k[: m.end()])
    out: list[tuple[str, str]] = []
    reported: list[str] = []
    for path, kind in shape(data).items():
        if path in exact or path in ancestors:
            continue
        if any(path == s or path.startswith((s + ".", s + "[]")) for s in subtrees):
            continue
        if any(path.startswith((r + ".", r + "[]")) for r in reported):
            continue
        reported.append(path)
        out.append((path, kind))
    return out


def example_type(data: Any, path: str) -> str:
    """The JSON type at a drift path in a response, or `null` if absent."""
    return shape(data).get(path, "null")
