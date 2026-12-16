# SPDX-License-Identifier: Apache-2.0
"""Card and loan liabilities through /liabilities/get (phase 2, F7).

Due on the first run each day and on Sync now (Plaid refreshes it about once a
day). One snapshot per account per local day. A bank with no cards or loans
answers NO_LIABILITY_ACCOUNTS: not applicable, stop calling until accounts change.

Amounts are in the account's currency (the response's `accounts` carry it). Rates
are exact decimal text in percent (R1). Loan kinds: Plaid's `mortgage` and
`student` objects, and the `loan` and `line_of_credit` objects Sandbox also sends,
whose kind comes from the account's subtype.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any, Final

from tallyport.contracts.products import (
    DueContext,
    ErrorAction,
    FieldMap,
    ItemContext,
    NormalizedBatch,
    Phase,
    TableMap,
)
from tallyport.contracts.provider import ConnectionProvider, RawResponse
from tallyport.products.base import (
    Clock,
    base_ctx,
    build_rows,
    first_run_today,
    local_now,
    register,
    resolve_currency,
    state_allows,
    table_map,
    unknown_fields,
)
from tallyport.storage import fieldmaps as fm

# Snapshot date, the account's currency and the loan type come from outside the
# liability object, so they are stored context columns (rebuild reads them back).
_CONTEXT: Final = ("as_of_date", "currency", "currency_exponent")
_LOAN_CONTEXT: Final = (*_CONTEXT, "loan_type")


def _purchase_apr(value: Any, row: Mapping[str, Any]) -> str | None:
    """The purchase APR from Plaid's `aprs` array, as exact decimal text."""
    for apr in value or ():
        if isinstance(apr, Mapping) and apr.get("apr_type") == "purchase_apr":
            return fm.CONVERTERS["decimal_text"](apr.get("apr_percentage"), row)  # type: ignore[no-any-return]
    return None


def loan_source(obj: Mapping[str, Any]) -> str:
    """Which Plaid loan object this is, from keys only that kind carries (stable on
    rebuild, since plaid_json keeps every key): student, mortgage, or loan (the
    `loan` and `line_of_credit` objects share one shape)."""
    if "interest_rate_percentage" in obj or "expected_payoff_date" in obj:
        return "student"
    if "next_monthly_payment" in obj:
        return "mortgage"
    return "loan"


_NEXT_PAYMENT: Final = {
    "student": "minimum_payment_amount",
    "mortgage": "next_monthly_payment",
    "loan": "next_payment_amount",
}


def _loan_rate(obj: Any, row: Mapping[str, Any]) -> str | None:
    if loan_source(obj) == "student":
        value = obj.get("interest_rate_percentage")
    else:
        value = (obj.get("interest_rate") or {}).get("percentage")
    return fm.CONVERTERS["decimal_text"](value, row)  # type: ignore[no-any-return]


def _loan_next_payment_minor(obj: Any, row: Mapping[str, Any]) -> int | None:
    value = obj.get(_NEXT_PAYMENT[loan_source(obj)])
    return fm.CONVERTERS["decimal_to_minor"](value, row)  # type: ignore[no-any-return]


def _loan_payoff_date(obj: Any, row: Mapping[str, Any]) -> str | None:
    key = "expected_payoff_date" if loan_source(obj) == "student" else "maturity_date"
    return fm.CONVERTERS["text"](obj.get(key), row)  # type: ignore[no-any-return]


register("purchase_apr", _purchase_apr)
register("loan_rate", _loan_rate)
register("loan_next_payment_minor", _loan_next_payment_minor)
register("loan_payoff_date", _loan_payoff_date)

_ACCOUNT = FieldMap("account_id", "$.account_id", "TEXT", "text", required=True)

CREDIT_TABLE = table_map(
    table="liabilities_credit",
    rows_path="$.liabilities.credit[*]",
    key=("account_id",),  # + as_of_date (context; check_map wants mapped keys)
    fields=(
        _ACCOUNT,
        FieldMap(
            "statement_balance_minor", "$.last_statement_balance", "INTEGER", "decimal_to_minor"
        ),
        FieldMap("statement_issue_date", "$.last_statement_issue_date", "TEXT", "text"),
        FieldMap(
            "minimum_payment_minor", "$.minimum_payment_amount", "INTEGER", "decimal_to_minor"
        ),
        FieldMap("next_payment_due_date", "$.next_payment_due_date", "TEXT", "text"),
        FieldMap(
            "last_payment_amount_minor", "$.last_payment_amount", "INTEGER", "decimal_to_minor"
        ),
        FieldMap("last_payment_date", "$.last_payment_date", "TEXT", "text"),
        FieldMap("is_overdue", "$.is_overdue", "INTEGER", "bool_to_int"),
        FieldMap("purchase_apr_percent", "$.aprs", "TEXT", "purchase_apr"),
        FieldMap("aprs_json", "$.aprs", "TEXT", "json_list"),
    ),
    context=_CONTEXT,
)

# One field list for every loan object (rebuild has one map per table).
_LOAN_FIELDS: Final = (
    _ACCOUNT,
    FieldMap(
        "origination_principal_minor",
        "$.origination_principal_amount",
        "INTEGER",
        "decimal_to_minor",
    ),
    FieldMap("interest_rate_percent", "$", "TEXT", "loan_rate"),
    FieldMap("next_payment_due_date", "$.next_payment_due_date", "TEXT", "text"),
    FieldMap("next_payment_amount_minor", "$", "INTEGER", "loan_next_payment_minor"),
    FieldMap("last_payment_amount_minor", "$.last_payment_amount", "INTEGER", "decimal_to_minor"),
    FieldMap("last_payment_date", "$.last_payment_date", "TEXT", "text"),
    FieldMap("payoff_date", "$", "TEXT", "loan_payoff_date"),
    FieldMap("ytd_interest_paid_minor", "$.ytd_interest_paid", "INTEGER", "decimal_to_minor"),
    FieldMap("ytd_principal_paid_minor", "$.ytd_principal_paid", "INTEGER", "decimal_to_minor"),
)


def _loan_table(rows_path: str) -> TableMap:
    return table_map("liabilities_loans", rows_path, ("account_id",), _LOAN_FIELDS, _LOAN_CONTEXT)


MORTGAGE_TABLE = _loan_table("$.liabilities.mortgage[*]")
STUDENT_TABLE = _loan_table("$.liabilities.student[*]")
LOAN_TABLE = _loan_table("$.liabilities.loan[*]")
LINE_OF_CREDIT_TABLE = _loan_table("$.liabilities.line_of_credit[*]")

# Loan kind by liabilities key, or (None) by the account's subtype.
_LOAN_KIND: Final[Mapping[TableMap, str | None]] = {
    MORTGAGE_TABLE: "mortgage",
    STUDENT_TABLE: "student",
    LOAN_TABLE: None,
    LINE_OF_CREDIT_TABLE: None,
}
_SUBTYPE_KIND: Final = {
    "mortgage": "mortgage",
    "student": "student",
    "auto": "auto",
    "personal": "personal",
    "home equity": "home_equity",
    # A plain line of credit is not secured on a home: "other" (the schema's allowed
    # values have no line-of-credit kind; review R5).
    "line of credit": "other",
}


def _ctx_for(
    base: Mapping[str, Any],
    accounts: Mapping[str, Mapping[str, Any]],
    kind: str | None,
    obj: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Currency from the liability's account; loan kind from the key or the subtype."""
    acct = accounts.get(str(obj.get("account_id"))) or {}
    bal = acct.get("balances") or {}
    ctx = dict(base) | resolve_currency(
        bal.get("iso_currency_code"), bal.get("unofficial_currency_code")
    )
    ctx["loan_type"] = kind or _SUBTYPE_KIND.get(str(acct.get("subtype")), "other")
    return ctx


class LiabilitiesModule:
    name = "liabilities"
    phase = Phase.DETAIL
    status_label = "product.liabilities"
    default_weight_ms = 1200
    tables: Sequence[TableMap] = (
        CREDIT_TABLE,
        MORTGAGE_TABLE,
        STUDENT_TABLE,
        LOAN_TABLE,
        LINE_OF_CREDIT_TABLE,
    )
    # Consent for liabilities is fixed at link time (rule 7); without it, stop calling.
    errors: Mapping[str, ErrorAction] = {"ADDITIONAL_CONSENT_REQUIRED": ErrorAction.NOT_APPLICABLE}

    def __init__(self, clock: Clock = local_now) -> None:
        self._clock = clock

    def due(self, item: ItemContext, ctx: DueContext) -> bool:
        return state_allows(item, ctx) and (ctx.sync_now or first_run_today(item, ctx))

    def fetch(
        self,
        provider: ConnectionProvider,
        item: ItemContext,
        should_cancel: Callable[[], bool],
        on_page: Callable[[int, bool], None],
    ) -> list[RawResponse]:
        resp = provider.get_liabilities(item.access_token)
        on_page(1, False)
        return [resp]

    def normalize(self, item: ItemContext, raw: list[RawResponse]) -> NormalizedBatch:
        batch = NormalizedBatch(product=self.name, raw=list(raw))
        now = self._clock()
        credit: list[Mapping[str, Any]] = []
        loans: list[Mapping[str, Any]] = []
        excluded = item.excluded_account_ids
        for resp in raw:
            accounts = {str(a.get("account_id")): a for a in resp.data.get("accounts") or ()}
            base = base_ctx(item, resp, now)
            credit += build_rows(
                CREDIT_TABLE, resp, partial(_ctx_for, base, accounts, None), excluded
            )
            for table, kind in _LOAN_KIND.items():
                loans += build_rows(table, resp, partial(_ctx_for, base, accounts, kind), excluded)
        batch.rows = {"liabilities_credit": credit, "liabilities_loans": loans}
        batch.unknown_fields = unknown_fields(raw)
        return batch


__all__ = [
    "CREDIT_TABLE",
    "LINE_OF_CREDIT_TABLE",
    "LOAN_TABLE",
    "MORTGAGE_TABLE",
    "STUDENT_TABLE",
    "LiabilitiesModule",
]
