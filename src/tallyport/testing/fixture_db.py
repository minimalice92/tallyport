# SPDX-License-Identifier: Apache-2.0
"""Fixture database: a fake encrypted database with realistic Sandbox-style data.

Every lane builds and tests against it until the integration gate (plan: Parallel
execution). It is deterministic for a given seed and `today`, built through the
real migrations, and covers the cases the views must handle:

- three current banks (US and Canadian), plus one archived connection replaced by
  a new link to the same bank (F38), so cutover and continuity are exercised;
- two groups (Personal, Family), USD and CAD accounts (F27);
- pending-to-posted pairs, removals (tombstones), a modified transaction (F21);
- a card payment within one group and a transfer across groups;
- recurring streams with history, card and loan liabilities, holdings and trades;
- a bank needing re-login, category overrides, sync runs, plaid_calls, notices.

    python -m tallyport.testing.fixture_db OUT.sqlcipher [--plain] [--seed N] [--transactions N]

FIXTURE_KEY opens it. It protects only synthetic data and is not a secret.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from tallyport.contracts.provider import PLAID_API_VERSION
from tallyport.money import exponent_for, format_minor, to_minor
from tallyport.storage import migrations
from tallyport.storage.cipher import open_encrypted

FIXTURE_KEY = bytes.fromhex("7a" * 32)  # synthetic data only
DEFAULT_TODAY = dt.date(2026, 12, 1)
OVERLAP_DAYS = 30  # history the new connection re-delivers after Replace
FIXTURE_APP_VERSION = "0.0.0-fixture"


@dataclass(frozen=True)
class Acct:
    account_id: str
    key: str
    item_id: str
    name: str
    type: str
    subtype: str
    mask: str
    group: str
    currency: str
    replaced_by: str | None = None


ITEMS = [
    # item_id, institution_id, name, status, error_code, archived, replaced_by
    (
        "item_platypus_old",
        "ins_109508",
        "First Platypus Bank",
        "archived",
        None,
        True,
        "item_platypus",
    ),
    ("item_platypus", "ins_109508", "First Platypus Bank", "active", None, False, None),
    ("item_tartan", "ins_109511", "Tartan Bank", "active", None, False, None),
    (
        "item_houndstooth",
        "ins_109512",
        "Houndstooth Bank",
        "login_required",
        "ITEM_LOGIN_REQUIRED",
        False,
        None,
    ),
]

ACCOUNTS = [
    Acct(
        "acc_old_chk",
        "acct_checking01",
        "item_platypus_old",
        "Plaid Checking",
        "depository",
        "checking",
        "0000",
        "Personal",
        "USD",
        replaced_by="acc_chk",
    ),
    Acct(
        "acc_old_card",
        "acct_card00001",
        "item_platypus_old",
        "Plaid Credit Card",
        "credit",
        "credit card",
        "3333",
        "Personal",
        "USD",
        replaced_by="acc_card",
    ),
    Acct(
        "acc_chk",
        "acct_checking01",
        "item_platypus",
        "Plaid Checking",
        "depository",
        "checking",
        "0000",
        "Personal",
        "USD",
    ),
    Acct(
        "acc_sav",
        "acct_savings001",
        "item_platypus",
        "Plaid Saving",
        "depository",
        "savings",
        "1111",
        "Personal",
        "USD",
    ),
    Acct(
        "acc_card",
        "acct_card00001",
        "item_platypus",
        "Plaid Credit Card",
        "credit",
        "credit card",
        "3333",
        "Personal",
        "USD",
    ),
    Acct(
        "acc_fam",
        "acct_family0001",
        "item_tartan",
        "Plaid Checking",
        "depository",
        "checking",
        "4444",
        "Family",
        "USD",
    ),
    Acct(
        "acc_mort",
        "acct_mortgage01",
        "item_tartan",
        "Plaid Mortgage",
        "loan",
        "mortgage",
        "8888",
        "Family",
        "USD",
    ),
    Acct(
        "acc_ira",
        "acct_ira0000001",
        "item_tartan",
        "Plaid IRA",
        "investment",
        "ira",
        "5555",
        "Personal",
        "USD",
    ),
    Acct(
        "acc_cad",
        "acct_chequing01",
        "item_houndstooth",
        "Plaid Chequing",
        "depository",
        "checking",
        "9999",
        "Personal",
        "CAD",
    ),
]

MERCHANTS = [
    # merchant, primary, detailed, low, high (dollars), channel
    ("Whole Grain Market", "FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES", 18, 160, "in store"),
    ("Corner Bistro", "FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT", 12, 85, "in store"),
    ("Bean There Coffee", "FOOD_AND_DRINK", "FOOD_AND_DRINK_COFFEE", 3, 9, "in store"),
    ("Fuel Stop", "TRANSPORTATION", "TRANSPORTATION_GAS", 25, 70, "in store"),
    ("City Transit", "TRANSPORTATION", "TRANSPORTATION_PUBLIC_TRANSIT", 2, 6, "in store"),
    (
        "Online Books",
        "GENERAL_MERCHANDISE",
        "GENERAL_MERCHANDISE_BOOKSTORES_AND_NEWSSTANDS",
        9,
        45,
        "online",
    ),
    ("Home Goods Co", "HOME_IMPROVEMENT", "HOME_IMPROVEMENT_HARDWARE", 10, 220, "in store"),
    ("Pharmacy Plus", "MEDICAL", "MEDICAL_PHARMACIES_AND_SUPPLEMENTS", 6, 60, "in store"),
]

RECURRING = [
    # merchant, primary, detailed, monthly amount, account, direction, day
    (
        "StreamFlix",
        "ENTERTAINMENT",
        "ENTERTAINMENT_TV_AND_MOVIES",
        "15.99",
        "acc_card",
        "outflow",
        5,
    ),
    (
        "Gym Central",
        "PERSONAL_CARE",
        "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS",
        "45.00",
        "acc_chk",
        "outflow",
        1,
    ),
    (
        "Power Utility",
        "RENT_AND_UTILITIES",
        "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY",
        "92.40",
        "acc_fam",
        "outflow",
        12,
    ),
    ("Acme Payroll", "INCOME", "INCOME_WAGES", "3150.00", "acc_chk", "inflow", 15),
    (
        "Mortgage Servicer",
        "LOAN_PAYMENTS",
        "LOAN_PAYMENTS_MORTGAGE_PAYMENT",
        "1890.00",
        "acc_fam",
        "outflow",
        1,
    ),
]


def _iso(ts: dt.datetime) -> str:
    return ts.astimezone(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _display(code: str) -> str:
    return code.replace("_", " ").capitalize()


class Builder:
    def __init__(self, conn: Any, seed: int, today: dt.date, n_transactions: int) -> None:
        self.c = conn
        self.rng = random.Random(seed)
        self.today = today
        self.n = n_transactions
        self.accts = {a.account_id: a for a in ACCOUNTS}
        self.cutover = today - dt.timedelta(days=120)  # new Platypus link: history from here
        self.txn_seq = 0
        self.codes: set[tuple[str, str]] = set()
        self.run_ids: list[int] = []

    # --- helpers -----------------------------------------------------------------------
    def ins(self, table: str, row: dict[str, Any]) -> None:
        cols = ", ".join(row)
        qs = ", ".join("?" for _ in row)
        self.c.execute(f"INSERT INTO {table} ({cols}) VALUES ({qs})", list(row.values()))  # noqa: S608

    def run_for(self, day: dt.date) -> int:
        """Runs are daily; data dated `day` was added by the run of that day (or the first)."""
        idx = max(0, min(len(self.run_ids) - 1, (day - self.first_run_day).days))
        return self.run_ids[idx]

    def money(self, amount: str | Decimal, currency: str) -> int:
        return to_minor(Decimal(amount), exponent_for(currency))

    def raw(self, obj: dict[str, Any]) -> dict[str, Any]:
        return {
            "plaid_json": json.dumps(obj, sort_keys=True),
            "plaid_api_version": PLAID_API_VERSION,
        }

    # --- build ---------------------------------------------------------------------------
    def build(self) -> None:
        self.runs()
        self.groups_items_accounts()
        self.transactions()
        self.balances()
        self.liabilities()
        self.recurring()
        self.relink_overlap()
        self.investments()
        self.user_data()
        self.taxonomy()
        self.operational()

    def runs(self) -> None:
        self.first_run_day = self.today - dt.timedelta(days=60)
        for i in range(61):
            day = self.first_run_day + dt.timedelta(days=i)
            start = dt.datetime.combine(day, dt.time(6, 0), dt.UTC)
            cur = self.c.execute(
                "INSERT INTO sync_runs (trigger, started_at, finished_at, result, refresh,"
                " app_version)"
                " VALUES (?,?,?,?,0,?)",
                (
                    "fixture" if i == 0 else "schedule",
                    _iso(start),
                    _iso(start + dt.timedelta(seconds=7)),
                    "ok" if i < 60 else "needs_user",
                    FIXTURE_APP_VERSION,
                ),
            )
            self.run_ids.append(int(cur.lastrowid))

    def groups_items_accounts(self) -> None:
        self.ins(
            "account_groups",
            {
                "name": "Family",
                "sort_order": 1,
                "created_at": _iso(dt.datetime.combine(self.first_run_day, dt.time(), dt.UTC)),
            },
        )
        first = self.run_ids[0]
        last = self.run_ids[-1]
        linked_old = dt.datetime.combine(self.today - dt.timedelta(days=700), dt.time(9), dt.UTC)
        linked_new = dt.datetime.combine(self.cutover, dt.time(9), dt.UTC)
        for item_id, ins_id, name, status, err, archived, _repl in ITEMS:
            linked = linked_old if item_id != "item_platypus" else linked_new
            obj = {
                "item": {
                    "item_id": item_id,
                    "institution_id": ins_id,
                    "institution_name": name,
                    "error": {"error_code": err} if err else None,
                    "consent_expiration_time": None,
                    "update_type": "background",
                },
                "status": {"transactions": {"last_successful_update": _iso(linked)}},
            }
            self.ins(
                "items",
                {
                    "item_id": item_id,
                    "provider": "direct",
                    "plaid_env": "sandbox",
                    "institution_id": ins_id,
                    "institution_name": name,
                    "status": status,
                    "error_code": err,
                    "error_request_id": "req_fixture_1" if err else None,
                    "update_type": "user_present_required" if err else "background",
                    "consent_expires_at": None,
                    "cursor": None if archived else f"cursor-{item_id}",
                    "transactions_update_status": "HISTORICAL_UPDATE_COMPLETE",
                    "last_successful_update": _iso(
                        dt.datetime.combine(self.today, dt.time(5), dt.UTC)
                    ),
                    "last_failed_update": _iso(dt.datetime.combine(self.today, dt.time(5), dt.UTC))
                    if err
                    else None,
                    "last_synced_at": None
                    if archived
                    else _iso(
                        dt.datetime.combine(
                            self.today - dt.timedelta(days=1 if err else 0), dt.time(6), dt.UTC
                        )
                    ),
                    "linked_at": _iso(linked),
                    "replaced_by_item_id": None,
                    "archived_at": _iso(linked_new) if archived else None,
                    **self.raw(obj),
                    "added_run_id": first,
                    "changed_run_id": last if err else first,
                },
            )
            for product in ("transactions", "liabilities", "investments", "recurring"):
                state = "active"
                if product == "investments" and item_id != "item_tartan":
                    state = "not_applicable"
                if product == "liabilities" and item_id == "item_houndstooth":
                    state = "not_applicable"
                self.ins(
                    "item_products",
                    {
                        "item_id": item_id,
                        "product": product,
                        "status": state,
                        "last_success_at": None,
                        "last_error_code": None,
                        "updated_at": _iso(linked),
                    },
                )
        self.c.execute(
            "UPDATE items SET replaced_by_item_id = 'item_platypus'"
            " WHERE item_id = 'item_platypus_old'"
        )
        seen: set[str] = set()
        for a in ACCOUNTS:
            if a.key not in seen:
                seen.add(a.key)
                nick = {"acct_checking01": "Everyday checking", "acct_family0001": "Household"}.get(
                    a.key, a.name
                )
                self.ins(
                    "account_keys",
                    {
                        "account_key": a.key,
                        "nickname": nick,
                        "account_group": a.group,
                        "included": 1,
                        "created_at": _iso(linked_old),
                    },
                )
        for a in sorted(ACCOUNTS, key=lambda x: x.replaced_by is not None):
            obj = {
                "account_id": a.account_id,
                "name": a.name,
                "official_name": None,
                "mask": a.mask,
                "type": a.type,
                "subtype": a.subtype,
            }
            self.ins(
                "accounts",
                {
                    "account_id": a.account_id,
                    "account_key": a.key,
                    "item_id": a.item_id,
                    "name": a.name,
                    "official_name": None,
                    "mask": a.mask,
                    "type": a.type,
                    "subtype": a.subtype,
                    "replaced_by_account_id": a.replaced_by,
                    "closed_at": None,
                    **self.raw(obj),
                    "added_run_id": first,
                    "changed_run_id": first,
                },
            )

    def txn(
        self,
        account_id: str,
        day: dt.date,
        name: str,
        merchant: str | None,
        amount: str,
        primary: str,
        detailed: str,
        channel: str = "other",
        pending: bool = False,
        pending_id: str | None = None,
        removed: bool = False,
    ) -> str:
        a = self.accts[account_id]
        self.txn_seq += 1
        tid = f"txn_{self.txn_seq:06d}"
        self.codes.add((primary, detailed))
        minor = self.money(amount, a.currency)
        obj = {
            "transaction_id": tid,
            "account_id": account_id,
            "date": day.isoformat(),
            "name": name,
            "merchant_name": merchant,
            "amount": amount,
            "iso_currency_code": a.currency,
            "unofficial_currency_code": None,
            "pending": pending,
            "pending_transaction_id": pending_id,
            "personal_finance_category": {
                "primary": primary,
                "detailed": detailed,
                "confidence_level": "VERY_HIGH",
                "version": "v2",
            },
            "payment_channel": channel,
            "original_description": name.upper(),
        }
        run = self.run_for(day)
        self.ins(
            "transactions",
            {
                "transaction_id": tid,
                "account_id": account_id,
                "date": day.isoformat(),
                "datetime": None,
                "authorized_date": day.isoformat(),
                "authorized_datetime": None,
                "name": name,
                "merchant_name": merchant,
                "merchant_entity_id": None,
                "original_description": name.upper(),
                "amount_minor": minor,
                "currency": a.currency,
                "currency_exponent": exponent_for(a.currency),
                "iso_currency_code": a.currency,
                "unofficial_currency_code": None,
                "pending": int(pending),
                "pending_transaction_id": pending_id,
                "category_primary": primary,
                "category_detailed": detailed,
                "category_confidence": "VERY_HIGH",
                "category_taxonomy_version": "v2",
                "counterparty_name": merchant,
                "counterparty_entity_id": None,
                "payment_channel": channel,
                "removed_at": _iso(
                    dt.datetime.combine(day + dt.timedelta(days=2), dt.time(6), dt.UTC)
                )
                if removed
                else None,
                "removed_run_id": self.run_for(day + dt.timedelta(days=2)) if removed else None,
                **self.raw(obj),
                "added_run_id": run,
                "changed_run_id": run,
            },
        )
        return tid

    def days(self, start: dt.date, end: dt.date) -> Iterator[dt.date]:
        d = start
        while d <= end:
            yield d
            d += dt.timedelta(days=1)

    def transactions(self) -> None:
        start = self.today - dt.timedelta(days=730)
        spend_accounts = ["acc_chk", "acc_card", "acc_fam", "acc_cad"]
        for _ in range(self.n):
            day = start + dt.timedelta(days=self.rng.randrange(0, 731))
            acct = self.rng.choice(spend_accounts)
            if acct in ("acc_chk", "acc_card"):  # replaced connection: old before cutover
                acct = (
                    acct
                    if day >= self.cutover
                    else ("acc_old_chk" if acct == "acc_chk" else "acc_old_card")
                )
            m, p, dcode, lo, hi, ch = self.rng.choice(MERCHANTS)
            cents = self.rng.randrange(lo * 100, hi * 100)
            self.txn(acct, day, m, m, f"{cents // 100}.{cents % 100:02d}", p, dcode, ch)
        # Overlap after Replace: the old connection also holds 5 days past the cutover;
        # views must drop them.
        for i in range(5):
            self.txn(
                "acc_old_chk",
                self.cutover + dt.timedelta(days=i),
                "Overlap duplicate",
                "Whole Grain Market",
                "10.00",
                "FOOD_AND_DRINK",
                "FOOD_AND_DRINK_GROCERIES",
            )
        # Monthly: card payment within Personal (both legs), and a transfer
        # Personal -> Family (across groups).
        for mstart in self._months(start):
            day = mstart.replace(day=20)
            if day > self.today:
                continue
            chk = "acc_chk" if day >= self.cutover else "acc_old_chk"
            card = "acc_card" if day >= self.cutover else "acc_old_card"
            self.txn(
                chk,
                day,
                "Payment to credit card",
                None,
                "400.00",
                "LOAN_PAYMENTS",
                "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",
            )
            self.txn(
                card,
                day + dt.timedelta(days=1),
                "Payment received",
                None,
                "-400.00",
                "TRANSFER_IN",
                "TRANSFER_IN_ACCOUNT_TRANSFER",
            )
            self.txn(
                chk,
                day,
                "Transfer to household",
                None,
                "600.00",
                "TRANSFER_OUT",
                "TRANSFER_OUT_ACCOUNT_TRANSFER",
            )
            self.txn(
                "acc_fam",
                day,
                "Transfer from personal",
                None,
                "-600.00",
                "TRANSFER_IN",
                "TRANSFER_IN_ACCOUNT_TRANSFER",
            )
        # Pending -> posted: the pending row is a tombstone; the posted one names it.
        for i in range(3):
            day = self.today - dt.timedelta(days=6 + i)
            pid = self.txn(
                "acc_card",
                day,
                "Fuel Stop",
                "Fuel Stop",
                "40.00",
                "TRANSPORTATION",
                "TRANSPORTATION_GAS",
                pending=True,
                removed=True,
            )
            self.txn(
                "acc_card",
                day + dt.timedelta(days=2),
                "Fuel Stop",
                "Fuel Stop",
                "43.17",
                "TRANSPORTATION",
                "TRANSPORTATION_GAS",
                pending_id=pid,
            )
        # Still pending, and a hold that never posts (removed, no twin).
        self.txn(
            "acc_chk",
            self.today,
            "Corner Bistro",
            "Corner Bistro",
            "31.50",
            "FOOD_AND_DRINK",
            "FOOD_AND_DRINK_RESTAURANT",
            pending=True,
        )
        self.txn(
            "acc_card",
            self.today - dt.timedelta(days=9),
            "Hotel hold",
            "Harbor Hotel",
            "150.00",
            "TRAVEL",
            "TRAVEL_LODGING",
            pending=True,
            removed=True,
        )
        # A modified transaction (recategorized by Plaid in a later run).
        self.c.execute(
            "UPDATE transactions SET changed_run_id = ?, category_detailed = "
            "'FOOD_AND_DRINK_OTHER_FOOD_AND_DRINK' WHERE transaction_id = ("
            "SELECT transaction_id FROM transactions WHERE account_id = 'acc_chk' "
            "AND removed_at IS NULL ORDER BY date DESC LIMIT 1 OFFSET 3)",
            (self.run_ids[-2],),
        )
        self.codes.add(("FOOD_AND_DRINK", "FOOD_AND_DRINK_OTHER_FOOD_AND_DRINK"))

    def relink_overlap(self) -> None:
        """A real re-link brings history: the new connection re-delivers the old
        connection's last 30 days under new transaction IDs. Views must show each once."""
        window = self.cutover - dt.timedelta(days=OVERLAP_DAYS)
        for old, new in (("acc_old_chk", "acc_chk"), ("acc_old_card", "acc_card")):
            rows = self.c.execute(
                "SELECT date, name, merchant_name, amount_minor, category_primary,"
                " category_detailed, payment_channel FROM transactions WHERE account_id = ?"
                " AND date >= ? AND date < ? AND removed_at IS NULL AND pending = 0"
                " AND name <> 'Overlap duplicate' ORDER BY transaction_id",
                (old, window.isoformat(), self.cutover.isoformat()),
            ).fetchall()
            for day, name, merchant, minor, primary, detailed, channel in rows:
                amount = format_minor(minor, 2)
                self.txn(
                    new,
                    dt.date.fromisoformat(day),
                    name,
                    merchant,
                    amount,
                    primary,
                    detailed,
                    channel,
                )

    def _months(self, start: dt.date) -> Iterator[dt.date]:
        d = start.replace(day=1)
        while d <= self.today:
            yield d
            d = (d + dt.timedelta(days=32)).replace(day=1)

    def balances(self) -> None:
        current = {
            "acc_chk": 482113,
            "acc_sav": 1250000,
            "acc_card": 61238,
            "acc_fam": 230456,
            "acc_mort": 31245000,
            "acc_ira": 2145150,
            "acc_cad": 91020,
            "acc_old_chk": 401000,
            "acc_old_card": 50000,
        }
        for a in ACCOUNTS:
            if a.replaced_by:  # old connection: daily until the cutover, overlapping two days
                days = list(
                    self.days(
                        self.cutover - dt.timedelta(days=30), self.cutover + dt.timedelta(days=1)
                    )
                )
            else:
                days = list(self.days(self.today - dt.timedelta(days=89), self.today))
            for i, day in enumerate(days):
                cur = (
                    current[a.account_id] + self.rng.randrange(-5000, 5000) * (len(days) - i) // 10
                )
                limit = 500000 if a.type == "credit" else None
                avail = (
                    None
                    if a.type in ("loan", "investment")
                    else ((limit - cur) if limit is not None else cur)
                )
                obj = {
                    "account_id": a.account_id,
                    "balances": {
                        "current": str(Decimal(cur).scaleb(-2)),
                        "available": None if avail is None else str(Decimal(avail).scaleb(-2)),
                        "limit": None if limit is None else str(Decimal(limit).scaleb(-2)),
                        "iso_currency_code": a.currency,
                    },
                }
                self.ins(
                    "balances",
                    {
                        "account_id": a.account_id,
                        "as_of_date": day.isoformat(),
                        "fetched_at": _iso(dt.datetime.combine(day, dt.time(6), dt.UTC)),
                        "current_minor": cur,
                        "available_minor": avail,
                        "limit_minor": limit,
                        "currency": a.currency,
                        "currency_exponent": exponent_for(a.currency),
                        **self.raw(obj),
                        "added_run_id": self.run_for(day),
                        "changed_run_id": self.run_for(day),
                    },
                )

    def liabilities(self) -> None:
        for k, day in enumerate(
            [self.today - dt.timedelta(days=40), self.today - dt.timedelta(days=10)]
        ):
            obj = {
                "account_id": "acc_card",
                "last_statement_balance": "612.38",
                "minimum_payment_amount": "35.00",
            }
            self.ins(
                "liabilities_credit",
                {
                    "account_id": "acc_card",
                    "as_of_date": day.isoformat(),
                    "statement_balance_minor": 55120 + k * 6118,
                    "statement_issue_date": (day - dt.timedelta(days=3)).isoformat(),
                    "minimum_payment_minor": 3500,
                    "next_payment_due_date": (day + dt.timedelta(days=22)).isoformat(),
                    "last_payment_amount_minor": 40000,
                    "last_payment_date": (day - dt.timedelta(days=12)).isoformat(),
                    "is_overdue": 0,
                    "purchase_apr_percent": "24.99",
                    "aprs_json": json.dumps(
                        [{"apr_type": "purchase_apr", "apr_percentage": "24.99"}]
                    ),
                    "currency": "USD",
                    "currency_exponent": 2,
                    **self.raw(obj),
                    "added_run_id": self.run_for(day),
                    "changed_run_id": self.run_for(day),
                },
            )
        day = self.today - dt.timedelta(days=10)
        self.ins(
            "liabilities_loans",
            {
                "account_id": "acc_mort",
                "as_of_date": day.isoformat(),
                "loan_type": "mortgage",
                "origination_principal_minor": 42500000,
                "interest_rate_percent": "6.125",
                "next_payment_due_date": (self.today.replace(day=1) + dt.timedelta(days=32))
                .replace(day=1)
                .isoformat(),
                "next_payment_amount_minor": 189000,
                "last_payment_amount_minor": 189000,
                "last_payment_date": self.today.replace(day=1).isoformat(),
                "payoff_date": "2049-06-01",
                "ytd_interest_paid_minor": 1830000,
                "ytd_principal_paid_minor": 438000,
                "currency": "USD",
                "currency_exponent": 2,
                **self.raw({"account_id": "acc_mort", "interest_rate": {"percentage": "6.25"}}),
                "added_run_id": self.run_for(day),
                "changed_run_id": self.run_for(day),
            },
        )

    def recurring(self) -> None:
        for n, (m, p, dcode, amount, acct, direction, dom) in enumerate(RECURRING):
            sid = f"stream_{n + 1:03d}"
            signed = amount if direction == "outflow" else f"-{amount}"
            minor = self.money(signed, "USD")
            ids = []
            for mstart in self._months(self.today - dt.timedelta(days=400)):
                day = mstart.replace(day=dom)
                if day > self.today:
                    continue
                a = (
                    acct
                    if day >= self.cutover or acct not in ("acc_chk", "acc_card")
                    else ("acc_old_chk" if acct == "acc_chk" else "acc_old_card")
                )
                ids.append(self.txn(a, day, m, m, signed, p, dcode))
            first_seen = dt.datetime.combine(self.first_run_day, dt.time(6), dt.UTC)
            changed = n == 0  # StreamFlix raised its price: history shows the change
            obj = {
                "stream_id": sid,
                "merchant_name": m,
                "frequency": "MONTHLY",
                "average_amount": {"amount": signed},
            }
            self.ins(
                "recurring_streams",
                {
                    "stream_id": sid,
                    "item_id": self.accts[acct].item_id,
                    "account_id": acct,
                    "direction": direction,
                    "merchant_name": m,
                    "description": m.upper(),
                    "category_primary": p,
                    "category_detailed": dcode,
                    "frequency": "MONTHLY",
                    "average_amount_minor": minor,
                    "last_amount_minor": minor,
                    "currency": "USD",
                    "currency_exponent": 2,
                    "first_date": (self.today - dt.timedelta(days=400)).isoformat(),
                    "last_date": self.today.replace(day=min(dom, self.today.day)).isoformat(),
                    "predicted_next_date": (self.today.replace(day=1) + dt.timedelta(days=32))
                    .replace(day=dom)
                    .isoformat(),
                    "status": "MATURE",
                    "is_active": 1,
                    "transaction_ids_json": json.dumps(ids[-12:]),
                    "first_seen_at": _iso(first_seen),
                    "last_changed_at": _iso(first_seen + dt.timedelta(days=45 if changed else 0)),
                    **self.raw(obj),
                    "added_run_id": self.run_ids[0],
                    "changed_run_id": self.run_ids[45] if changed else self.run_ids[0],
                },
            )
            versions = [(self.run_ids[0], minor - (200 if changed else 0))]
            if changed:
                versions.append((self.run_ids[45], minor))
            for run, amt in versions:
                self.ins(
                    "recurring_stream_history",
                    {
                        "stream_id": sid,
                        "seen_run_id": run,
                        "seen_at": _iso(first_seen),
                        "average_amount_minor": amt,
                        "last_amount_minor": amt,
                        "currency": "USD",
                        "currency_exponent": 2,
                        "frequency": "MONTHLY",
                        "status": "MATURE",
                        "is_active": 1,
                        "predicted_next_date": None,
                    },
                )
        # The old connection's copy of StreamFlix stays "active" forever (never re-synced
        # after Replace): v_recurring must not show it next to the new one.
        self.ins(
            "recurring_streams",
            {
                "stream_id": "stream_old_conn",
                "item_id": "item_platypus_old",
                "account_id": "acc_old_card",
                "direction": "outflow",
                "merchant_name": "StreamFlix",
                "description": "STREAMFLIX",
                "category_primary": "ENTERTAINMENT",
                "category_detailed": "ENTERTAINMENT_TV_AND_MOVIES",
                "frequency": "MONTHLY",
                "average_amount_minor": 1399,
                "last_amount_minor": 1399,
                "currency": "USD",
                "currency_exponent": 2,
                "first_date": "2025-01-05",
                "last_date": self.cutover.isoformat(),
                "predicted_next_date": None,
                "status": "MATURE",
                "is_active": 1,
                "transaction_ids_json": "[]",
                "first_seen_at": _iso(dt.datetime.combine(self.first_run_day, dt.time(6), dt.UTC)),
                "last_changed_at": _iso(
                    dt.datetime.combine(self.first_run_day, dt.time(6), dt.UTC)
                ),
                **self.raw({"stream_id": "stream_old_conn"}),
                "added_run_id": self.run_ids[0],
                "changed_run_id": self.run_ids[0],
            },
        )
        # A tombstoned stream (inactive): must not appear in v_recurring.
        self.ins(
            "recurring_streams",
            {
                "stream_id": "stream_old",
                "item_id": "item_platypus",
                "account_id": "acc_card",
                "direction": "outflow",
                "merchant_name": "Old Magazine",
                "description": "OLD MAGAZINE",
                "category_primary": "ENTERTAINMENT",
                "category_detailed": "ENTERTAINMENT_OTHER_ENTERTAINMENT",
                "frequency": "MONTHLY",
                "average_amount_minor": 799,
                "last_amount_minor": 799,
                "currency": "USD",
                "currency_exponent": 2,
                "first_date": "2025-01-03",
                "last_date": "2025-09-03",
                "predicted_next_date": None,
                "status": "TOMBSTONED",
                "is_active": 0,
                "transaction_ids_json": "[]",
                "first_seen_at": _iso(dt.datetime.combine(self.first_run_day, dt.time(6), dt.UTC)),
                "last_changed_at": _iso(
                    dt.datetime.combine(self.first_run_day, dt.time(6), dt.UTC)
                ),
                **self.raw({"stream_id": "stream_old"}),
                "added_run_id": self.run_ids[0],
                "changed_run_id": self.run_ids[0],
            },
        )

    def investments(self) -> None:
        secs = [
            ("sec_vti", "Total Market ETF", "VTI", "etf", "289.41"),
            ("sec_bnd", "Total Bond ETF", "BND", "etf", "72.18"),
            ("sec_cash", "Money Market", None, "cash", "1.00"),
        ]
        for sid, name, tick, typ, price in secs:
            self.ins(
                "securities",
                {
                    "security_id": sid,
                    "name": name,
                    "ticker_symbol": tick,
                    "type": typ,
                    "is_cash_equivalent": int(typ == "cash"),
                    "close_price": price,
                    "close_price_as_of": self.today.isoformat(),
                    "currency": "USD",
                    **self.raw({"security_id": sid, "close_price": price}),
                    "added_run_id": self.run_ids[0],
                    "changed_run_id": self.run_ids[-1],
                },
            )
        qty = {
            "sec_vti": Decimal("41.2"),
            "sec_bnd": Decimal("120.5"),
            "sec_cash": Decimal("830.12"),
        }
        for back in (1, 0):
            day = self.today - dt.timedelta(days=back)
            for sid, _, _, _, price in secs:
                value = to_minor((qty[sid] * Decimal(price)).quantize(Decimal("0.01")), 2)
                self.ins(
                    "investment_holdings",
                    {
                        "account_id": "acc_ira",
                        "security_id": sid,
                        "as_of_date": day.isoformat(),
                        "quantity": str(qty[sid]),
                        "institution_price": price,
                        "institution_price_as_of": day.isoformat(),
                        "institution_value_minor": value,
                        "cost_basis_minor": value * 9 // 10,
                        "currency": "USD",
                        "currency_exponent": 2,
                        **self.raw({"security_id": sid, "quantity": str(qty[sid])}),
                        "added_run_id": self.run_for(day),
                        "changed_run_id": self.run_for(day),
                    },
                )
        for i in range(24):
            day = self.today - dt.timedelta(days=30 * i + 3)
            self.ins(
                "investment_transactions",
                {
                    "investment_transaction_id": f"inv_{i:03d}",
                    "account_id": "acc_ira",
                    "security_id": "sec_vti",
                    "date": day.isoformat(),
                    "name": "BUY Total Market ETF",
                    "type": "buy",
                    "subtype": "buy",
                    "quantity": "1.5",
                    "price": "280.00",
                    "amount_minor": 42000,
                    "fees_minor": 0,
                    "currency": "USD",
                    "currency_exponent": 2,
                    "removed_at": None,
                    "removed_run_id": None,
                    **self.raw({"investment_transaction_id": f"inv_{i:03d}", "amount": "420.00"}),
                    "added_run_id": self.run_for(day),
                    "changed_run_id": self.run_for(day),
                },
            )

    def user_data(self) -> None:
        stamp = _iso(dt.datetime.combine(self.today, dt.time(7), dt.UTC))
        self.ins(
            "connection_settings",
            {"item_id": "item_tartan", "nickname": "Family login", "updated_at": stamp},
        )
        self.ins(
            "resync_markers",
            {
                "created_at": _iso(dt.datetime.combine(self.cutover, dt.time(9), dt.UTC)),
                "reason": "replace",
                "account_key": "acct_checking01",
                "run_id": self.run_for(self.cutover),
            },
        )
        now = _iso(dt.datetime.combine(self.today, dt.time(7), dt.UTC))
        self.ins(
            "category_overrides",
            {
                "transaction_id": None,
                "merchant": "Online Books",
                "category_primary": "ENTERTAINMENT",
                "category_detailed": "ENTERTAINMENT_OTHER_ENTERTAINMENT",
                "created_at": now,
            },
        )
        tid = self.c.execute(
            "SELECT transaction_id FROM transactions WHERE merchant_name = "
            "'Home Goods Co' AND removed_at IS NULL ORDER BY date DESC LIMIT 1"
        ).fetchone()[0]
        self.ins(
            "category_overrides",
            {
                "transaction_id": tid,
                "merchant": None,
                "category_primary": "GENERAL_MERCHANDISE",
                "category_detailed": "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE",
                "created_at": now,
            },
        )
        self.codes.add(("ENTERTAINMENT", "ENTERTAINMENT_OTHER_ENTERTAINMENT"))
        self.codes.add(("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE"))
        for key, value in [
            ("schedule.times", ["00:00", "06:00", "12:00", "18:00"]),
            ("internal.client_user_id", "00000000-0000-4000-8000-000000000000"),
        ]:
            self.ins("settings", {"key": key, "value_json": json.dumps(value), "updated_at": now})

    def taxonomy(self) -> None:
        for primary, detailed in sorted(self.codes):
            short = detailed[len(primary) + 1 :] if detailed.startswith(primary + "_") else detailed
            self.ins(
                "category_taxonomy",
                {
                    "version": "v2",
                    "detailed": detailed,
                    "primary_code": primary,
                    "display_name": _display(short),
                    "primary_display_name": _display(primary),
                },
            )

    def operational(self) -> None:
        last = self.run_ids[-1]
        for item_id, *_rest in ITEMS[1:]:
            failed = item_id == "item_houndstooth"
            ts = _iso(dt.datetime.combine(self.today, dt.time(6), dt.UTC))
            self.ins(
                "sync_run_items",
                {
                    "run_id": last,
                    "item_id": item_id,
                    "result": "needs_user" if failed else "ok",
                    "phase": "fresh" if failed else "done",
                    "added": 0 if failed else 3,
                    "modified": 0,
                    "removed": 0,
                    "error_code": "ITEM_LOGIN_REQUIRED" if failed else None,
                    "request_id": "req_fixture_1" if failed else None,
                    "started_at": ts,
                    "finished_at": ts,
                },
            )
            for ep in ("/item/get", "/accounts/get", "/transactions/sync"):
                self.ins(
                    "plaid_calls",
                    {
                        "run_id": last,
                        "item_id": item_id,
                        "endpoint": ep,
                        "request_id": f"req_{item_id}_{ep.strip('/').replace('/', '_')}",
                        "error_code": "ITEM_LOGIN_REQUIRED"
                        if failed and ep == "/item/get"
                        else None,
                        "http_status": 400 if failed and ep == "/item/get" else 200,
                        "duration_ms": 180 + len(ep),
                        "called_at": ts,
                        "plaid_api_version": PLAID_API_VERSION,
                    },
                )
            for step, ms in (("transactions", 900), ("liabilities", 300), ("recurring", 1100)):
                self.ins(
                    "sync_step_timings",
                    {
                        "item_id": item_id,
                        "step": step,
                        "ewma_ms": ms,
                        "samples": 20,
                        "updated_at": ts,
                    },
                )
        self.ins(
            "notices",
            {
                "created_at": _iso(dt.datetime.combine(self.today, dt.time(6), dt.UTC)),
                "run_id": self.run_ids[45],
                "kind": "recurring_changed",
                "item_id": "item_platypus",
                "account_key": "acct_card00001",
                "message_key": "notice.recurring_changed",
                "args_json": json.dumps({"merchant": "StreamFlix"}),
                "read_at": None,
            },
        )
        self.ins(
            "schema_drift",
            {
                "endpoint": "/transactions/sync",
                "field_path": "$.added[].fixture_new_field",
                "example_type": "string",
                "first_seen_at": _iso(dt.datetime.combine(self.today, dt.time(6), dt.UTC)),
                "first_seen_run_id": last,
                "notified": 0,
            },
        )


def build(
    path: Path | str | None = None,
    *,
    key: bytes = FIXTURE_KEY,
    seed: int = 7,
    today: dt.date = DEFAULT_TODAY,
    transactions: int = 1500,
    plain: bool = False,
) -> Any:
    """Build the fixture and return an open connection. path None = in memory (plain)."""
    if path is None or plain:
        conn: Any = sqlite3.connect(":memory:" if path is None else str(path), isolation_level=None)
        conn.execute("PRAGMA foreign_keys = ON")
    else:
        p = Path(path)
        if p.exists():
            p.unlink()
        conn = open_encrypted(p, key)
    migrations.apply_pending(conn, FIXTURE_APP_VERSION)
    conn.execute("BEGIN")
    Builder(conn, seed, today, transactions).build()
    conn.execute("COMMIT")
    return conn


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out", type=Path)
    ap.add_argument("--plain", action="store_true", help="unencrypted (for inspection only)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--transactions", type=int, default=1500)
    a = ap.parse_args()
    conn = build(a.out, seed=a.seed, transactions=a.transactions, plain=a.plain)
    n = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    conn.close()
    print(f"wrote {a.out} ({n} transactions)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
