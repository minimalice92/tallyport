# SPDX-License-Identifier: Apache-2.0
"""Exact money: integer minor units per currency (rule 11, F27).

Plaid sends decimal amounts. They are parsed from the exact JSON text as Decimal
(never float) and converted here; nothing multiplies a float by 100. The minor
unit exponent comes from `exponent_for` and is stored on every row beside the amount.

Plaid sometimes sends more decimals than the currency's minor unit (Sandbox
balances such as 23631.9805, investment values, recurring averages). Plaid data
goes through `plaid_to_minor`, which rounds the exact decimal half-to-even to the
minor unit; the unrounded value stays in `plaid_json`. `to_minor` stays strict for
amounts the app itself produces.
CONTRACT: frozen at the contracts step.
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal, DecimalException, InvalidOperation
from typing import Final

# ISO 4217 minor units for currencies Plaid serves (US and CA institutions) and
# common foreign-currency card transactions; anything else ISO defaults to 2.
ISO_EXPONENTS: Final[dict[str, int]] = {
    "USD": 2,
    "CAD": 2,
    "EUR": 2,
    "GBP": 2,
    "MXN": 2,
    "AUD": 2,
    "CHF": 2,
    "CNY": 2,
    "INR": 2,
    "HKD": 2,
    "SGD": 2,
    "NZD": 2,
    "SEK": 2,
    "NOK": 2,
    "DKK": 2,
    "PLN": 2,
    "BRL": 2,
    "ZAR": 2,
    "ILS": 2,
    "PHP": 2,
    "THB": 2,
    "JPY": 0,
    "KRW": 0,
    "CLP": 0,
    "ISK": 0,
    "VND": 0,
    "HUF": 2,
    "BHD": 3,
    "KWD": 3,
    "OMR": 3,
    "JOD": 3,
    "TND": 3,
}
DEFAULT_ISO_EXPONENT: Final = 2
# Plaid's unofficial_currency_code covers crypto and similar; stored to 8 places.
UNOFFICIAL_EXPONENT: Final = 8


class MoneyError(ValueError):
    """An amount that can't be represented exactly in its currency's minor units."""


def exponent_for(currency: str, *, unofficial: bool = False) -> int:
    if unofficial:
        return UNOFFICIAL_EXPONENT
    return ISO_EXPONENTS.get(currency.upper(), DEFAULT_ISO_EXPONENT)


def currency_of(iso_code: str | None, unofficial_code: str | None) -> tuple[str, bool]:
    """(code, is_unofficial). Plaid sets exactly one of the two; ISO wins if both."""
    if iso_code:
        return iso_code.upper(), False
    if unofficial_code:
        return unofficial_code.upper(), True
    raise MoneyError("amount has neither iso_currency_code nor unofficial_currency_code")


def to_minor(value: Decimal | int | str, exponent: int) -> int:
    """Exact Decimal (or decimal text) to integer minor units. Floats are refused.

    Raises MoneyError if the value has more decimal places than the currency allows,
    rather than rounding silently.
    """
    if isinstance(value, float):  # rule 11: never floats
        raise MoneyError("float amounts are not accepted; parse JSON with parse_float=Decimal")
    if isinstance(value, bool):
        raise MoneyError("bool is not an amount")
    try:
        d = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as ex:
        raise MoneyError(f"not a decimal amount: {value!r}") from ex
    if not d.is_finite():
        raise MoneyError(f"not a finite amount: {value!r}")
    scaled = d.scaleb(exponent)
    if scaled != scaled.to_integral_value():
        raise MoneyError(f"{value!r} has more than {exponent} decimal places")
    return int(scaled)


def plaid_to_minor(value: Decimal | int | str, exponent: int) -> int:
    """Plaid amount to minor units: exact decimal, rounded half-to-even to the minor
    unit (never via float). Use for every amount read from a Plaid response."""
    if isinstance(value, float | bool):
        raise MoneyError("Plaid amounts must be parsed with parse_float=Decimal")
    try:
        d = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as ex:
        raise MoneyError(f"not a decimal amount: {value!r}") from ex
    if not d.is_finite():
        raise MoneyError(f"not a finite amount: {value!r}")
    try:
        return int(d.scaleb(exponent).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))
    except DecimalException as ex:
        raise MoneyError(f"amount out of range: {value!r}") from ex


def plaid_to_minor_opt(value: Decimal | int | str | None, exponent: int) -> int | None:
    return None if value is None else plaid_to_minor(value, exponent)


def to_minor_opt(value: Decimal | int | str | None, exponent: int) -> int | None:
    return None if value is None else to_minor(value, exponent)


def from_minor(minor: int, exponent: int) -> Decimal:
    return Decimal(minor).scaleb(-exponent)


def format_minor(minor: int, exponent: int) -> str:
    """Plain decimal text, e.g. -1234, 2 -> '-12.34'; same format the views emit."""
    sign = "-" if minor < 0 else ""
    digits = str(abs(minor)).rjust(exponent + 1, "0")
    if exponent == 0:
        return sign + digits
    return f"{sign}{digits[:-exponent]}.{digits[-exponent:]}"


def human_sign(plaid_amount_minor: int) -> int:
    """Plaid: positive = money out. Views: money out negative (plan: Views)."""
    return -plaid_amount_minor
