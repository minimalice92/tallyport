# SPDX-License-Identifier: Apache-2.0
"""M0 spike: the new plaid-python SDK (48.x) creates and syncs a Sandbox Item.

Sandbox only. Reads PLAID_CLIENT_ID / PLAID_SECRET from the environment and
never prints, logs or saves them, nor any access token. Builds the client with
an explicit environment and its own httpx.Client (timeouts and pool limits),
creates an Item with /sandbox/public_token/create, syncs it, calls every read
product the plan uses, records the raw responses (tokens scrubbed) as test
fixtures, and removes the Item at the end.

Usage:  python spikes/plaid_sdk_spike.py [--record DIR] [--institution ins_x]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from plaid import Plaid
from plaid.core.api_error import ApiError
from plaid.environment import PlaidEnvironment

TOKEN_RE = re.compile(r"(access|public|link)-(sandbox|production)-[0-9a-f-]{20,}")


def scrub(text: str) -> str:
    """Replace anything shaped like a Plaid token; fixtures must never hold one."""
    return TOKEN_RE.sub(lambda m: f"{m.group(1)}-{m.group(2)}-REDACTED", text)


_last = threading.local()


def _capture(response: httpx.Response) -> None:
    """httpx response hook: keep the exact body text, before the SDK parses floats."""
    response.read()
    _last.text = response.text


def make_client() -> Plaid:
    http = httpx.Client(
        timeout=httpx.Timeout(30.0, connect=10.0),
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=8),
        event_hooks={"response": [_capture]},
    )
    return Plaid(
        environment=PlaidEnvironment.SANDBOX,  # never rely on the Production default
        client_id=os.environ["PLAID_CLIENT_ID"],
        secret=os.environ["PLAID_SECRET"],
        version="2020-09-14",
        httpx_client=http,
    )


class Recorder:
    def __init__(self, out: Path | None) -> None:
        self.out = out
        self.n = 0
        if out:
            out.mkdir(parents=True, exist_ok=True)

    def call(self, name: str, fn: Any, **kwargs: Any) -> dict[str, Any]:
        """Run an SDK call; return the captured body parsed with exact decimals."""
        t0 = time.perf_counter()
        try:
            raw = fn(**kwargs)
        except ApiError as ex:
            body = ex.body if isinstance(ex.body, dict) else getattr(ex.body, "__dict__", {})
            code = body.get("error_code") if isinstance(body, dict) else None
            rid = body.get("request_id") if isinstance(body, dict) else None
            print(f"  {name}: HTTP {ex.status_code} error_code={code} request_id={rid}")
            raise
        text = _last.text
        if hasattr(raw, "response") and hasattr(raw.response, "text"):
            assert raw.response.text == text  # hook and with_raw_response agree
        ms = (time.perf_counter() - t0) * 1000
        data = json.loads(text, parse_float=Decimal)
        print(f"  {name}: {ms:6.0f} ms  request_id={data.get('request_id')}")
        if self.out:
            self.n += 1
            (self.out / f"{self.n:02d}_{name}.json").write_text(
                scrub(json.dumps(json.loads(text), indent=1, sort_keys=True)) + "\n",
                encoding="utf-8",
            )
        return data


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--record", type=Path, help="write scrubbed raw responses here")
    ap.add_argument("--institution", default="ins_109508", help="Sandbox institution")
    ap.add_argument("--user", default="user_transactions_dynamic")
    args = ap.parse_args()

    client = make_client()
    rec = Recorder(args.record)
    pf = client.sandbox.with_raw_response

    print("1. create Sandbox Item")
    created = rec.call(
        "sandbox_public_token_create",
        pf.create_public_token,
        institution_id=args.institution,
        initial_products=["transactions", "liabilities", "investments"],
        options={
            "override_username": args.user,
            "override_password": "pass_good",
            "transactions": {"days_requested": 730},
        },
    )
    exch = rec.call(
        "item_public_token_exchange",
        client.item.with_raw_response.exchange_public_token,
        public_token=created["public_token"],
    )
    token = exch["access_token"]  # memory only
    try:
        print("2. item and accounts")
        item = rec.call("item_get", client.item.with_raw_response.get, access_token=token)
        print(
            "     products:",
            item["item"].get("products"),
            "consented:",
            item["item"].get("consented_products"),
        )
        rec.call("accounts_get", client.accounts.with_raw_response.get, access_token=token)

        print("3. transactions/sync (wait for data, then page)")
        cursor: str | None = None
        pages = 0
        added = modified = removed = 0
        first_added: dict[str, Any] | None = None
        deadline = time.monotonic() + 90
        while True:
            kw: dict[str, Any] = dict(
                access_token=token,
                count=500,
                options={
                    "include_original_description": True,
                    "personal_finance_category_version": "v2",
                },
            )
            if cursor:
                kw["cursor"] = cursor
            page = rec.call("transactions_sync", client.transactions.with_raw_response.sync, **kw)
            status = page.get("transactions_update_status")
            if not page.get("next_cursor") or (
                pages == 0 and status == "NOT_READY" and not page["added"]
            ):
                if time.monotonic() > deadline:
                    print("     data never became ready")
                    return 1
                print(f"     not ready (status={status}); waiting 3 s")
                time.sleep(3)
                continue
            pages += 1
            if page["added"] and first_added is None:
                first_added = page["added"][0]
            added += len(page["added"])
            modified += len(page["modified"])
            removed += len(page["removed"])
            cursor = page["next_cursor"]
            if not page["has_more"]:
                if status != "HISTORICAL_UPDATE_COMPLETE" and time.monotonic() < deadline:
                    print(f"     status={status}; waiting for historical update")
                    time.sleep(3)
                    continue
                break
        print(
            f"     pages={pages} added={added} modified={modified} removed={removed}"
            f" status={status}"
        )
        sample = first_added
        if sample is not None:
            print("     amount parsed as", type(sample["amount"]).__name__, sample["amount"])
        sdk_page = client.transactions.sync(access_token=token, count=1)
        if sdk_page.added:
            print("     the SDK model gives", type(sdk_page.added[0].amount).__name__)

        print("4. recurring, liabilities, investments")
        for name, fn, extra in [
            ("transactions_recurring_get", client.transactions.with_raw_response.get_recurring, {}),
            ("liabilities_get", client.liabilities.with_raw_response.get, {}),
            ("investments_holdings_get", client.investments.with_raw_response.get_holdings, {}),
            (
                "investments_transactions_get",
                client.investments.with_raw_response.get_transactions,
                {
                    "start_date": dt.date.today() - dt.timedelta(days=730),
                    "end_date": dt.date.today(),
                    "options": {"count": 500, "offset": 0},
                },
            ),
        ]:
            try:
                data = rec.call(name, fn, access_token=token, **extra)
                keys = [k for k, v in data.items() if isinstance(v, list)]
                print("     ", name, {k: len(data[k]) for k in keys})
            except ApiError:
                pass
    finally:
        print("5. remove the Sandbox Item")
        rec.call("item_remove", client.item.with_raw_response.remove, access_token=token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
