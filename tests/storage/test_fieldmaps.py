# SPDX-License-Identifier: Apache-2.0
"""Declarative field maps against recorded Sandbox responses (F34, rule 11)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tallyport.contracts.products import FieldMap, TableMap
from tallyport.storage import fieldmaps as fm

RECORDED = Path(__file__).resolve().parents[1] / "fixtures" / "recorded" / "user_good"


def recorded(name: str) -> Any:
    return fm.parse_exact(next(RECORDED.glob(f"*_{name}.json")).read_text(encoding="utf-8"))


TXN = TableMap(
    "transactions",
    "$.added[*]",
    ("transaction_id",),
    (
        FieldMap("transaction_id", "$.transaction_id", "TEXT", required=True),
        FieldMap("account_id", "$.account_id", "TEXT", required=True),
        FieldMap("date", "$.date", "TEXT", required=True),
        FieldMap("amount_minor", "$.amount", "INTEGER", "decimal_to_minor", required=True),
        FieldMap("currency", "$", "TEXT", "currency"),
        FieldMap("currency_exponent", "$", "INTEGER", "currency_exponent"),
        FieldMap("pending", "$.pending", "INTEGER", "bool_to_int"),
        FieldMap("category_primary", "$.personal_finance_category.primary", "TEXT"),
        FieldMap("counterparty_name", "$.counterparties[0].name", "TEXT"),
    ),
)


def test_transactions_map_on_a_recorded_sync_page() -> None:
    data = recorded("transactions_sync")
    if not data["added"]:  # the first recorded page may be empty (NOT_READY)
        data = fm.parse_exact(sorted(RECORDED.glob("*_transactions_sync.json"))[1].read_text())
    fm.check_map(TXN)
    rows = fm.apply_table_map(TXN, data)
    assert len(rows) == len(data["added"]) > 0
    first, src = rows[0], data["added"][0]
    assert first["transaction_id"] == src["transaction_id"]
    assert first["currency"] == "USD" and first["currency_exponent"] == 2
    assert first["amount_minor"] == int(Decimal(str(src["amount"])) * 100)
    assert first["pending"] in (0, 1)
    assert fm.parse_exact(first["plaid_json"]) == src
    assert first["plaid_api_version"] == "2020-09-14"
    assert all(isinstance(r["amount_minor"], int) for r in rows)


def test_exact_json_keeps_decimal_digits_and_order() -> None:
    data = fm.parse_exact('{"b": 23631.9805, "a": [1, 0.10, null, true, "x\\u00e9"]}')
    text = fm.exact_json(data)
    assert text == '{"b":23631.9805,"a":[1,0.10,null,true,"xé"]}'
    assert fm.parse_exact(text) == data
    with pytest.raises(fm.FieldMapError):
        fm.exact_json({"x": 1.5})
    with pytest.raises(fm.FieldMapError):
        fm.exact_json(Decimal("NaN"))
    with pytest.raises(fm.FieldMapError):
        fm.exact_json(object())


def test_money_rounds_half_even_from_exact_text_never_float() -> None:
    f = (
        FieldMap("currency_exponent", "$.b", "INTEGER", "currency_exponent"),
        FieldMap("x_minor", "$.x", "INTEGER", "decimal_to_minor"),
    )
    obj = fm.parse_exact('{"x": 23631.9805, "b": {"iso_currency_code": "usd"}}')
    assert fm.map_row(f, obj)["x_minor"] == 2363198
    obj = fm.parse_exact('{"x": 0.125, "b": {"iso_currency_code": "USD"}}')
    assert fm.map_row(f, obj)["x_minor"] == 12  # half-to-even
    obj = fm.parse_exact('{"x": 1.5, "b": {"unofficial_currency_code": "BTC"}}')
    assert fm.map_row(f, obj)["x_minor"] == 150000000
    with pytest.raises(fm.FieldMapError, match="currency_exponent"):
        fm.map_row(f[1:], {"x": Decimal(1)})
    with pytest.raises(fm.FieldMapError, match="x_minor"):
        fm.map_row(f, {"x": 1.5, "b": {"iso_currency_code": "USD"}})
    # The exponent may come from the caller's context (liabilities carry no currency).
    assert fm.map_row(f[1:], {"x": Decimal("2.50")}, {"currency_exponent": 2})["x_minor"] == 250


def test_paths() -> None:
    data = {"a": [{"t": "cash", "v": 1}, {"t": "purchase_apr", "v": Decimal("24.99")}], "n": None}
    assert fm.get_path(data, "$.a[1].v") == Decimal("24.99")
    assert fm.get_path(data, "$.a[-1].t") == "purchase_apr"
    assert fm.get_path(data, "$.a[t=purchase_apr].v") == Decimal("24.99")
    assert fm.get_path(data, "$.a[t=none].v") is None
    assert fm.get_path(data, "$.a[5].v") is None
    assert fm.get_path(data, "$.n.x") is None
    assert fm.get_path(data, "$.a.x") is None
    assert fm.get_path(data, "$") is data
    assert fm.has_path(data, "$.n") and not fm.has_path(data, "$.m")
    assert fm.iter_rows(data, "$.a[*].t") == ["cash", "purchase_apr"]
    assert fm.iter_rows(data, "$.n[*]") == []
    for bad in ("a.b", "$.a b", "$..a", "$.a[x]"):
        with pytest.raises(fm.FieldMapError):
            fm.parse_path(bad)


def test_converters() -> None:
    c = fm.CONVERTERS
    assert c["text"](True, {}) == "true" and c["text"](None, {}) is None
    assert c["text"]({"a": Decimal("1.0")}, {}) == '{"a":1.0}'
    assert c["decimal_text"](Decimal("6.125"), {}) == "6.125"
    assert c["decimal_text"]("12.50", {}) == "12.50" and c["decimal_text"](None, {}) is None
    with pytest.raises(fm.FieldMapError):
        c["decimal_text"](6.125, {})
    with pytest.raises(fm.FieldMapError):
        c["decimal_text"](Decimal("Infinity"), {})
    assert c["bool_to_int"](False, {}) == 0 and c["bool_to_int"](None, {}) is None
    with pytest.raises(fm.FieldMapError):
        c["bool_to_int"]("yes", {})
    assert c["json"](None, {}) is None and c["json_list"](None, {}) == "[]"
    assert c["json_list"]([Decimal("1.50")], {}) == "[1.50]"
    with pytest.raises(fm.FieldMapError):
        c["json_list"]({}, {})
    assert c["upper"]("in store", {}) == "IN STORE" and c["upper"](None, {}) is None
    with pytest.raises(fm.FieldMapError):
        c["currency"]("USD", {})
    with pytest.raises(fm.FieldMapError):
        c["currency"]({}, {})
    assert c["decimal_to_minor"](None, {}) is None


def test_register_converter_never_replaces() -> None:
    name = "test_double"
    fm.register_converter(name, lambda v, row: None if v is None else v * 2)
    try:
        assert fm.map_row((FieldMap("x", "$.x", "INTEGER", name),), {"x": 4}) == {"x": 8}
        with pytest.raises(fm.FieldMapError):
            fm.register_converter(name, lambda v, row: v)
    finally:
        del fm.CONVERTERS[name]


def test_required_coercion_and_check_map() -> None:
    req = (FieldMap("id", "$.id", "TEXT", required=True),)
    with pytest.raises(fm.FieldMapError, match="required"):
        fm.map_row(req, {})
    row = fm.map_row(
        (
            FieldMap("n", "$.n", "INTEGER"),
            FieldMap("b", "$.b", "INTEGER"),
            FieldMap("t", "$.t", "TEXT"),
            FieldMap("u", "$.u", "TEXT"),
        ),
        {"n": Decimal("3"), "b": True, "t": Decimal("1.10"), "u": 7},
    )
    assert row == {"n": 3, "b": 1, "t": "1.10", "u": "7"}
    with pytest.raises(fm.FieldMapError, match="fraction"):
        fm.map_row((FieldMap("n", "$.n", "INTEGER"),), {"n": Decimal("3.5")})
    with pytest.raises(fm.FieldMapError, match="unknown converter"):
        fm.map_row((FieldMap("n", "$.n", "INTEGER", "nope"),), {})
    bad = [
        TableMap("t", "$.x[*]", ("id",), (FieldMap("id", "$.id", "TEXT", "nope"),)),
        TableMap("t", "$.x[*]", ("id",), (FieldMap("id", "$.id", "REAL"),)),
        TableMap("t", "$.x[*]", ("id",), (FieldMap("id", "$.id", "TEXT"),) * 2),
        TableMap("t", "$.x[*]", ("id", "k"), (FieldMap("id", "$.id", "TEXT"),)),
    ]
    for t in bad:
        with pytest.raises(fm.FieldMapError):
            fm.check_map(t)


def test_drift_detection_reports_paths_and_types_never_values() -> None:
    data = recorded("transactions_sync")
    known = fm.known_paths([TXN], extra=["$.added[].location.*", "$.request_id"])
    assert "$.added[].personal_finance_category.primary" in known
    unknown = dict(fm.unknown_fields(data, known))
    assert "$.added" not in unknown and "$.added[].amount" not in unknown
    assert "$.request_id" not in unknown
    assert not any(p.startswith("$.added[].location") for p in unknown)
    # Unknown objects are reported once, not field by field.
    assert unknown["$.accounts"] == "array"
    assert not any(p.startswith("$.accounts[]") for p in unknown)
    data = {"added": [{"transaction_id": "t", "brand_new": {"deep": 1}, "flag": True}]}
    unknown = dict(fm.unknown_fields(data, known))
    assert unknown == {"$.added[].brand_new": "object", "$.added[].flag": "bool"}
    assert fm.example_type(data, "$.added[].brand_new.deep") == "number"
    assert fm.example_type(data, "$.nope") == "null"
    assert fm.drift_path("$.a[*].b[0].c") == "$.a[].b[].c"
    assert [fm.json_type(v) for v in (None, True, 1, Decimal(1), "s", {}, [])] == [
        "null",
        "bool",
        "number",
        "number",
        "string",
        "object",
        "array",
    ]
    shape = fm.shape({"a": [None, {"x": 1}], "b": None})
    assert shape == {"$.a": "array", "$.a[].x": "number", "$.b": "null"}


def test_check_map_accepts_key_columns_from_context() -> None:
    snapshot = TableMap(
        "holdings",
        "$.holdings[*]",
        ("item_id", "as_of_date", "account_id", "security_id"),
        (FieldMap("quantity", "$.quantity", "TEXT", "decimal_text"),),
    )
    fm.check_map(snapshot)  # every key column comes from map_row's context
    custom = TableMap("t", "$.x[*]", ("as_of_date", "lot"), (FieldMap("v", "$.v", "TEXT"),))
    with pytest.raises(fm.FieldMapError, match="lot"):
        fm.check_map(custom)  # still strict for any other column
    fm.check_map(custom, context_keys={"lot"})
    row = fm.map_row(snapshot.fields, {"quantity": Decimal("1.5")}, {"as_of_date": "2026-12-01"})
    assert row == {"as_of_date": "2026-12-01", "quantity": "1.5"}
