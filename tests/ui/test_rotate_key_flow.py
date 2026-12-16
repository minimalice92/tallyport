# SPDX-License-Identifier: Apache-2.0
"""Review R5 (I2): Options → Change database key while the tray runs. The tray's own
connection and AI access's reader (the HTTP child) kept the database open, so the
worker could never leave WAL and always answered "database in use". The tray now
closes both for the job and opens them again afterwards, with the new key.

Real SQLCipher in a temp folder, MemorySecretStore, a test app ID, the worker's real
`run()` in process (the fake spawner hands its arguments over), and an AI child
that holds a real read-only reader while it runs."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import Identity
from tallyport.config.settings_store import DbSettingsStore
from tallyport.contracts.worker import ExitCode
from tallyport.reader import SqlReader, open_reader
from tallyport.secrets import dbkey
from tallyport.storage.cipher import DatabaseBusy
from tallyport.storage.userdata import UserDataStore
from tallyport.testing.fakes import FakeMutex, MemorySecretStore
from tallyport.ui import aiaccess, wiring
from tallyport.ui.controller import TrayController
from tallyport.ui.data import TrayData
from tallyport.ui.services import Services
from tallyport.ui.workerclient import JobResult, WorkerClient
from tallyport.worker import main as wm
from tallyport.worker import wiring as worker_wiring

IDENT = Identity(app_id="rotatetest", display_name="Rotate Test")


class Sink:
    def show(self, tray: Any) -> None:
        pass


class ReaderChild:
    """Stands in for `<cli> mcp-http`: holds a real reader while running."""

    def __init__(self, store: MemorySecretStore, path: Path) -> None:
        self.store, self.path = store, path
        self.reader: SqlReader | None = None
        self.starts = 0

    @property
    def url(self) -> str | None:
        return None

    @property
    def port(self) -> int | None:
        return None

    def start(self) -> None:
        self.starts += 1
        self.reader = open_reader(self.store, path=self.path, ident=IDENT)
        self.reader.query("SELECT COUNT(*) FROM v_accounts")

    def restart(self) -> None:
        pass

    def stop(self) -> None:
        if self.reader is not None:
            self.reader.close()
            self.reader = None


class InProcessWorker:
    """The spawner: runs the real worker on the arguments the tray passes."""

    def __init__(self, env: wm.Env, store: MemorySecretStore) -> None:
        self.env, self.store = env, store
        self.codes: list[int] = []

    def services(self, env: wm.Env) -> worker_wiring.RealWorkerServices:
        return worker_wiring.build_services(env.identity, env.local_appdata, store=self.store)

    def __call__(self, args: list[str]) -> Any:
        code = wm.run(args[1:], env=self.env, services_factory=self.services)
        self.codes.append(code)

        class Done:
            def poll(self) -> int:
                return code

        return Done()


class Tray:
    def __init__(self, tmp_path: Path) -> None:
        FakeMutex.held.clear()
        self.appdata = str(tmp_path / "appdata")
        self.store = MemorySecretStore()
        self.conn = wiring.open_tray_database(self.store, IDENT, self.appdata)
        settings = DbSettingsStore(self.conn)  # type: ignore[arg-type]
        settings.set("ai.enabled", True)
        settings.set("ai.http_enabled", True)
        env = wm.Env(
            identity=IDENT,
            local_appdata=self.appdata,
            mutex=FakeMutex,
            db_lock=lambda p: FakeMutex(str(p)),
            sleep=lambda s: None,
            progress_ticker=False,
        )
        self.worker = InProcessWorker(env, self.store)
        services = Services(
            identity=IDENT,
            data=TrayData(self.conn),
            settings=settings,
            user_data=UserDataStore(self.conn),
            worker=WorkerClient(
                IDENT, spawner=self.worker, command=["worker"], work_dir=tmp_path / "run"
            ),
            sync_mutex=FakeMutex("sync-rotate"),
            progress_path=tmp_path / "progress.json",
            cancel_path=tmp_path / "cancel.request",
            log_dir=tmp_path / "logs",
            close=self.conn.close,
            suspend_database=self.conn.suspend,
            resume_database=self.conn.resume,
        )
        self.c = TrayController(services, Sink())
        self.child = ReaderChild(self.store, IDENT.database_path(self.appdata))
        self.ai = aiaccess.AiHost(settings, lambda _cb: self.child, aiaccess.Tokens(None, IDENT))
        self.c.ai = self.ai
        self.ai.apply()
        assert self.child.reader is not None  # AI access is serving

    def close(self) -> None:
        self.ai.stop()
        self.conn.close()


@pytest.fixture
def tray(tmp_path: Path) -> Iterator[Tray]:
    t = Tray(tmp_path)
    yield t
    t.close()
    FakeMutex.held.clear()


def test_rotation_with_the_tray_open_used_to_fail(tray: Tray) -> None:
    """The bug: the worker started with the tray's connection and the AI reader open."""
    tray.worker(["worker", "rotate-key"])
    assert tray.worker.codes == [ExitCode.FAILED]  # database_in_use


def test_rotate_key_closes_the_tray_data_and_reopens_with_the_new_key(tray: Tray) -> None:
    old = dbkey.read_key(tray.store, IDENT)
    results: list[JobResult] = []
    seen_during: list[bool] = []
    real_call = tray.worker.__call__

    def spawn(args: list[str]) -> Any:
        seen_during.append(tray.conn.is_open or tray.child.reader is not None)
        with pytest.raises(DatabaseBusy):
            tray.c.s.data.status()  # closed while the worker has it
        return real_call(args)

    tray.c.s.worker._spawner = spawn
    assert tray.c.rotate_key(results.append)
    assert seen_during == [False]  # both closed before the worker started
    tray.c.tick()  # the job finishes: the tray opens its data again
    assert tray.worker.codes == [ExitCode.OK]
    assert [r.code for r in results] == [ExitCode.OK]
    new = dbkey.read_key(tray.store, IDENT)
    assert old is not None and new is not None and new.current != old.current
    assert tray.conn.is_open and not tray.c.data_closed
    tray.c.s.data.status()  # reads with the new key
    assert tray.c.s.settings.get("ai.enabled") is True
    assert tray.child.reader is not None and tray.child.starts == 2  # AI access is back


def test_rotate_key_reopens_after_a_failure(tray: Tray, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*a: Any) -> None:
        raise dbkey.RotationFailed("x")

    monkeypatch.setattr(dbkey, "rotate_database_key", fail)
    assert tray.c.rotate_key()
    tray.c.tick()
    assert tray.worker.codes == [ExitCode.FAILED]
    assert tray.conn.is_open and tray.child.reader is not None
    tray.c.s.data.status()


def test_rotate_key_reopens_if_the_worker_cannot_start(tray: Tray) -> None:
    def cannot(args: list[str]) -> Any:
        raise OSError("no worker")

    tray.c.s.worker._spawner = cannot
    assert tray.c.rotate_key() is False
    assert tray.conn.is_open and not tray.c.data_closed and tray.child.reader is not None


def test_a_failed_reopen_opens_the_recovery_screen(tray: Tray) -> None:
    calls: list[str] = []
    tray.c.on_recovery = lambda: calls.append("recovery")

    def broken() -> None:
        raise DatabaseBusy("x")

    tray.c.s.resume_database = broken
    assert tray.c.rotate_key()
    tray.c.tick()
    assert calls == ["recovery"] and tray.c.data_closed
    assert tray.child.reader is None  # AI access stays off with no data


def test_open_with_retry_waits_out_a_migration() -> None:
    waits: list[float] = []
    attempts: list[int] = []

    def opener() -> str:
        attempts.append(1)
        if len(attempts) < 3:
            raise worker_wiring.MigrationBusy("migrating elsewhere")
        return "conn"

    assert wiring.open_with_retry(opener, wait_s=2.0, sleep=waits.append) == "conn"
    assert waits == [2.0, 2.0]

    def always() -> str:
        raise worker_wiring.MigrationBusy("still")

    with pytest.raises(worker_wiring.MigrationBusy):
        wiring.open_with_retry(always, attempts=2, sleep=waits.append)


def test_tray_connection_suspend_and_resume() -> None:
    opened: list[Any] = []

    class Conn:
        closed = False

        def close(self) -> None:
            self.closed = True

        def execute(self, sql: str) -> str:
            return sql

    def opener() -> Conn:
        opened.append(Conn())
        return opened[-1]

    c = wiring.TrayConnection(opener)
    assert c.execute("x") == "x"
    c.suspend()
    c.suspend()  # idempotent
    assert opened[0].closed and not c.is_open
    with pytest.raises(DatabaseBusy):
        c.execute("x")
    c.resume()
    c.resume()
    assert len(opened) == 2 and c.execute("y") == "y"
    c.close()
    assert opened[1].closed
