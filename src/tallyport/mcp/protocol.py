# SPDX-License-Identifier: Apache-2.0
"""JSON-RPC 2.0 and the MCP methods, independent of the transport (D11).

The server offers tools and resources only, the parts every client supports. It
negotiates the protocol revision at `initialize`: a client asking for a supported
revision gets it back, any other request gets the newest one (the client then
decides whether it can continue). Requests that arrive without an `initialize`
are still answered, so a stateless client or a reconnecting HTTP client works.

Nothing here raises to the transport: malformed input becomes a JSON-RPC error,
and a tool's own problems come back as a tool result with `isError` set and a
next step in its text.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Protocol

log = logging.getLogger(__name__)

LATEST_VERSION: Final = "2026-07-28"
SUPPORTED_VERSIONS: Final = (LATEST_VERSION, "2025-11-25", "2025-06-18")

# JSON-RPC 2.0 error codes, plus MCP's resource-not-found.
PARSE_ERROR: Final = -32700
INVALID_REQUEST: Final = -32600
METHOD_NOT_FOUND: Final = -32601
INVALID_PARAMS: Final = -32602
INTERNAL_ERROR: Final = -32603
RESOURCE_NOT_FOUND: Final = -32002

# The largest message either transport accepts.
MAX_MESSAGE_BYTES: Final = 1_000_000
# The longest tool result text, and the most of any client value echoed in a message.
MAX_RESULT_CHARS: Final = 8000
ECHO_CHARS: Final = 64

_NOTIFICATIONS_IGNORED: Final = frozenset(
    {
        "notifications/initialized",
        "notifications/cancelled",
        "notifications/progress",
        "notifications/roots/list_changed",
    }
)


@dataclass(frozen=True)
class ToolResult:
    """What a tool returns: compact text, and whether it is an error the model can act on."""

    text: str
    is_error: bool = False


class UnknownTool(Exception):
    """No tool by that name is offered (now)."""


class UnknownResource(Exception):
    """No resource at that URI."""


class Backend(Protocol):
    """The tools and resources a Server exposes (implemented by `tools.Toolbox`)."""

    def tool_definitions(self) -> list[dict[str, Any]]: ...

    def call_tool(self, name: str, arguments: Mapping[str, Any]) -> ToolResult:
        """Raises UnknownTool; every other problem is a ToolResult with is_error."""
        ...

    def resource_list(self) -> list[dict[str, Any]]: ...

    def read_resource(self, uri: str) -> tuple[str, str]:
        """(mime type, text); raises UnknownResource."""
        ...


def negotiate(requested: Any) -> str:
    """The revision to answer `initialize` with."""
    if isinstance(requested, str) and requested in SUPPORTED_VERSIONS:
        return requested
    return LATEST_VERSION


def error_response(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def dumps(message: Mapping[str, Any]) -> str:
    """One line of ASCII JSON: newlines and every non-ASCII character (a lone
    surrogate included) are escaped, so encoding the line can never fail."""
    return json.dumps(message, ensure_ascii=True, separators=(",", ":"))


def echo(value: str) -> str:
    """A client value, short enough to quote back in a message."""
    return value[:ECHO_CHARS] + ("…" if len(value) > ECHO_CHARS else "")


def cap(text: str) -> str:
    """Tool result text within MAX_RESULT_CHARS."""
    if len(text) <= MAX_RESULT_CHARS:
        return text
    return text[: MAX_RESULT_CHARS - 20] + "\n[result cut short]"


class _RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class Server:
    """Answers MCP messages for one backend. Stateless, so one instance can serve
    every stdio line and every HTTP request at once."""

    def __init__(
        self,
        backend: Backend,
        *,
        name: str,
        version: str,
        instructions: str | None = None,
    ) -> None:
        self.backend = backend
        self.name = name
        self.version = version
        self.instructions = instructions

    # --- entry points ---------------------------------------------------------------------
    def handle_text(self, text: str | bytes) -> str | None:
        """Parse one message and answer it; None for notifications and responses."""
        if len(text) > MAX_MESSAGE_BYTES:
            return dumps(error_response(None, INVALID_REQUEST, "message too large"))
        try:
            message = json.loads(text)
        except ValueError, RecursionError:  # RecursionError: nested too deeply
            return dumps(error_response(None, PARSE_ERROR, "parse error: not valid JSON"))
        response = self.handle(message)
        return None if response is None else dumps(response)

    def handle(self, message: Any) -> dict[str, Any] | None:
        if isinstance(message, list):
            return error_response(None, INVALID_REQUEST, "batches are not supported")
        if not isinstance(message, dict):
            return error_response(None, INVALID_REQUEST, "a request must be a JSON object")
        if "method" not in message:
            if "result" in message or "error" in message:
                return None  # a client's response; this server sends no requests
            return error_response(_safe_id(message), INVALID_REQUEST, "missing method")
        is_notification = "id" not in message
        msg_id = message.get("id")
        if not is_notification and not _valid_id(msg_id):
            return error_response(None, INVALID_REQUEST, "id must be a string or an integer")
        method = message.get("method")
        if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
            if is_notification:
                return None
            return error_response(msg_id, INVALID_REQUEST, "not a JSON-RPC 2.0 request")
        params = message.get("params", {})
        if params is None:
            params = {}
        if is_notification:
            if method not in _NOTIFICATIONS_IGNORED:
                log.debug("ignored notification %s", echo(method))
            return None
        try:
            if not isinstance(params, dict):
                raise _RpcError(INVALID_PARAMS, "params must be an object")
            result = self._dispatch(method, params)
        except _RpcError as ex:
            return error_response(msg_id, ex.code, ex.message)
        except Exception as ex:
            log.error("internal error in %s: %s", echo(method), type(ex).__name__)
            return error_response(msg_id, INTERNAL_ERROR, "internal error; details in the log")
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    # --- methods --------------------------------------------------------------------------
    def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            return self._initialize(params)
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": self.backend.tool_definitions()}
        if method == "tools/call":
            return self._call_tool(params)
        if method == "resources/list":
            return {"resources": self.backend.resource_list()}
        if method == "resources/templates/list":
            return {"resourceTemplates": []}
        if method == "resources/read":
            return self._read_resource(params)
        raise _RpcError(METHOD_NOT_FOUND, f"method not found: {echo(method)}")

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {
            "protocolVersion": negotiate(params.get("protocolVersion")),
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"listChanged": False, "subscribe": False},
            },
            "serverInfo": {"name": self.name, "version": self.version},
        }
        if self.instructions:
            result["instructions"] = self.instructions
        return result

    def _call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(name, str):
            raise _RpcError(INVALID_PARAMS, "tools/call needs a tool name")
        if not isinstance(arguments, dict):
            raise _RpcError(INVALID_PARAMS, "arguments must be an object")
        try:
            outcome = self.backend.call_tool(name, arguments)
        except UnknownTool:
            raise _RpcError(INVALID_PARAMS, f"unknown tool: {echo(name)}") from None
        except Exception as ex:
            log.error("tool %s failed: %s", echo(name), type(ex).__name__)
            outcome = ToolResult("Internal error in this tool; details are in the log.", True)
        return {
            "content": [{"type": "text", "text": cap(outcome.text)}],
            "isError": outcome.is_error,
        }

    def _read_resource(self, params: dict[str, Any]) -> dict[str, Any]:
        uri = params.get("uri")
        if not isinstance(uri, str):
            raise _RpcError(INVALID_PARAMS, "resources/read needs a uri")
        try:
            mime, text = self.backend.read_resource(uri)
        except UnknownResource:
            raise _RpcError(RESOURCE_NOT_FOUND, f"resource not found: {echo(uri)}") from None
        return {"contents": [{"uri": uri, "mimeType": mime, "text": text}]}


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool))


def _safe_id(message: Mapping[str, Any]) -> Any:
    value = message.get("id")
    return value if _valid_id(value) else None
