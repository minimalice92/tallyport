# SPDX-License-Identifier: Apache-2.0
"""Field maps, converters, exact JSON, drift paths, and the generated known fields."""

from __future__ import annotations

from decimal import Decimal

import pytest

from tallyport.contracts.products import FieldMap, TableMap
from tallyport.money import MoneyError
from tallyport.products import fieldmap, known_fields
from tallyport.products.fieldmap import FieldMapError, apply, exact_json, get_path, rows_of
from tests.products import regen_known_fields

OBJ = {
    "a": {"b": [{"c": 1}, {"c": Decimal("2.505")}]},
    "amount": Decimal("12.345"),
    "flag": True,
    "aprs": [
        {"apr_type": "cash_apr", "apr_percentage": 20},
        {"apr_type": "purchase_apr", "apr_percentage": Decimal("12.125")},
    ],
}


def test_get_path() -> None:
    assert get_path(OBJ, "$.a.b[1].c") == Decimal("2.505")
    assert get_path(OBJ, "$.a.b[5].c") is None
    assert get_path(OBJ, "$.missing.x") is None
    assert get_path(OBJ, "$.amount.x") is None
    assert get_path(OBJ, "$") is OBJ
    assert get_path(OBJ, "@k", {"k": "v"}) == "v"
    assert get_path(OBJ, "@k") is None
    for bad in ("a.b", "$..a", "$.a[x]"):
        with pytest.raises(FieldMapError):
            get_path(OBJ, bad)


def test_converters() -> None:
    ctx = {"currency_exponent": 2}
    c = fieldmap.CONVERTERS
    assert c["decimal_to_minor"](Decimal("12.345"), ctx) == 1234  # half-to-even
    assert c["decimal_to_minor"](Decimal("12.355"), ctx) == 1236
    assert c["decimal_to_minor"](7, {"currency_exponent": 0}) == 7
    assert c["decimal_to_minor"]("1.5", ctx) == 150
    assert c["decimal_to_minor"](None, ctx) is None
    with pytest.raises((FieldMapError, MoneyError)):
        c["decimal_to_minor"](1.5, ctx)
    with pytest.raises(FieldMapError):
        c["decimal_text"](True, ctx)
    assert c["decimal_text"](Decimal("0.010"), ctx) == "0.010"
    assert c["decimal_text"](3, ctx) == "3"
    assert c["bool_to_int"](False, ctx) == 0
    assert c["bool_to_int"](None, ctx) is None
    assert c["text"](5, ctx) == "5"
    assert c["text_or_empty"](None, ctx) == ""
    assert c["text_or_unknown"]("", ctx) == "UNKNOWN"
    assert c["text_or_unknown"]("MONTHLY", ctx) == "MONTHLY"
    assert c["json_text"](None, ctx) == "[]"
    assert c["purchase_apr"](OBJ["aprs"], ctx) == "12.125"
    assert c["purchase_apr"]([], ctx) is None
    assert c["purchase_apr"](None, ctx) is None
    assert c["identity"]("x", ctx) == "x"


def test_apply_required_and_unknown_converter() -> None:
    fields = (
        FieldMap("amount_minor", "$.amount", "INTEGER", "decimal_to_minor", required=True),
        FieldMap("first", "$.a.b[0].c", "INTEGER"),
        FieldMap("cur", "@currency", "TEXT"),
    )
    row = apply(fields, OBJ, {"currency_exponent": 2, "currency": "USD"})
    assert row == {"amount_minor": 1234, "first": 1, "cur": "USD"}
    with pytest.raises(FieldMapError):
        apply((FieldMap("x", "$.nope", "TEXT", required=True),), OBJ, {})
    with pytest.raises(FieldMapError):
        apply((FieldMap("x", "$.amount", "TEXT", "no_such"),), OBJ, {})


def test_rows_of() -> None:
    t = TableMap("t", "$.a.b[*]", ("c",), ())
    assert rows_of(t, OBJ) == OBJ["a"]["b"]
    assert rows_of(TableMap("t", "$.none[*]", ("c",), ()), OBJ) == []
    with pytest.raises(FieldMapError):
        rows_of(TableMap("t", "$.a.b", ("c",), ()), OBJ)


def test_exact_json_keeps_digits_and_order() -> None:
    text = exact_json({"z": Decimal("23631.9805"), "a": [Decimal("0.10"), 1, None], "s": "é"})
    assert text == '{"z": 23631.9805, "a": [0.10, 1, null], "s": "é"}'
    with pytest.raises(TypeError):
        exact_json({"x": object()})


def test_field_paths() -> None:
    assert fieldmap.field_paths({"a": [{"b": 1}], "c": None}) == {
        "$",
        "$.a",
        "$.a[]",
        "$.a[].b",
        "$.c",
    }


def test_known_fields_file_is_up_to_date() -> None:
    assert regen_known_fields.TARGET.read_text(encoding="utf-8") == regen_known_fields.render()
    assert "$.added[].amount" in known_fields.KNOWN_FIELDS["/transactions/sync"]


def test_columns() -> None:
    t = TableMap("t", "$.x[*]", ("a",), (FieldMap("a", "$.a", "TEXT"),))
    assert fieldmap.columns(t) == ["a"]
