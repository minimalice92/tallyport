# SPDX-License-Identifier: Apache-2.0
"""The HTTP server in its own process (R8 N1): the heap cap lives only in the child."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tallyport import branding
from tallyport.cli import main as cli_main
from tallyport.config.settings_store import DbSettingsStore
from tallyport.mcp import child, data
from tallyport.storage.cipher import open_encrypted
from tallyport.testing import fakes, fixture_db
from tests.mcp import conftest
from tests.mcp.conftest import set_settings

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "test-token-for-the-child"
PACKAGE = cli_main.__name__.split(".", 1)[0]

LAUNCHER = """
import sys
from pathlib import Path
from {branding} import identity
from {cli} import main
from {fakes} import MemorySecretStore
db, appdata, token, key = sys.argv[1:5]
ident = identity()
store = MemorySecretStore({{ident.cred_db_key: key, ident.cred_mcp_token: token}})
raise SystemExit(main(sys.argv[5:], store=store, db_path=Path(db), local_appdata=appdata))
"""

IMPORT_ALL = """
import importlib, pkgutil, sys
from pathlib import Path
pkg = importlib.import_module({package!r})
skipped = []
for m in pkgutil.walk_packages(pkg.__path__, pkg.__name__ + "."):
    if m.name.endswith("__main__"):
        continue
    try:
        importlib.import_module(m.name)
    except Exception as ex:
        skipped.append(m.name)
from {child} import HttpChild
from {cipher} import open_encrypted
from {data} import session
from {server} import reader_opener
from {fakes} import MemorySecretStore
from {branding} import identity
HttpChild(command=["unused"])
db, key = Path(sys.argv[1]), bytes.fromhex(sys.argv[2])
store = MemorySecretStore({{identity().cred_db_key: sys.argv[2]}})
with session(reader_opener(store, path=db)) as s:
    s.query("SELECT count(*) AS n FROM v_accounts")
conn = open_encrypted(db, key, read_only=True)
print(conn.execute("PRAGMA hard_heap_limit").fetchone()[0], len(skipped))
"""


PARENT = """
import os, sys, time
from pathlib import Path
from {child} import HttpChild, read_status, status_path
out, appdata, command = Path(sys.argv[1]), sys.argv[2], sys.argv[3:]
sup = HttpChild(local_appdata=appdata, command=command, check_every_s=0.1)
sup.start()
deadline = time.monotonic() + 60
while sup.port is None and time.monotonic() < deadline:
    time.sleep(0.05)
status = read_status(status_path(local_appdata=appdata)) or {{}}
out.write_text(f"{{os.getpid()}} {{status.get('pid')}} {{sup.port}}", encoding="utf-8")
time.sleep(600)
"""


def process_alive(pid: int) -> bool:
    """Without signalling it (os.kill(pid, 0) would terminate it on Windows)."""
    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def heap_limit(path: Path) -> int:
    conn = open_encrypted(path, fixture_db.FIXTURE_KEY, read_only=True)
    try:
        return int(conn.execute("PRAGMA hard_heap_limit").fetchone()[0])
    finally:
        conn.close()


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(ROOT / "src"), str(ROOT)]))


@pytest.fixture
def db(master_db: Path, tmp_path: Path) -> Path:
    path = tmp_path / "db.sqlcipher"
    shutil.copyfile(master_db, path)
    return path


def launcher(tmp_path: Path, db: Path) -> list[str]:
    script = tmp_path / "launch.py"
    script.write_text(
        LAUNCHER.format(branding=branding.__name__, cli=cli_main.__name__, fakes=fakes.__name__),
        encoding="utf-8",
    )
    appdata = tmp_path / "appdata"
    return [sys.executable, str(script), str(db), str(appdata), TOKEN, fixture_db.FIXTURE_KEY.hex()]


@pytest.fixture
def running(env: None, db: Path, tmp_path: Path) -> Iterator[tuple[child.HttpChild, list[Any]]]:
    port = free_port()
    set_settings(db, {"ai.http_port": port, "ai.allow_sql": True})
    changes: list[Any] = []
    sup = child.HttpChild(
        local_appdata=str(tmp_path / "appdata"),
        command=launcher(tmp_path, db),
        on_change=changes.append,
        check_every_s=0.1,
    )
    sup.start()
    deadline = time.monotonic() + 60
    while not (sup.port == port and changes[-1:] == [port]) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert sup.port == port and changes == [port], "the child did not come up"
    try:
        yield sup, changes
    finally:
        sup.stop()


def post(port: int, body: dict[str, Any], timeout: float = 30) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(
            "POST",
            "/mcp",
            body=json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {TOKEN}",
            },
        )
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, (json.loads(raw) if raw else {})
    finally:
        conn.close()


def sql_call(port: int, query: str) -> dict[str, Any]:
    status, msg = post(
        port,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "sql", "arguments": {"query": query}},
        },
    )
    assert status == 200
    return dict(msg["result"])


def test_supervisor_launches_and_stops_a_real_child(
    running: tuple[child.HttpChild, list[Any]], tmp_path: Path
) -> None:
    sup, changes = running
    assert sup.running and sup.url == f"http://127.0.0.1:{sup.port}/mcp"
    status, msg = post(sup.port or 0, {"jsonrpc": "2.0", "id": 7, "method": "ping"})
    assert status == 200 and msg == {"jsonrpc": "2.0", "id": 7, "result": {}}
    old_port = sup.port
    sup.restart()
    deadline = time.monotonic() + 60
    while not (sup.port and changes[-1] == old_port) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert sup.port == old_port and sup.failures == 0
    sup.stop()
    assert not sup.running and sup.port is None
    assert changes[0] == old_port and changes[-1] is None
    assert not child.status_path(local_appdata=str(tmp_path / "appdata")).exists()
    with pytest.raises(OSError):
        post(old_port or 0, {"jsonrpc": "2.0", "id": 8, "method": "ping"}, timeout=2)


def test_app_writes_beside_heap_exhausting_queries(
    running: tuple[child.HttpChild, list[Any]], db: Path
) -> None:
    """The reviewer's scenario: heavy AI queries next to the app's own write loop.
    The cap lives in the child, so the app's connection never sees a MemoryError."""
    sup, _ = running
    port = sup.port or 0
    heavy = "SELECT zeroblob(4e8) AS a, zeroblob(4e8) AS b"
    results: list[dict[str, Any]] = []

    def hammer() -> None:
        for _ in range(2):
            results.append(sql_call(port, heavy))

    threads = [threading.Thread(target=hammer) for _ in range(4)]
    for t in threads:
        t.start()
    conn = open_encrypted(db, fixture_db.FIXTURE_KEY)
    errors: list[str] = []
    ops = 0
    try:
        settings = DbSettingsStore(conn)
        while any(t.is_alive() for t in threads) or ops < 50:
            try:
                settings.set("export.folder", f"C:/x{ops % 3}")
                n = conn.execute(
                    "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n"
                    " WHERE i < 20000) SELECT count(*) FROM"
                    " (SELECT i FROM n ORDER BY random())"
                ).fetchone()[0]
                assert n == 20000
            except MemoryError as ex:  # pragma: no cover - the failure this test guards
                errors.append(type(ex).__name__)
            ops += 1
    finally:
        for t in threads:
            t.join(timeout=120)
        conn.close()
    assert errors == []
    assert heap_limit(db) == 0  # this process was never capped
    assert len(results) == 8
    assert all(r["isError"] and "too much memory" in r["content"][0]["text"] for r in results)
    assert sql_call(port, "SELECT 1 AS one")["isError"] is False  # the child is still fine


def test_tray_side_imports_and_sessions_leave_the_heap_alone(env: None, db: Path) -> None:
    from tallyport.mcp import server
    from tallyport.storage import cipher

    script = IMPORT_ALL.format(
        package=PACKAGE,
        child=child.__name__,
        cipher=cipher.__name__,
        data=data.__name__,
        server=server.__name__,
        fakes=fakes.__name__,
        branding=branding.__name__,
    )
    proc = subprocess.run(
        [sys.executable, "-c", script, str(db), fixture_db.FIXTURE_KEY.hex()],
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")[-2000:]
    limit, _skipped = proc.stdout.split()
    assert int(limit) == 0


def test_child_command_line(monkeypatch: pytest.MonkeyPatch) -> None:
    ident = branding.identity()
    assert child.default_command(ident)[1:] == ["-m", f"{PACKAGE}.cli"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(Path("C:/apps/x/tray.exe")))
    assert child.default_command(ident) == [str(Path("C:/apps/x") / ident.exe_cli)]


def test_launch_flags_and_backoff(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []

    class Dead:
        pid = 4242
        returncode = 3
        stdin = None

        def poll(self) -> int:
            return 3

        def wait(self, timeout: float | None = None) -> int:
            return 3

    def popen(argv: list[str], **kw: Any) -> Dead:
        calls.append({"argv": argv, **kw})
        return Dead()

    sup = child.HttpChild(
        local_appdata=str(tmp_path), command=["cli.exe"], popen=popen, max_backoff_s=8
    )
    sup.step()  # launches
    kw = calls[0]
    assert kw["argv"][:3] == ["cli.exe", child.COMMAND, child.WATCH_STDIN]
    assert kw["argv"][3].startswith(child.INSTANCE) and len(kw["argv"]) == 4
    assert kw["stdout"] is subprocess.DEVNULL and kw["stderr"] is subprocess.DEVNULL
    assert kw["stdin"] is subprocess.PIPE
    assert kw["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    waits = [sup.step() for _ in range(5)]  # each pass finds it dead at once
    backoffs = waits[0::2]
    assert backoffs == [2.0, 4.0, 8.0]

    def broken(argv: list[str], **kw: Any) -> Dead:
        raise OSError("missing exe")

    sup2 = child.HttpChild(local_appdata=str(tmp_path), command=["x"], popen=broken)
    assert sup2.step() == 2.0 and sup2.step() == 4.0
    sup2.stop()


def test_mcp_http_usage(tmp_path: Path) -> None:
    import io

    err = io.StringIO()
    rc = cli_main.main(
        ["mcp-http", "--bogus"],
        store=conftest.fixture_store(),
        local_appdata=str(tmp_path),
        err=err,
    )
    assert rc == cli_main.EXIT_USAGE and child.WATCH_STDIN in err.getvalue()


def test_mcp_http_in_process_until_stopped(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(data, "enable_heap_cap", lambda: None)  # never in the test process
    port = free_port()
    set_settings(db, {"ai.http_port": port})
    stop = threading.Event()
    rc: list[int] = []
    store = conftest.fixture_store()
    t = threading.Thread(
        target=lambda: rc.append(
            cli_main.main(
                ["mcp-http", f"{child.INSTANCE}abc123"],
                store=store,
                db_path=db,
                local_appdata=str(tmp_path),
                stop=stop,
            )
        )
    )
    t.start()
    status_file = child.status_path(local_appdata=str(tmp_path))
    deadline = time.monotonic() + 20
    while child.read_status(status_file) is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert child.read_status(status_file) == {
        "instance": "abc123",
        "port": port,
        "pid": os.getpid(),
    }
    stop.set()
    t.join(timeout=20)
    assert rc == [0] and not status_file.exists()


def test_settings_fall_back_to_defaults(tmp_path: Path) -> None:
    port, other = child._http_settings(
        conftest.fixture_store(), tmp_path / "missing.sqlcipher", branding.identity()
    )
    assert (port, other) == (47815, False)


@pytest.mark.skipif(sys.platform != "win32", reason="TerminateProcess")
def test_child_exits_when_the_tray_is_killed(env: None, db: Path, tmp_path: Path) -> None:
    """A tray killed outright never calls stop(): the child notices its stdin
    lifeline close and exits, freeing the port."""
    import signal

    port = free_port()
    set_settings(db, {"ai.http_port": port})
    script = tmp_path / "parent.py"
    script.write_text(PARENT.format(child=child.__name__), encoding="utf-8")
    out = tmp_path / "pids.txt"
    appdata = tmp_path / "appdata"
    parent = subprocess.Popen(
        [sys.executable, str(script), str(out), str(appdata), *launcher(tmp_path, db)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while not out.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        parent_pid, child_pid, seen_port = (int(x) for x in out.read_text().split())
        assert seen_port == port and process_alive(child_pid)
        os.kill(parent_pid, signal.SIGTERM)  # TerminateProcess on Windows
        deadline = time.monotonic() + 10
        while process_alive(child_pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not process_alive(child_pid), "the child outlived the killed tray"
        with socket.socket() as s:
            s.bind(("127.0.0.1", port))  # the port is free again
        assert not child.status_path(local_appdata=str(appdata)).exists()
    finally:
        parent.kill()
        parent.wait(timeout=10)


@pytest.mark.parametrize("port", [True, False, 0, -1, 65536, "47815", 4.5, None])
def test_status_file_ports_are_validated(tmp_path: Path, port: Any) -> None:
    class Alive:
        pid = 1
        returncode = None
        stdin = None

        def poll(self) -> None:
            return None

    sup = child.HttpChild(
        local_appdata=str(tmp_path), command=["x"], popen=lambda argv, **kw: Alive()
    )
    sup.step()
    path = child.status_path(local_appdata=str(tmp_path))
    path.parent.mkdir(parents=True, exist_ok=True)
    instance = sup._instance
    path.write_text(json.dumps({"instance": instance, "port": 47815}), encoding="utf-8")
    assert sup.port == 47815
    path.write_text(json.dumps({"instance": instance, "port": port}), encoding="utf-8")
    assert sup.port is None
