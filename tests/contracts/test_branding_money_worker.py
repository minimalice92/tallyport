# SPDX-License-Identifier: Apache-2.0
"""Branding identifiers, exact money, and the worker's file formats."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from tallyport import branding
from tallyport.contracts import worker
from tallyport.money import (
    MoneyError,
    currency_of,
    exponent_for,
    format_minor,
    from_minor,
    human_sign,
    to_minor,
    to_minor_opt,
)


def test_identifiers_derive_from_app_id_not_display_name() -> None:
    other = branding.Identity(app_id="acme", display_name="Totally Different Name")
    names = [
        other.cred_client_id,
        other.cred_secret("sandbox"),
        other.cred_item("item1"),
        other.cred_db_key,
        other.cred_backup_passphrase,
        other.cred_hosted_prefix,
        other.cred_mcp_token,
        other.mutex_app,
        other.mutex_sync,
        other.task_name,
        other.app_user_model_id,
        other.exe_tray,
        other.exe_worker,
        other.exe_cli,
    ]
    for n in names:
        assert "acme" in n
        assert "Different" not in n
    assert other.data_dir("C:/X").name == "acme"
    assert other.installer_app_id != branding.identity().installer_app_id
    assert branding.identity().installer_app_id == branding.identity().installer_app_id
    assert len(branding.identity().link_client_name) <= 30


def test_secret_target_only_for_known_environments() -> None:
    with pytest.raises(ValueError):
        branding.identity().cred_secret("development")


@pytest.mark.parametrize(
    ("text", "exp", "minor"),
    [
        ("12.34", 2, 1234),
        ("-0.01", 2, -1),
        ("100", 0, 100),
        ("0.00000001", 8, 1),
        ("1.5", 2, 150),
        (Decimal("2.10"), 2, 210),
        (7, 2, 700),
    ],
)
def test_to_minor_is_exact(text: str | Decimal | int, exp: int, minor: int) -> None:
    assert to_minor(text, exp) == minor
    assert from_minor(minor, exp) == Decimal(str(text))


def test_to_minor_refuses_floats_bools_and_excess_precision() -> None:
    for bad in (1.1, True):
        with pytest.raises((MoneyError, TypeError)):
            to_minor(bad, 2)  # type: ignore[arg-type]
    with pytest.raises(MoneyError):
        to_minor("1.234", 2)
    with pytest.raises(MoneyError):
        to_minor("abc", 2)
    assert to_minor_opt(None, 2) is None


def test_currency_helpers() -> None:
    assert exponent_for("USD") == 2
    assert exponent_for("JPY") == 0
    assert exponent_for("BTC", unofficial=True) == 8
    assert currency_of("CAD", None) == ("CAD", False)
    assert currency_of(None, "BTC") == ("BTC", True)
    assert format_minor(-123456, 2) == "-1234.56"
    assert human_sign(500) == -500


def test_progress_round_trip_carries_only_allowed_keys() -> None:
    p = worker.Progress(
        run_id=3,
        percent=42.5,
        phase="fresh",
        bank="Everyday",
        step="step.transactions",
        seconds_remaining=12,
        cancel_requested=False,
    )
    data = json.loads(p.to_json())
    assert set(data) == worker.PROGRESS_KEYS
    back = worker.parse_progress(p.to_json())
    assert back is not None
    assert back.percent == 42.5


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        json.dumps({"version": 99}),
        json.dumps({"version": 1, "amount": 5}),
        json.dumps({"version": 1, "run_id": 1}),
    ],
)
def test_parse_progress_rejects_unknown_input(text: str) -> None:
    assert worker.parse_progress(text) is None


def test_exit_codes_are_unique_and_status_serialises() -> None:
    codes = [c.value for c in worker.ExitCode]
    assert len(codes) == len(set(codes))
    assert worker.ExitCode.OK == 0
    assert json.loads(worker.CancelRequest(run_id=1, requested_at="x").to_json())["run_id"] == 1


def test_progress_banks_and_replace_matches_round_trip() -> None:
    p = worker.Progress(
        run_id=1,
        percent=10.0,
        phase="fresh",
        bank=None,
        step=None,
        seconds_remaining=None,
        cancel_requested=False,
        banks=[worker.BankProgress("item_a", "Family login", "step.transactions", 40.0)],
    )
    back = worker.parse_progress(p.to_json())
    assert back is not None
    assert back.banks[0].connection_id == "item_a"
    status = worker.WorkerStatus(
        command=worker.Command.REPLACE,
        exit_code=0,
        account_matches=[worker.AccountMatch("acct_1", "acc_new", "Plaid Checking", "0000", 95)],
    )
    assert json.loads(status.to_json())["account_matches"][0]["score"] == 95


def test_plaid_to_minor_out_of_range() -> None:
    from tallyport.money import plaid_to_minor

    with pytest.raises(MoneyError):
        plaid_to_minor(Decimal("1e999999"), 2)
