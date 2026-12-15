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
    RAW_FIELDS,
    Clock,
    base_ctx,
    build_rows,
    first_run_today,
    local_now,
    resolve_currency,
    state_allows,
    unknown_fields,
)

_SNAPSHOT = (
    FieldMap("account_id", "$.account_id", "TEXT", "text", required=True),
    FieldMap("as_of_date", "@as_of_date", "TEXT", required=True),
)
_CURRENCY = (
    FieldMap("currency", "@currency", "TEXT", required=True),
    FieldMap("currency_exponent", "@currency_exponent", "INTEGER", required=True),
)

CREDIT_TABLE = TableMap(
    table="liabilities_credit",
    rows_path="$.liabilities.credit[*]",
    key=("account_id", "as_of_date"),
    fields=(
        *_SNAPSHOT,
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
        FieldMap("aprs_json", "$.aprs", "TEXT", "json_text"),
        *_CURRENCY,
        *RAW_FIELDS,
    ),
)


def _loan_table(rows_path: str, rate: str, next_amount: str, payoff: str) -> TableMap:
    return TableMap(
        table="liabilities_loans",
        rows_path=rows_path,
        key=("account_id", "as_of_date"),
        fields=(
            *_SNAPSHOT,
            FieldMap("loan_type", "@loan_type", "TEXT", required=True),
            FieldMap(
                "origination_principal_minor",
                "$.origination_principal_amount",
                "INTEGER",
                "decimal_to_minor",
            ),
            FieldMap("interest_rate_percent", rate, "TEXT", "decimal_text"),
            FieldMap("next_payment_due_date", "$.next_payment_due_date", "TEXT", "text"),
            FieldMap("next_payment_amount_minor", next_amount, "INTEGER", "decimal_to_minor"),
            FieldMap(
                "last_payment_amount_minor", "$.last_payment_amount", "INTEGER", "decimal_to_minor"
            ),
            FieldMap("last_payment_date", "$.last_payment_date", "TEXT", "text"),
            FieldMap("payoff_date", payoff, "TEXT", "text"),
            FieldMap(
                "ytd_interest_paid_minor", "$.ytd_interest_paid", "INTEGER", "decimal_to_minor"
            ),
            FieldMap(
                "ytd_principal_paid_minor", "$.ytd_principal_paid", "INTEGER", "decimal_to_minor"
            ),
            *_CURRENCY,
            *RAW_FIELDS,
        ),
    )


MORTGAGE_TABLE = _loan_table(
    "$.liabilities.mortgage[*]",
    "$.interest_rate.percentage",
    "$.next_monthly_payment",
    "$.maturity_date",
)
STUDENT_TABLE = _loan_table(
    "$.liabilities.student[*]",
    "$.interest_rate_percentage",
    "$.minimum_payment_amount",
    "$.expected_payoff_date",
)
LOAN_TABLE = _loan_table(
    "$.liabilities.loan[*]",
    "$.interest_rate.percentage",
    "$.next_payment_amount",
    "$.maturity_date",
)
LINE_OF_CREDIT_TABLE = _loan_table(
    "$.liabilities.line_of_credit[*]",
    "$.interest_rate.percentage",
    "$.next_payment_amount",
    "$.maturity_date",
)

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
    "line of credit": "home_equity",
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
