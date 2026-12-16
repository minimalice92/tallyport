# SPDX-License-Identifier: Apache-2.0
"""The stdio transport: one JSON-RPC message per line on standard input and output.

Standard output carries protocol messages and nothing else (rule 24): the caller
hands this module the real output stream and points `sys.stdout` elsewhere first
(see `cli.main`), so a stray print can't corrupt the stream. A line that is too
long, not UTF-8 or not JSON gets a JSON-RPC error and the loop carries on; only
the end of input stops it.
"""

from __future__ import annotations

import logging
from typing import BinaryIO

from tallyport.mcp.protocol import (
    INTERNAL_ERROR,
    INVALID_REQUEST,
    MAX_MESSAGE_BYTES,
    PARSE_ERROR,
    Server,
    dumps,
    error_response,
)

log = logging.getLogger(__name__)


def _write(out: BinaryIO, text: str) -> None:
    out.write(text.encode("utf-8", errors="replace") + b"\n")
    out.flush()


def serve(server: Server, stdin: BinaryIO, stdout: BinaryIO) -> None:
    """Answer messages until standard input closes."""
    log.info("MCP stdio server started")
    while True:
        raw = stdin.readline(MAX_MESSAGE_BYTES + 1)
        if not raw:
            break
        if len(raw) > MAX_MESSAGE_BYTES and not raw.endswith(b"\n"):
            while True:  # drop the rest of the oversized line
                rest = stdin.readline(MAX_MESSAGE_BYTES)
                if not rest or rest.endswith(b"\n"):
                    break
            _write(stdout, dumps(error_response(None, INVALID_REQUEST, "message too large")))
            continue
        line = raw.strip()
        if not line:
            continue
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError:
            _write(stdout, dumps(error_response(None, PARSE_ERROR, "parse error: not UTF-8")))
            continue
        try:
            reply = server.handle_text(text)
        except Exception as ex:  # never end the session over one message
            log.error("MCP stdio message failed: %s", type(ex).__name__)
            reply = dumps(error_response(None, INTERNAL_ERROR, "internal error"))
        if reply is not None:
            _write(stdout, reply)
    log.info("MCP stdio server stopped: input closed")
