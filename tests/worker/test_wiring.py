# SPDX-License-Identifier: Apache-2.0
"""The real worker wiring end to end, in process: the worker's own `run()` over
`wiring.build_services` with a temp AppData, a real encrypted database, the real
writer thread, sync engine, Link session and backup service. Only Plaid (FakeProvider
replaying recorded Sandbox responses), the secret store (MemorySecretStore), the
mutexes and the scheduler are fakes. Nothing touches Credential Manager, Task
Scheduler, the registry or the real AppData."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tallyport import branding
from tallyport.contracts.provider import Environment, ProviderError
from tallyport.contracts.worker import AccountMatch, ExitCode
from tallyport.secrets import dbkey
from tallyport.secrets import keys as secret_keys
from tallyport.storage import db
from tallyport.testing.fakes import FakeMutex, FakeProvider, FakeScheduler, MemorySecretStore
from tallyport.worker import main as wm
from tallyport.worker import wiring
from tallyport.worker.services import AccountNotPurgeableError
from tests.link.test_link import BROWSER_ERRORS, browser, wait_for_browsers
from tests.sync.fakes import good_bank, recorded

IDENT = branding.Identity(app_id="wiretest", display_name="Wire Test")
ITEM = "LJ55VyldM1fLrz6xQ6d1HekeeP1lgVHL3JnAL"  # the recorded user_good Item
SUCCESS = {
    "kind": "success",
    "public_token": "public-sandbox-1",
    "institution": {"institution_id": "ins_109508", "name": "First Platypus Bank"},
    "accounts": 2,
}


class NoUpdates:
    def __init__(self, settings: Any) -> None:
        self.checks = 0

    def due(self) -> bool:
        return False

    def check(self, *, force: bool = False) -> None:
        self.checks += 1


class Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.appdata = str(tmp_path / "appdata")
        self.status_path = tmp_path / "status.json"
        self.store = MemorySecretStore()
        secret_keys.save_plaid_keys(
            self.store, Environment.SANDBOX, "client-test", "secret-test", IDENT
        )
        self.fake = good_bank()
        self.fake.script(
            "/link/token/create", {"link_token": "link-sandbox-abc", "request_id": "lt-1"}
        )
        self.fake.script(
            "/item/public_token/exchange",
            {"access_token": "access-sandbox-new", "item_id": ITEM, "request_id": "ex-1"},
        )
        self.fake.script("/item/remove", recorded("12"))
        self.environments: list[Environment] = []
        self.scheduler = FakeScheduler()
        self.env = wm.Env(
            identity=IDENT,
            local_appdata=self.appdata,
            mutex=FakeMutex,
            db_lock=lambda p: FakeMutex(str(p)),
            sleep=lambda s: None,
            open_browser=browser(SUCCESS),
            progress_ticker=False,
            scheduler=lambda ident: self.scheduler,
            worker_path=lambda: r"C:\Apps\wiretest-worker.exe",
        )

    def provider(self, environment: Environment, plaid: secret_keys.PlaidKeys) -> FakeProvider:
        assert plaid.client_id == "client-test"
        self.environments.append(environment)
        self.fake.environment = environment
        return self.fake

    def services(self, env: wm.Env) -> wiring.RealWorkerServices:
        return wiring.build_services(
            env.identity,
            env.local_appdata,
            store=self.store,
            provider_factory=self.provider,
            update_checker_factory=NoUpdates,
        )

    def run(self, *args: str) -> int:
        code = wm.run(
            [*args, "--status-file", str(self.status_path)],
            env=self.env,
            services_factory=self.services,
        )
        wait_for_browsers()
        return code

    def status(self) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(self.status_path.read_text(encoding="utf-8"))
        return data

    def query(self, sql: str, *params: Any) -> list[tuple[Any, ...]]:
        conn = db.open_database(self.store, path=IDENT.database_path(self.appdata), ident=IDENT)
        try:
            return [tuple(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def opened(self) -> wiring.RealWorkerServices:
        s = self.services(self.env)
        s.open()
        return s


@pytest.fixture
def h(tmp_path: Path) -> Iterator[Harness]:
    FakeMutex.held.clear()
    BROWSER_ERRORS.clear()
    yield Harness(tmp_path)
    assert BROWSER_ERRORS == []
    FakeMutex.held.clear()


def test_link_then_sync_end_to_end(h: Harness) -> None:
    assert h.run("link") == ExitCode.OK, h.status()
    assert h.status()["item_id"] == ITEM
    assert h.environments == [Environment.SANDBOX]
    # Exchange first: the token is in the store, never in the database.
    assert h.store.get(IDENT.cred_item(ITEM)) == "access-sandbox-new"
    assert h.fake.items_created == 1
    request = h.fake.link_requests[0]
    svc = h.opened()
    try:
        assert request.client_user_id == svc.settings.get("internal.client_user_id") != ""
    finally:
        svc.close()
    assert h.query("SELECT COUNT(*) FROM v_accounts")[0][0] > 0
    assert h.query("SELECT COUNT(*) FROM transactions")[0][0] == 0  # link syncs nothing

    assert h.run("sync", "--trigger", "manual", "--no-jitter") == ExitCode.OK, h.status()
    st = h.status()
    assert [b["item_id"] for b in st["banks"]] == [ITEM]
    assert st["banks"][0]["institution_name"]
    assert h.query("SELECT COUNT(*) FROM v_transactions")[0][0] > 0
    runs = h.query("SELECT trigger, result FROM sync_runs ORDER BY run_id")
    assert runs == [("link", "ok"), ("manual", "ok")]
    calls = h.query("SELECT COUNT(*), COUNT(request_id), MIN(plaid_api_version) FROM plaid_calls")
    assert calls[0][0] > 0 and calls[0][2]
    assert h.query("SELECT COUNT(*) FROM sync_step_timings")[0][0] > 0
    assert (
        json.loads((Path(h.appdata) / IDENT.app_id / "progress.json").read_text())["percent"] == 100
    )

    assert h.run("status") == ExitCode.OK
    assert [b["health"] for b in h.status()["banks"]] == ["ok"]
    # A second sync uses the stored cursor and adds no duplicates.
    before = h.query("SELECT COUNT(*) FROM transactions")[0][0]
    assert h.run("sync", "--trigger", "schedule", "--no-jitter") == ExitCode.OK
    assert h.query("SELECT COUNT(*) FROM transactions")[0][0] == before
    cursors = [c.args["cursor"] for c in h.fake.calls_to("/transactions/sync")]
    assert cursors[0] is None and cursors[-1]


def test_update_accounts_excludes_deselected_and_purge(h: Harness) -> None:
    assert h.run("link") == ExitCode.OK
    s = h.opened()
    try:
        keys = s._account_keys(ITEM)
        ids = sorted(s._open_accounts(ITEM))
        s._exclude_deselected(ITEM, ids[:1])
        excluded = h.query("SELECT account_key FROM account_keys WHERE included = 0")
        assert len(excluded) == 1 and excluded[0][0] in keys
        assert s.purge_account(excluded[0][0]) is not None
        with pytest.raises(AccountNotPurgeableError):
            s.purge_account(keys[0] if keys[0] != excluded[0][0] else keys[1])
        with pytest.raises(AccountNotPurgeableError):
            s.purge_account("acct_missing")
        assert s.connections_remaining() == 9
        assert s.connection_ids() == [ITEM]
        assert s.suggest_matches(ITEM, ITEM)
        assert s.step_phases()["transactions"] == "fresh"
        assert wiring.link_text("link.open") and wiring.link_text("link.unknown") == "link.unknown"
    finally:
        s.close()
    assert h.run("purge-account", "--account-key", "acct_missing") == ExitCode.USAGE


def test_record_linked_item_and_remove(h: Harness) -> None:
    s = h.opened()
    try:
        run_id = s.begin_run("link", refresh=False)
        s.record_linked_item(run_id, "item-recorded")
        s.finish_run(run_id, "ok", None)
        assert h.query("SELECT provider, plaid_env FROM items") == [("fake", "sandbox")]
        s.remove_connection("item-recorded", keep_data=True)  # no token: local only
        with pytest.raises(KeyError):
            s.remove_connection("item-missing", keep_data=True)
    finally:
        s.close()
    assert h.query("SELECT status FROM items") == [("removed",)]
    assert h.fake.calls_to("/item/remove") == []


def test_remove_disconnects_purges_and_deletes_the_token(h: Harness) -> None:
    assert h.run("link") == ExitCode.OK
    assert h.run("sync", "--trigger", "manual", "--no-jitter") == ExitCode.OK
    assert h.run("remove", "--item", ITEM) == ExitCode.OK
    assert len(h.fake.calls_to("/item/remove")) == 1
    assert h.store.get(IDENT.cred_item(ITEM)) is None
    assert h.query("SELECT status, archived_at IS NOT NULL FROM items") == [("removed", 1)]
    assert h.query("SELECT COUNT(*) FROM transactions")[0][0] == 0
    assert h.query("SELECT COUNT(*) FROM account_keys WHERE included = 1")[0][0] == 0
    assert h.query("SELECT COUNT(*) FROM plaid_calls WHERE endpoint = '/item/remove'")[0][0] == 1


def test_remove_item_not_found_still_archives(h: Harness) -> None:
    assert h.run("link") == ExitCode.OK
    h.fake.script("/item/remove", ProviderError("/item/remove", "ITEM_NOT_FOUND", request_id="r-1"))
    h.fake._scripts["/item/remove"].popleft()  # drop the recorded success
    assert h.run("remove", "--item", ITEM, "--keep-data") == ExitCode.OK
    assert h.query("SELECT status FROM items") == [("removed",)]
    h.fake.script("/item/remove", ProviderError("/item/remove", "INTERNAL_SERVER_ERROR"))
    s = h.opened()
    try:
        run_id = s.begin_run("link", refresh=False)
        s.record_linked_item(run_id, "item-2")
        s.finish_run(run_id, "ok", None)
        h.store.set(IDENT.cred_item("item-2"), "access-sandbox-2")
        with pytest.raises(ProviderError):
            s.remove_connection("item-2", keep_data=True)
    finally:
        s.close()
    assert h.store.get(IDENT.cred_item("item-2")) == "access-sandbox-2"  # kept on failure


def test_replace_apply(h: Harness) -> None:
    assert h.run("link") == ExitCode.OK
    s = h.opened()
    try:
        run_id = s.begin_run("link", refresh=False)
        s.record_linked_item(run_id, "item-new")
        s.finish_run(run_id, "ok", None)
        s.apply_replacement(ITEM, "item-new", [])
        with pytest.raises(ValueError):
            s.apply_replacement(ITEM, "item-new", [AccountMatch("acct_x", None)])
    finally:
        s.close()
    assert ("archived",) in h.query("SELECT status FROM items")
    assert h.query("SELECT result FROM sync_runs ORDER BY run_id DESC LIMIT 2") == [
        ("failed",),
        ("ok",),
    ]


def test_missing_plaid_keys_mean_secrets_unavailable(h: Harness) -> None:
    secret_keys.delete_plaid_keys(h.store, IDENT)
    assert h.run("sync", "--trigger", "manual", "--no-jitter") == ExitCode.SECRETS_UNAVAILABLE


def test_production_secret_alone_selects_production(h: Harness) -> None:
    secret_keys.delete_plaid_keys(h.store, IDENT)
    secret_keys.save_plaid_keys(h.store, Environment.PRODUCTION, "client-test", "prod-test", IDENT)
    s = h.opened()
    try:
        assert s.provider().environment is Environment.PRODUCTION  # no call is made
    finally:
        s.close()
    assert h.fake.calls == []


def test_provider_must_honour_the_environment(h: Harness) -> None:
    s = wiring.build_services(
        IDENT,
        h.appdata,
        store=h.store,
        provider_factory=lambda env, keys: FakeProvider(environment=Environment.PRODUCTION),
    )
    s.open()
    try:
        with pytest.raises(RuntimeError):
            s.provider()
    finally:
        s.close()


def test_direct_provider_factory_is_explicit() -> None:
    p = wiring.direct_provider(
        Environment.SANDBOX, secret_keys.PlaidKeys(Environment.SANDBOX, "id", "secret")
    )
    try:
        assert p.environment is Environment.SANDBOX
        assert p._http.timeout.read is not None
    finally:
        p.close()


def test_maintenance_commands(h: Harness) -> None:
    assert h.run("link") == ExitCode.OK
    assert h.run("sync", "--trigger", "manual", "--no-jitter") == ExitCode.OK
    assert h.run("rebuild") == ExitCode.OK, h.status()
    assert h.run("rebuild", "--tables", "no_such_table") == ExitCode.USAGE
    old = dbkey.read_key(h.store, IDENT)
    assert h.run("rotate-key") == ExitCode.OK, h.status()
    new = dbkey.read_key(h.store, IDENT)
    assert old is not None and new is not None and new.current != old.current
    assert h.query("SELECT COUNT(*) FROM transactions")[0][0] > 0  # opens with the new key
    assert h.run("check-update") == ExitCode.OK


def test_rotate_key_errors_are_translated(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    s = h.opened()
    try:
        for raised, expected in (
            (dbkey.DatabaseInUse("x"), wiring.DatabaseInUseError),
            (dbkey.RotationFailed("x"), wiring.KeyRotationError),
        ):

            def fail(*a: Any, _ex: Exception = raised) -> None:
                raise _ex

            monkeypatch.setattr(dbkey, "rotate_database_key", fail)
            with pytest.raises(expected):
                s.rotate_database_key()
            assert s.bank_statuses() == []  # reopened after the failure
    finally:
        s.close()


def test_finish_interrupted_rotation(h: Harness) -> None:
    s = wiring.build_services(IDENT, h.appdata, store=h.store)
    assert s.finish_interrupted_rotation() is False  # no database yet
    s.open()
    s.close()
    stored = dbkey.read_key(h.store, IDENT)
    assert stored is not None
    h.store.set(IDENT.cred_db_key, dbkey.encode_rotating(dbkey.generate_key(), stored.current))
    assert s.finish_interrupted_rotation() is True
    assert dbkey.read_key(h.store, IDENT) == stored


def test_import_upstream(h: Harness, tmp_path: Path) -> None:
    ini, upstream = tmp_path / "config.ini", tmp_path / "up.db"
    upstream.write_bytes(b"")
    args = ("import-upstream", "--ini", str(ini), "--db", str(upstream))
    ini.write_text("no section header\n", encoding="utf-8")
    assert h.run(*args) == ExitCode.FAILED, h.status()
    assert h.status()["message_key"] == wm.MessageKey.IMPORT_FAILED
    # A login whose token the provider confirms is imported (no data in the old file).
    ini.write_text("[PLAID]\n[bank]\naccess_token = access-sandbox-x\n", encoding="utf-8")
    assert h.run(*args) == ExitCode.OK, h.status()
    assert [b["item_id"] for b in h.status()["banks"]] == [ITEM]
    assert h.store.get(IDENT.cred_item(ITEM)) == "access-sandbox-x"


def test_scheduled_backup_and_uninstall_cleanup(h: Harness, tmp_path: Path) -> None:
    folder = tmp_path / "backups"
    secret_keys.save_backup_passphrase(h.store, "correct horse battery", IDENT)
    s = h.opened()
    s.settings.set("backup.folder", str(folder))
    s.close()
    assert h.run("link") == ExitCode.OK
    assert not folder.exists()  # a link is not a sync: no scheduled backup
    assert h.run("sync", "--trigger", "manual", "--no-jitter") == ExitCode.OK
    made = list(folder.iterdir())
    assert len(made) == 1
    (folder / "notes.txt").write_text("mine", encoding="utf-8")

    assert h.run("register-task") == ExitCode.OK
    assert h.scheduler.is_registered()
    code = h.run("uninstall-cleanup", "--disconnect-banks", "--delete-backups")
    assert code == ExitCode.OK, h.status()
    assert sorted(p.name for p in folder.iterdir()) == ["notes.txt"]  # only backups go
    assert not h.scheduler.is_registered()
    assert [b["health"] for b in h.status()["banks"]] == ["disconnected"]


def test_scheduled_backup_failure_never_fails_the_sync(h: Harness, tmp_path: Path) -> None:
    s = h.opened()
    s.settings.set("backup.folder", str(tmp_path / "backups"))  # no passphrase stored
    s.close()
    assert h.run("link") == ExitCode.OK
    assert h.run("sync", "--trigger", "manual", "--no-jitter") == ExitCode.OK
    s = h.opened()
    try:
        assert s.delete_backups() == []
        s.settings.set("backup.folder", "")
        assert s.delete_backups() == []
    finally:
        s.close()


def test_services_closed_refuse_use(h: Harness) -> None:
    s = wiring.build_services(IDENT, h.appdata, store=h.store)
    with pytest.raises(RuntimeError):
        _ = s.conn
    with pytest.raises(RuntimeError):
        _ = s.writer
    s.close()  # closing what never opened is fine


def test_tables_and_snapshot_helpers(h: Harness) -> None:
    tables = {tm.table for tm in wiring.table_maps()}
    assert {"accounts", "transactions"} <= tables
    assert set(wiring.maps_by_table()) == tables
    assert wiring.snapshot_folder(IDENT, h.appdata).parent == IDENT.data_dir(h.appdata)


def test_a_failed_call_is_recorded_once_with_its_error_code(h: Harness) -> None:
    """R5 (M3): the failing /item/get used to be inserted twice into plaid_calls (once
    with the bank's evidence, error_code NULL, and again by record_failure)."""
    assert h.run("link") == ExitCode.OK
    h.fake._scripts["/item/get"].clear()
    h.fake.script(
        "/item/get",
        ProviderError("/item/get", "ITEM_LOGIN_REQUIRED", request_id="req-login", http_status=400),
    )
    assert h.run("sync", "--trigger", "manual", "--no-jitter") == ExitCode.NEEDS_USER
    rows = h.query(
        "SELECT endpoint, error_code, http_status FROM plaid_calls WHERE request_id = ?",
        "req-login",
    )
    assert rows == [("/item/get", "ITEM_LOGIN_REQUIRED", 400)]
    assert h.query("SELECT COUNT(*) FROM plaid_calls WHERE error_code IS NOT NULL")[0][0] == 1
