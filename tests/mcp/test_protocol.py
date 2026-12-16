# SPDX-License-Identifier: Apache-2.0
"""JSON-RPC 2.0 and the MCP methods (D11), on a stub backend."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import pytest

from tallyport.mcp import protocol
from tallyport.mcp.protocol import Server, ToolResult, UnknownResource, UnknownTool


class StubBackend:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def tool_definitions(self) -> list[dict[str, Any]]:
        return [{"name": "echo", "description": "Echo.", "inputSchema": {"type": "object"}}]

    def call_tool(self, name: str, arguments: Mapping[str, Any]) -> ToolResult:
        self.calls.append((name, dict(arguments)))
        if name == "boom":
            raise RuntimeError("secret detail that must not leak")
        if name != "echo":
            raise UnknownTool(name)
        return ToolResult(f"echo {arguments.get('x', '')}", is_error=arguments.get("x") == "bad")

    def resource_list(self) -> list[dict[str, Any]]:
        return [{"uri": "x://a", "name": "a"}]

    def read_resource(self, uri: str) -> tuple[str, str]:
        if uri != "x://a":
            raise UnknownResource(uri)
        return "text/plain", "A"


@pytest.fixture
def server() -> Server:
    return Server(StubBackend(), name="test", version="1.2.3", instructions="Be brief.")


def rpc(server: Server, method: str, params: Any = None, msg_id: Any = 1) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        msg["params"] = params
    out = server.handle_text(json.dumps(msg))
    assert out is not None and "\n" not in out
    result: dict[str, Any] = json.loads(out)
    return result


@pytest.mark.parametrize("version", protocol.SUPPORTED_VERSIONS)
def test_initialize_echoes_a_supported_revision(server: Server, version: str) -> None:
    res = rpc(server, "initialize", {"protocolVersion": version, "capabilities": {}})["result"]
    assert res["protocolVersion"] == version
    assert set(res["capabilities"]) == {"tools", "resources"}
    assert res["serverInfo"] == {"name": "test", "version": "1.2.3"}
    assert res["instructions"] == "Be brief."


@pytest.mark.parametrize("asked", ["2024-11-05", "2099-01-01", None, 7])
def test_initialize_offers_the_latest_for_anything_else(server: Server, asked: Any) -> None:
    res = rpc(server, "initialize", {"protocolVersion": asked})["result"]
    assert res["protocolVersion"] == protocol.LATEST_VERSION
    assert len(protocol.SUPPORTED_VERSIONS) == 3


def test_ping_and_lists(server: Server) -> None:
    assert rpc(server, "ping")["result"] == {}
    assert rpc(server, "tools/list")["result"]["tools"][0]["name"] == "echo"
    assert rpc(server, "resources/list")["result"]["resources"][0]["uri"] == "x://a"
    assert rpc(server, "resources/templates/list")["result"] == {"resourceTemplates": []}
    read = rpc(server, "resources/read", {"uri": "x://a"})["result"]
    assert read == {"contents": [{"uri": "x://a", "mimeType": "text/plain", "text": "A"}]}


def test_tool_call_results_and_tool_errors(server: Server) -> None:
    ok = rpc(server, "tools/call", {"name": "echo", "arguments": {"x": "hi"}})["result"]
    assert ok == {"content": [{"type": "text", "text": "echo hi"}], "isError": False}
    bad = rpc(server, "tools/call", {"name": "echo", "arguments": {"x": "bad"}})["result"]
    assert bad["isError"] is True
    no_args = rpc(server, "tools/call", {"name": "echo", "arguments": None})["result"]
    assert no_args["content"][0]["text"] == "echo "


def test_a_crashing_tool_is_a_tool_error_without_details(server: Server) -> None:
    res = rpc(server, "tools/call", {"name": "boom"})["result"]
    assert res["isError"] is True
    assert "secret" not in res["content"][0]["text"]


@pytest.mark.parametrize(
    ("method", "params", "code"),
    [
        ("tools/call", {"name": "nope"}, protocol.INVALID_PARAMS),
        ("tools/call", {}, protocol.INVALID_PARAMS),
        ("tools/call", {"name": "echo", "arguments": [1]}, protocol.INVALID_PARAMS),
        ("resources/read", {"uri": "x://missing"}, protocol.RESOURCE_NOT_FOUND),
        ("resources/read", {}, protocol.INVALID_PARAMS),
        ("prompts/list", None, protocol.METHOD_NOT_FOUND),
        ("ping", [1, 2], protocol.INVALID_PARAMS),
    ],
)
def test_method_errors(server: Server, method: str, params: Any, code: int) -> None:
    res = rpc(server, method, params, msg_id="abc")
    assert res["id"] == "abc" and res["error"]["code"] == code


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("{not json", protocol.PARSE_ERROR),
        ("[]", protocol.INVALID_REQUEST),
        ('[{"jsonrpc":"2.0","id":1,"method":"ping"}]', protocol.INVALID_REQUEST),
        ('"hello"', protocol.INVALID_REQUEST),
        ('{"jsonrpc":"2.0","id":1}', protocol.INVALID_REQUEST),
        ('{"jsonrpc":"1.0","id":1,"method":"ping"}', protocol.INVALID_REQUEST),
        ('{"jsonrpc":"2.0","id":true,"method":"ping"}', protocol.INVALID_REQUEST),
        ('{"jsonrpc":"2.0","id":null,"method":"ping"}', protocol.INVALID_REQUEST),
        ('{"jsonrpc":"2.0","id":{"a":1},"method":"ping"}', protocol.INVALID_REQUEST),
        ('{"jsonrpc":"2.0","id":1,"method":5}', protocol.INVALID_REQUEST),
    ],
)
def test_malformed_input_gets_errors(server: Server, text: str, code: int) -> None:
    out = server.handle_text(text)
    assert out is not None
    assert json.loads(out)["error"]["code"] == code


def test_oversized_message(server: Server) -> None:
    out = server.handle_text("x" * (protocol.MAX_MESSAGE_BYTES + 1))
    assert out is not None and json.loads(out)["error"]["code"] == protocol.INVALID_REQUEST


def test_notifications_and_responses_get_no_answer(server: Server) -> None:
    for text in (
        '{"jsonrpc":"2.0","method":"notifications/initialized"}',
        '{"jsonrpc":"2.0","method":"notifications/whatever","params":{}}',
        '{"jsonrpc":"2.0","method":"tools/call","params":{"name":"echo"}}',
        '{"jsonrpc":"1.0","method":"x"}',
        '{"jsonrpc":"2.0","id":5,"result":{}}',
        '{"jsonrpc":"2.0","id":5,"error":{"code":1,"message":"m"}}',
    ):
        assert server.handle_text(text) is None
    assert isinstance(server.backend, StubBackend)
    assert server.backend.calls == []  # a notification never runs a tool


def test_internal_errors_are_contained() -> None:
    class Broken(StubBackend):
        def tool_definitions(self) -> list[dict[str, Any]]:
            raise RuntimeError("s3cr3t")

    res = rpc(Server(Broken(), name="t", version="0"), "tools/list")
    assert res["error"]["code"] == protocol.INTERNAL_ERROR
    assert "s3cr3t" not in res["error"]["message"]


def test_no_instructions_key_when_none() -> None:
    res = rpc(Server(StubBackend(), name="t", version="0"), "initialize", {})["result"]
    assert "instructions" not in res


@pytest.mark.parametrize(
    "text",
    ["[" * 200_000, '{"a":' * 200_000, '{"jsonrpc":"2.0","id":1,"method":"\\ud800"}'],
)
def test_hostile_input_never_raises(server: Server, text: str) -> None:
    out = server.handle_text(text)
    assert out is not None
    out.encode("ascii")  # always encodable, even with a lone surrogate echoed
    assert "error" in json.loads(out)


def test_echoed_values_and_results_are_capped() -> None:
    class Big(StubBackend):
        def call_tool(self, name: str, arguments: Mapping[str, Any]) -> ToolResult:
            if name == "big":
                return ToolResult("x" * 200_000)
            return super().call_tool(name, arguments)

    server = Server(Big(), name="t", version="0")
    res = rpc(server, "tools/call", {"name": "big"})["result"]["content"][0]["text"]
    assert len(res) <= protocol.MAX_RESULT_CHARS
    for method, params in (
        ("tools/call", {"name": "n" * 200_000}),
        ("resources/read", {"uri": "u" * 200_000}),
        ("m" * 200_000, {}),
    ):
        out = server.handle_text(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        )
        assert out is not None and len(out) < 300
