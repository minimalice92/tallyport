# SPDX-License-Identifier: Apache-2.0
"""Live Plaid Sandbox through the REAL worker wiring (integration gate).

Runs only with `-m sandbox` and PLAID_CLIENT_ID / PLAID_SECRET set. The keys go
into a MemorySecretStore (never Credential Manager, never a file, never printed);
the database is a temporary encrypted one. The test refuses to make any call unless
the wiring chose Sandbox. It creates one Sandbox Item (/sandbox/public_token/create:
Sandbox Items cost nothing and do not count against the Trial budget), syncs twice
through the worker's own `run()`, checks the views, and removes the Item in a finally.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from tallyport import branding
from tallyport.contracts.provider import (
    LINK_DAYS_REQUESTED,
    PLAID_API_VERSION,
    Environment,
    SandboxItemSpec,
)
from tallyport.contracts.worker import ExitCode
from tallyport.secrets import keys as secret_keys
from tallyport.storage import db
from tallyport.testing.fakes import FakeMutex, FakeScheduler, MemorySecretStore
from tallyport.worker import main as wm
from tallyport.worker import wiring

pytestmark = [
    pytest.mark.sandbox,
    pytest.mark.skipif(
        not (os.environ.get("PLAID_CLIENT_ID") and os.environ.get("PLAID_SECRET")),
        reason="needs Sandbox keys (PLAID_CLIENT_ID and PLAID_SECRET)",
    ),
]

IDENT = branding.Identity(app_id="sandboxwire", display_name="Sandbox Wire")
INSTITUTION = "ins_109508"  # First Platypus Bank (Sandbox, non-OAuth)
READY_TRIES = 12
READY_WAIT_S = 5.0


class NoUpdates:
    def __init__(self, settings: Any) -> None:
        pass

    def due(self) -> bool:
        return False

    def check(self, *, force: bool = False) -> None:
        return None


def test_real_wiring_against_sandbox(tmp_path: Path) -> None:
    appdata = str(tmp_path / "appdata")
    status_path = tmp_path / "status.json"
    store = MemorySecretStore()
    secret_keys.save_plaid_keys(
        store,
        Environment.SANDBOX,
        os.environ["PLAID_CLIENT_ID"],
        os.environ["PLAID_SECRET"],
        IDENT,
    )

    def services(env: wm.Env | None = None) -> wiring.RealWorkerServices:
        return wiring.build_services(IDENT, appdata, store=store, update_checker_factory=NoUpdates)

    env = wm.Env(
        identity=IDENT,
        local_appdata=appdata,
        mutex=FakeMutex,
        db_lock=lambda p: FakeMutex(str(p)),
        sleep=lambda s: None,
        open_browser=lambda url: pytest.fail("no browser in this test"),
        progress_ticker=False,
        scheduler=lambda ident: FakeScheduler(),
    )

    def run(*args: str) -> tuple[int, dict[str, Any]]:
        code = wm.run(
            [*args, "--status-file", str(status_path)], env=env, services_factory=services
        )
        return code, json.loads(status_path.read_text(encoding="utf-8"))

    def query(sql: str) -> list[tuple[Any, ...]]:
        conn = db.open_database(store, path=IDENT.database_path(appdata), ident=IDENT)
        try:
            return [tuple(r) for r in conn.execute(sql).fetchall()]
        finally:
            conn.close()

    setup = services()
    setup.open()
    item_id = token = None
    try:
        provider = setup.provider()
        if provider.environment is not Environment.SANDBOX:  # refuse before any call
            pytest.fail("the wiring did not choose Sandbox; no Plaid call was made")
        spec = SandboxItemSpec(
            INSTITUTION,
            initial_products=("transactions", "liabilities", "investments"),
            days_requested=LINK_DAYS_REQUESTED,
        )
        exchange = provider.sandbox_create_item(spec)  # exchanged at once (rule 17)
        item_id, token = exchange.item_id, exchange.access_token
        secret_keys.save_access_token(store, item_id, token, IDENT)  # before anything else
        run_id = setup.begin_run("link", refresh=False)
        setup.record_linked_item(run_id, item_id)
        setup.finish_run(run_id, "ok", None)
    finally:
        setup.close()

    try:
        # First sync. Sandbox may need a few seconds before transactions are ready
        # (PRODUCT_NOT_READY / an empty first page): sync again until rows arrive.
        txns = 0
        for _ in range(READY_TRIES):
            code, st = run("sync", "--trigger", "manual", "--no-jitter")
            assert code in (ExitCode.OK, ExitCode.PARTIAL), st
            txns = query("SELECT COUNT(*) FROM v_transactions")[0][0]
            if txns:
                break
            time.sleep(READY_WAIT_S)
        assert txns > 0
        assert [b["item_id"] for b in st["banks"]] == [item_id]
        assert query("SELECT COUNT(*) FROM v_accounts")[0][0] > 0
        assert query("SELECT COUNT(*) FROM v_balances_latest")[0][0] > 0
        assert query("SELECT plaid_env FROM items") == [("sandbox",)]
        versions = query(
            "SELECT DISTINCT plaid_api_version FROM accounts"
            " UNION SELECT DISTINCT plaid_api_version FROM transactions"
        )
        assert versions == [(PLAID_API_VERSION,)]
        calls = query("SELECT COUNT(*), COUNT(request_id) FROM plaid_calls")[0]
        assert calls[0] > 0 and calls[1] > 0
        cursor = query("SELECT cursor FROM items")[0][0]
        assert cursor

        # Second sync: the stored cursor path; nothing is duplicated.
        code, st = run("sync", "--trigger", "manual", "--no-jitter")
        assert code in (ExitCode.OK, ExitCode.PARTIAL), st
        assert query("SELECT COUNT(*) FROM v_transactions")[0][0] >= txns
        dupes = query("SELECT transaction_id FROM transactions GROUP BY 1 HAVING COUNT(*) > 1")
        assert dupes == []
        assert query("SELECT cursor FROM items")[0][0]

        code, st = run("status")
        assert code == ExitCode.OK and [b["item_id"] for b in st["banks"]] == [item_id]
    finally:
        if token is not None:
            keys = secret_keys.load_plaid_keys(store, Environment.SANDBOX, IDENT)
            assert keys is not None
            cleanup = wiring.direct_provider(Environment.SANDBOX, keys)
            try:
                cleanup.remove_item(token)  # once; Sandbox Items need no slot back
            finally:
                cleanup.close()
