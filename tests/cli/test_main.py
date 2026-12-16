# SPDX-License-Identifier: Apache-2.0
"""The console CLI: `mcp` over stdio (nothing but protocol on stdout) and the
reader commands (D10, rule 24)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from tallyport.branding import identity
from tallyport.cli import main as cli
from tallyport.mcp import data, protocol, stdio
from tallyport.mcp.server import build_server, reader_opener
from tallyport.mcp.tools import Toolbox
from tallyport.testing import fixture_db
from tallyport.testing.fakes import MemorySecretStore

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("cli") / "fixture.sqlcipher"
    fixture_db.build(path).close()
    return path


def store() -> MemorySecretStore:
    return MemorySecretStore({identity().cred_db_key: fixture_db.FIXTURE_KEY.hex()})


def lines(*messages: Any) -> bytes:
    return b"".join(
        (m if isinstance(m, bytes) else json.dumps(m).encode()) + b"\n" for m in messages
    )


def req(i: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}


SESSION = [
    req(1, "initialize", {"protocolVersion": protocol.LATEST_VERSION, "capabilities": {}}),
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    req(2, "tools/list"),
    req(3, "tools/call", {"name": "status", "arguments": {}}),
    b"{broken json",
    b"\xff\xfe not utf-8",
    b"   ",
    req(4, "ping"),
]


@pytest.fixture(autouse=True)
def no_heap_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """In-process runs must not cap this test process's SQLite heap (it can't be lifted)."""
    monkeypatch.setattr(data, "enable_heap_cap", lambda: None)


def run_mcp(db: Path, tmp_path: Path, payload: bytes) -> tuple[list[dict[str, Any]], int]:
    out = io.BytesIO()
    code = cli.main(
        ["mcp"],
        store=store(),
        db_path=db,
        local_appdata=str(tmp_path),
        stdin=io.BytesIO(payload),
        stdout=out,
    )
    return [json.loads(x) for x in out.getvalue().splitlines()], code


def test_mcp_session_in_process(db: Path, tmp_path: Path) -> None:
    replies, code = run_mcp(db, tmp_path, lines(*SESSION))
    assert code == 0
    assert [r.get("id") for r in replies] == [1, 2, 3, None, None, 4]
    assert replies[0]["result"]["protocolVersion"] == protocol.LATEST_VERSION
    assert len(replies[1]["result"]["tools"]) == 9  # sql is off by default
    assert "data as of" in replies[2]["result"]["content"][0]["text"]
    assert replies[3]["error"]["code"] == protocol.PARSE_ERROR
    assert replies[4]["error"]["code"] == protocol.PARSE_ERROR
    log = (identity().log_dir(str(tmp_path)) / "cli.log").read_text(encoding="utf-8")
    assert "MCP stdio server started" in log
    assert "Houndstooth" not in log  # no result data in the log


def test_stray_prints_never_reach_the_protocol_stream(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Toolbox.call_tool

    def noisy(self: Toolbox, name: str, arguments: Any) -> Any:
        print("debug output that would corrupt the stream")
        return original(self, name, arguments)

    monkeypatch.setattr(Toolbox, "call_tool", noisy)
    replies, _ = run_mcp(db, tmp_path, lines(req(1, "tools/call", {"name": "status"})))
    assert len(replies) == 1 and replies[0]["id"] == 1
    assert sys.stdout is not None and not isinstance(sys.stdout, cli._Sink)


def test_oversized_line_is_refused_and_the_loop_continues() -> None:
    server = build_server(reader_opener(MemorySecretStore()))
    payload = b"x" * (protocol.MAX_MESSAGE_BYTES + 10) + b"\n" + lines(req(9, "ping"))
    out = io.BytesIO()
    stdio.serve(server, io.BytesIO(payload), out)
    replies = [json.loads(x) for x in out.getvalue().splitlines()]
    assert replies[0]["error"]["code"] == protocol.INVALID_REQUEST
    assert replies[1] == {"jsonrpc": "2.0", "id": 9, "result": {}}


def test_hostile_lines_never_end_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    server = build_server(reader_opener(MemorySecretStore()))
    payload = (
        b"[" * 200_000
        + b"\n"
        + b'{"jsonrpc":"2.0","id":1,"method":"\\ud800"}\n'
        + b'{"jsonrpc":"2.0","id":"\\udfff","method":"ping"}\n'
        + lines(req(2, "ping"))
    )
    out = io.BytesIO()
    stdio.serve(server, io.BytesIO(payload), out)
    replies = [json.loads(x) for x in out.getvalue().splitlines()]
    assert replies[0]["error"]["code"] == protocol.PARSE_ERROR
    assert replies[1]["error"]["code"] == protocol.METHOD_NOT_FOUND
    assert replies[-1] == {"jsonrpc": "2.0", "id": 2, "result": {}}

    def broken(text: str) -> str:
        raise RuntimeError("s3cr3t")

    monkeypatch.setattr(server, "handle_text", broken)
    out = io.BytesIO()
    stdio.serve(server, io.BytesIO(lines(req(3, "ping"), req(4, "ping"))), out)
    replies = [json.loads(x) for x in out.getvalue().splitlines()]
    assert [r["error"]["code"] for r in replies] == [protocol.INTERNAL_ERROR] * 2
    assert b"s3cr3t" not in out.getvalue()


def test_missing_key_is_a_tool_message_not_a_crash(tmp_path: Path, db: Path) -> None:
    out = io.BytesIO()
    code = cli.main(
        ["mcp"],
        store=MemorySecretStore(),
        db_path=db,
        local_appdata=str(tmp_path),
        stdin=io.BytesIO(lines(req(1, "tools/call", {"name": "accounts"}))),
        stdout=out,
    )
    reply = json.loads(out.getvalue())
    assert code == 0 and reply["result"]["isError"] is True
    assert "needs attention" in reply["result"]["content"][0]["text"]


def test_mcp_takes_no_arguments(tmp_path: Path) -> None:
    err = io.StringIO()
    code = cli.main(
        ["mcp", "--x"],
        store=store(),
        local_appdata=str(tmp_path),
        stdin=io.BytesIO(),
        stdout=io.BytesIO(),
        err=err,
    )
    assert code == cli.EXIT_USAGE and "no arguments" in err.getvalue()


def test_reader_commands(db: Path, tmp_path: Path) -> None:
    out, err = io.StringIO(), io.StringIO()
    common: dict[str, Any] = {
        "store": store(),
        "db_path": db,
        "local_appdata": str(tmp_path),
        "out": out,
        "err": err,
    }
    assert cli.main(["views"], **common) == 0
    assert "v_transactions" in out.getvalue()
    assert cli.main(["query", "SELECT COUNT(*) AS n FROM v_accounts"], **common) == 0
    assert "n\n7\n" in out.getvalue()
    assert cli.main(["describe", "v_spending"], **common) == 0
    assert cli.main(["query", "SELECT * FROM accounts"], **common) == 2


def test_usage_and_help(tmp_path: Path) -> None:
    out, err = io.StringIO(), io.StringIO()
    kw: dict[str, Any] = {"store": store(), "local_appdata": str(tmp_path), "out": out, "err": err}
    assert cli.main([], **kw) == cli.EXIT_USAGE and "usage:" in err.getvalue()
    assert cli.main(["frobnicate"], **kw) == cli.EXIT_USAGE
    assert cli.main(["--help"], **kw) == 0 and "mcp" in out.getvalue()
    assert identity().exe_cli.removesuffix(".exe") in out.getvalue()


def test_internal_error_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("s3cr3t")

    monkeypatch.setattr(cli, "build_server", boom)
    err = io.StringIO()
    code = cli.main(
        ["mcp"],
        store=store(),
        local_appdata=str(tmp_path),
        stdin=io.BytesIO(),
        stdout=io.BytesIO(),
        err=err,
    )
    assert code == cli.EXIT_INTERNAL
    assert "RuntimeError" in err.getvalue() and "s3cr3t" not in err.getvalue()


def test_default_store_is_the_credential_manager_store() -> None:
    from tallyport.secrets.wincred import WinCredStore

    s = cli._default_store(identity())
    assert isinstance(s, WinCredStore)  # constructed only, never read here


def test_real_process_writes_only_protocol_to_stdout(db: Path, tmp_path: Path) -> None:
    """A child process with real pipes, as an MCP client launches it."""
    script = tmp_path / "launch.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import sys
            from pathlib import Path
            from {identity.__module__} import identity
            from {cli.__name__} import main
            from {fixture_db.__name__} import FIXTURE_KEY
            from {MemorySecretStore.__module__} import MemorySecretStore
            print("noise before the server starts")
            s = MemorySecretStore({{identity().cred_db_key: FIXTURE_KEY.hex()}})
            code = main(["mcp"], store=s, db_path=Path({str(db)!r}),
                        local_appdata={str(tmp_path)!r})
            sys.exit(code)
            """
        ),
        encoding="utf-8",
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT)])}
    proc = subprocess.run(
        [sys.executable, str(script)],
        input=lines(*SESSION),
        capture_output=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    out = proc.stdout.splitlines()
    assert out[0] == b"noise before the server starts"  # the launcher's own print
    replies = [json.loads(x) for x in out[1:]]
    assert all(r["jsonrpc"] == "2.0" for r in replies)
    assert [r.get("id") for r in replies] == [1, 2, 3, None, None, 4]
    assert proc.stderr == b""


def test_mcp_turns_the_heap_cap_on(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    monkeypatch.setattr(data, "enable_heap_cap", lambda: calls.append(1))
    run_mcp(db, tmp_path, lines(req(1, "ping")))
    assert calls == [1]
    out = io.StringIO()
    cli.main(["views"], store=store(), db_path=db, local_appdata=str(tmp_path), out=out)
    assert calls == [1]  # the reader commands don't
