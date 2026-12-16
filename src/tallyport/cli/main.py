# SPDX-License-Identifier: Apache-2.0
"""The console CLI (D10). It's a console build because MCP over stdio and `query`
need standard input and output.

    <cli> mcp                     the MCP server over stdio (MCP clients launch this)
    <cli> mcp-http                the MCP server over Streamable HTTP (the tray runs it)
    <cli> query "SQL" [...]       read-only SQL over the views (tallyport.reader.cli)
    <cli> describe [NAME]         what a view and its columns mean
    <cli> views                   the view names

File logging (scrubbed) is set up first (rule 19). In `mcp` mode, standard output
carries protocol messages only: `sys.stdout` is pointed at a sink before anything
else runs, and the protocol writes to the original stream's buffer (rule 24).
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import BinaryIO, Final, TextIO

from tallyport.branding import Identity, identity
from tallyport.contracts.platform import SecretStore
from tallyport.mcp import child, data, stdio
from tallyport.mcp.server import build_server, reader_opener
from tallyport.reader import SqlReader, open_reader
from tallyport.reader import cli as reader_cli
from tallyport.secrets.logsetup import setup_logging

log = logging.getLogger(__name__)

EXIT_OK: Final = 0
EXIT_USAGE: Final = 64
EXIT_INTERNAL: Final = 70
READER_COMMANDS: Final = ("query", "describe", "views")


class _Sink:
    """Stands in for sys.stdout in mcp mode: stray writes are dropped and noted."""

    encoding = "utf-8"

    def __init__(self) -> None:
        self.noted = False

    def write(self, text: str) -> int:
        if text and not self.noted:
            self.noted = True
            log.warning("a stray write to standard output was dropped (MCP mode)")
        return len(text)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


def _usage(ident: Identity) -> str:
    prog = ident.exe_cli.removesuffix(".exe")
    return (
        f"usage: {prog} {{mcp,mcp-http,query,describe,views}} ...\n"
        "  mcp                  serve the read-only MCP server over stdio\n"
        "  mcp-http             serve it over Streamable HTTP until stopped (the tray runs this)\n"
        '  query "SQL"          read-only SQL over the views (see query --help)\n'
        "  describe [NAME]      what a view and its columns mean\n"
        "  views                list the views\n"
    )


def _default_store(ident: Identity) -> SecretStore:
    from tallyport.secrets.wincred import WinCredStore  # Windows-only import, kept late

    return WinCredStore(ident)


def main(
    argv: Sequence[str] | None = None,
    *,
    store: SecretStore | None = None,
    db_path: Path | None = None,
    ident: Identity | None = None,
    local_appdata: str | None = None,
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
    stop: threading.Event | None = None,
) -> int:
    ident = ident or identity()
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args else ""
    real_stdout = sys.stdout
    if command == "mcp":
        protocol_out = stdout if stdout is not None else sys.stdout.buffer
        protocol_in = stdin if stdin is not None else sys.stdin.buffer
        real_stdout.flush()  # anything printed earlier goes out before the protocol
        sys.stdout = _Sink()  # nothing but protocol messages on the real stdout
    setup = setup_logging("cli", identity=ident, local_appdata=local_appdata)
    try:
        the_store = store if store is not None else _default_store(ident)
        if command == "mcp":
            if len(args) > 1:
                (err or sys.stderr).write("mcp takes no arguments\n")
                return EXIT_USAGE
            data.enable_heap_cap()  # this process serves MCP only (see data.enable_heap_cap)
            server = build_server(reader_opener(the_store, path=db_path, ident=ident), ident=ident)
            stdio.serve(server, protocol_in, protocol_out)
            return EXIT_OK
        if command == child.COMMAND:
            options = args[1:]
            instances = [
                a.removeprefix(child.INSTANCE) for a in options if a.startswith(child.INSTANCE)
            ]
            extra = [
                a for a in options if a != child.WATCH_STDIN and not a.startswith(child.INSTANCE)
            ]
            if (
                extra
                or len(instances) > 1
                or not all(i.isalnum() and len(i) <= 32 for i in instances)
            ):
                (err or sys.stderr).write(
                    f"{child.COMMAND} takes only {child.WATCH_STDIN} and {child.INSTANCE}ID\n"
                )
                return EXIT_USAGE
            watch = (stdin or sys.stdin.buffer) if child.WATCH_STDIN in args else None
            return child.run_http_child(
                the_store,
                db_path=db_path,
                ident=ident,
                local_appdata=local_appdata,
                watch=watch,
                stop=stop,
                instance=instances[0] if instances else "",
            )
        if command in READER_COMMANDS:

            def factory() -> SqlReader:
                return open_reader(the_store, path=db_path, ident=ident)

            return reader_cli.main(args, factory, out=out, err=err)
        help_wanted = command in ("-h", "--help", "help")
        stream = (out or sys.stdout) if help_wanted else (err or sys.stderr)
        stream.write(_usage(ident))
        return EXIT_OK if help_wanted else EXIT_USAGE
    except Exception as ex:
        log.exception("cli %s failed", command[:16])
        (err or sys.stderr).write(f"internal error ({type(ex).__name__}); details in the log\n")
        return EXIT_INTERNAL
    finally:
        setup.restore()
        sys.stdout = real_stdout


if __name__ == "__main__":
    raise SystemExit(main())
