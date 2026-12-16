# SPDX-License-Identifier: Apache-2.0
"""Direct provider on recorded Plaid responses through a mocked httpx transport:
the provider contract (exact bodies, Decimal amounts, request_id, errors by
error_code, rule 7 Link settings, Sandbox-only helpers) plus rule 12 (explicit
environment, own httpx.Client with timeouts and pool limits)."""

from __future__ import annotations

import ast
import datetime as dt
import json
import threading
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from tallyport.contracts import products
from tallyport.contracts.provider import (
    POOL_MAX_CONNECTIONS,
    TIMEOUT_CONNECT,
    TIMEOUT_READ,
    TIMEOUT_REFRESH,
    ConnectionProvider,
    Environment,
    InvestmentWindow,
    LinkRequest,
    LinkToken,
    ProviderError,
    RawResponse,
    SandboxItemSpec,
    SyncPageRequest,
    decimal_fields_ok,
)
from tallyport.providers import direct
from tallyport.providers.direct import DirectProvider, build_http_client, from_secret_store
from tests.providers.mock_plaid import CLIENT_ID, RECORDED, SECRET, MockPlaid

SRC = Path(direct.__file__).resolve().parents[1]  # the package root


@pytest.fixture
def plaid() -> MockPlaid:
    return MockPlaid()


def recorded_text(user: str, prefix: str) -> str:
    (path,) = (RECORDED / user).glob(f"{prefix}_*.json")
    return path.read_text(encoding="utf-8")


# --- contract --------------------------------------------------------------------------


def test_direct_satisfies_the_protocol(plaid: MockPlaid) -> None:
    p = plaid.provider()
    assert isinstance(p, ConnectionProvider)
    assert p.name == "direct"
    assert p.environment is Environment.SANDBOX
    lim = p.limits()
    assert lim.max_connections == 10
    assert lim.slots_returned_on_removal is False
    assert lim.production_request_is_one_way is True
    assert p.capabilities().manual_refresh


@pytest.mark.parametrize("user", ["user_good", "user_transactions_dynamic"])
def test_every_read_endpoint_keeps_the_exact_body_and_decimals(plaid: MockPlaid, user: str) -> None:
    plaid.load_recorded(user)
    p = plaid.provider()
    window = InvestmentWindow(dt.date(2025, 1, 1), dt.date(2026, 12, 14))
    calls: list[tuple[str, RawResponse]] = [
        ("03", p.get_item("access-sandbox-x")),
        ("04", p.get_accounts("access-sandbox-x")),
        ("05", p.sync_transactions("access-sandbox-x", SyncPageRequest(cursor=None))),
        ("08", p.get_recurring("access-sandbox-x")),
        ("09", p.get_liabilities("access-sandbox-x")),
        ("10", p.get_holdings("access-sandbox-x")),
        ("11", p.get_investment_transactions("access-sandbox-x", window)),
        ("12", p.remove_item("access-sandbox-x")),
    ]
    for prefix, resp in calls:
        text = recorded_text(user, prefix)
        assert resp.text == text, resp.endpoint
        assert resp.data == json.loads(text, parse_float=Decimal)
        assert decimal_fields_ok(resp.data), resp.endpoint
        assert resp.request_id == json.loads(text)["request_id"]
        assert resp.http_status == 200
        assert resp.plaid_api_version == "2020-09-14"
        assert resp.duration_ms >= 0
    p.close()


def test_sub_cent_balances_survive_exactly(plaid: MockPlaid) -> None:
    plaid.json(
        "/accounts/get",
        {"accounts": [{"balances": {"current": 0}}], "request_id": "r1"},
    )
    plaid.reply("/accounts/get", (200, '{"accounts":[{"balances":{"current":23631.9805}}]}'))
    p = plaid.provider()
    p.get_accounts("t")
    resp = p.get_accounts("t")
    current = resp.data["accounts"][0]["balances"]["current"]
    assert current == Decimal("23631.9805") and isinstance(current, Decimal)
    assert resp.request_id is None


def test_sandbox_item_is_created_then_exchanged_at_once(plaid: MockPlaid) -> None:
    plaid.load_recorded("user_good")
    p = plaid.provider()
    ex = p.sandbox_create_item(SandboxItemSpec(institution_id="ins_109508"))
    assert ex.item_id == "LJ55VyldM1fLrz6xQ6d1HekeeP1lgVHL3JnAL"
    assert ex.access_token == "access-sandbox-REDACTED"
    assert ex.response.endpoint == "/item/public_token/exchange"
    create = plaid.sent_to("/sandbox/public_token/create")[0].body
    assert create["institution_id"] == "ins_109508"
    assert create["initial_products"] == ["transactions"]
    assert create["options"]["transactions"] == {"days_requested": 730}
    exch = plaid.sent_to("/item/public_token/exchange")[0].body
    assert exch["public_token"] == "public-sandbox-REDACTED"
    # exactly one Item: one create, one exchange
    assert [s.path for s in plaid.sent] == [
        "/sandbox/public_token/create",
        "/item/public_token/exchange",
    ]


def test_sandbox_helpers_refused_in_production_without_calling_plaid(plaid: MockPlaid) -> None:
    p = plaid.provider(Environment.PRODUCTION)
    with pytest.raises(ProviderError) as ex:
        p.sandbox_create_item(SandboxItemSpec(institution_id="ins_1"))
    assert ex.value.error_code == "SANDBOX_ONLY"
    with pytest.raises(ProviderError) as ex:
        p.sandbox_reset_login("t")
    assert ex.value.error_code == "SANDBOX_ONLY"
    assert plaid.sent == []


def test_sandbox_reset_login(plaid: MockPlaid) -> None:
    plaid.json("/sandbox/item/reset_login", {"reset_login": True, "request_id": "r9"})
    resp = plaid.provider().sandbox_reset_login("access-sandbox-x")
    assert resp.data["reset_login"] is True
    assert plaid.sent[0].body["access_token"] == "access-sandbox-x"


def test_sandbox_spec_with_a_write_product_is_refused(plaid: MockPlaid) -> None:
    with pytest.raises(ValueError):
        plaid.provider().sandbox_create_item(
            SandboxItemSpec(institution_id="ins_1", initial_products=("transfer",))
        )
    assert plaid.sent == []


def test_missing_public_token_or_exchange_fields_are_errors(plaid: MockPlaid) -> None:
    plaid.json("/sandbox/public_token/create", {"request_id": "r1"})
    p = plaid.provider()
    with pytest.raises(ProviderError) as ex:
        p.sandbox_create_item(SandboxItemSpec(institution_id="ins_1"))
    assert ex.value.error_code == "INVALID_RESPONSE_BODY"
    plaid.json("/item/public_token/exchange", {"request_id": "r2"})
    with pytest.raises(ProviderError):
        p.exchange_public_token("public-sandbox-x")


# --- errors by error_code (rule 18) -----------------------------------------------------


@pytest.mark.parametrize("status", [400, 200, 500])
def test_errors_carry_plaid_error_code_whatever_the_http_status(
    plaid: MockPlaid, status: int
) -> None:
    body = {
        "error_code": "ITEM_LOGIN_REQUIRED",
        "error_type": "ITEM_ERROR",
        "request_id": "req-err-1",
        "display_message": "Please log in again.",
        "error_message": "the login details of this item have changed",
    }
    # Plaid never sends an error with 200, but a body with error_code is an error.
    plaid.json("/item/get", body, status)
    with pytest.raises(ProviderError) as ex:
        plaid.provider().get_item("access-sandbox-secret-token")
    err = ex.value
    assert err.error_code == "ITEM_LOGIN_REQUIRED"
    assert err.error_type == "ITEM_ERROR"
    assert err.request_id == "req-err-1"
    assert err.http_status == status
    assert err.display_message == "Please log in again."
    assert products.classify(err.error_code) is products.ErrorAction.RELOGIN
    text = f"{err!s} {err!r}"
    assert "access-sandbox-secret-token" not in str(err)
    assert SECRET not in text and CLIENT_ID not in text
    assert err.__cause__ is None and err.__suppress_context__


def test_error_without_a_plaid_body_is_a_transport_error(plaid: MockPlaid) -> None:
    plaid.reply("/accounts/get", (502, "<html>Bad gateway</html>"))
    with pytest.raises(ProviderError) as ex:
        plaid.provider().get_accounts("t")
    assert ex.value.error_code == "TRANSPORT_ERROR"
    assert products.classify(ex.value.error_code) is products.ErrorAction.TRANSIENT


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (httpx.ReadTimeout("slow"), "TIMEOUT"),
        (httpx.ConnectTimeout("slow"), "TIMEOUT"),
        (httpx.ConnectError("down"), "TRANSPORT_ERROR"),
        (httpx.RemoteProtocolError("cut"), "TRANSPORT_ERROR"),
    ],
)
def test_transport_failures(plaid: MockPlaid, exc: Exception, code: str) -> None:
    plaid.reply("/transactions/sync", exc)
    with pytest.raises(ProviderError) as ex:
        plaid.provider().sync_transactions("t", SyncPageRequest(cursor="c"))
    assert ex.value.error_code == code
    assert products.classify(code) is products.ErrorAction.TRANSIENT
    assert len(plaid.sent) == 1  # never retried by the provider or the SDK


def test_non_json_success_body_is_an_error(plaid: MockPlaid) -> None:
    plaid.reply("/item/get", (200, "[1, 2]"))
    with pytest.raises(ProviderError) as ex:
        plaid.provider().get_item("t")
    assert ex.value.error_code in ("INVALID_RESPONSE_BODY", "TRANSPORT_ERROR")


def test_error_body_raises_even_when_the_sdk_does_not(plaid: MockPlaid) -> None:
    # A 200 that carries an error_code is an error.
    plaid.json("/item/get", {"error_code": "ITEM_LOGIN_REQUIRED", "request_id": "r2"})
    with pytest.raises(ProviderError) as ex:
        plaid.provider().get_item("t")
    assert (ex.value.error_code, ex.value.request_id) == ("ITEM_LOGIN_REQUIRED", "r2")
    # The SDK's own parsing fails before it raises ApiError: still by error_code.
    plaid.json("/item/get", {"error_code": "RATE_LIMIT_EXCEEDED", "request_id": "r3"}, status=429)
    p = plaid.provider()

    def broken_sdk(request_options: Any) -> None:
        p._http.post("https://sandbox.plaid.com/item/get", json={})
        raise TypeError("model parsing failed")

    with pytest.raises(ProviderError) as ex:
        p._call("/item/get", broken_sdk)
    assert (ex.value.error_code, ex.value.http_status) == ("RATE_LIMIT_EXCEEDED", 429)
    plaid.reply("/item/get", (502, "<html>bad gateway</html>"))

    def broken_sdk_html(request_options: Any) -> None:
        p._http.post("https://sandbox.plaid.com/item/get", json={})
        raise TypeError("model parsing failed")

    with pytest.raises(ProviderError) as ex:
        p._call("/item/get", broken_sdk_html)
    assert ex.value.error_code == "INVALID_RESPONSE_BODY"


def test_5xx_is_not_retried_by_the_sdk(plaid: MockPlaid) -> None:
    plaid.json("/item/get", {"error_code": "INTERNAL_SERVER_ERROR", "request_id": "r5"}, status=500)
    with pytest.raises(ProviderError) as ex:
        plaid.provider().get_item("t")
    assert ex.value.error_code == "INTERNAL_SERVER_ERROR"
    assert len(plaid.sent) == 1


# --- requests: what Direct sends ---------------------------------------------------------


def test_transactions_sync_request(plaid: MockPlaid) -> None:
    plaid.load_recorded("user_good")
    p = plaid.provider()
    p.sync_transactions("access-sandbox-x", SyncPageRequest(cursor=None))
    p.sync_transactions("access-sandbox-x", SyncPageRequest(cursor="CURSOR1"))
    first, second = (s.body for s in plaid.sent_to("/transactions/sync"))
    assert "cursor" not in first
    assert second["cursor"] == "CURSOR1"
    for body in (first, second):
        assert body["count"] == 500
        assert body["options"] == {
            "include_original_description": True,
            "personal_finance_category_version": "v2",
        }
        assert body["access_token"] == "access-sandbox-x"


def test_investment_transactions_is_one_call_with_window_and_paging(plaid: MockPlaid) -> None:
    plaid.load_recorded("user_good")
    window = InvestmentWindow(dt.date(2026, 11, 14), dt.date(2026, 12, 14), count=500, offset=500)
    resp = plaid.provider().get_investment_transactions("t", window)
    assert len(resp.data["investment_transactions"]) == 500
    (sent,) = plaid.sent_to("/investments/transactions/get")
    assert sent.body["start_date"] == "2026-11-14"
    assert sent.body["end_date"] == "2026-12-14"
    assert sent.body["options"] == {"count": 500, "offset": 500}
    assert sent.timeout["read"] == TIMEOUT_REFRESH


def test_timeouts_per_call(plaid: MockPlaid) -> None:
    plaid.json("/transactions/refresh", {"request_id": "r1"})
    plaid.json("/accounts/get", {"accounts": [], "request_id": "r2"})
    p = plaid.provider()
    p.refresh_transactions("t")
    p.get_accounts("t")
    refresh, accounts = plaid.sent
    assert refresh.timeout == {
        "connect": TIMEOUT_CONNECT,
        "read": TIMEOUT_REFRESH,
        "write": TIMEOUT_REFRESH,
        "pool": TIMEOUT_REFRESH,
    }
    assert accounts.timeout["connect"] == TIMEOUT_CONNECT
    assert accounts.timeout["read"] == TIMEOUT_READ


def test_keys_are_explicit_not_from_the_environment(
    plaid: MockPlaid, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLAID_CLIENT_ID", "env-client")
    monkeypatch.setenv("PLAID_SECRET", "env-secret")
    plaid.json("/item/get", {"request_id": "r"})
    plaid.provider().get_item("t")
    sent = plaid.sent[0]
    blob = json.dumps(sent.body) + " ".join(f"{k}:{v}" for k, v in sent.headers.items())
    assert "env-client" not in blob and "env-secret" not in blob
    assert CLIENT_ID in blob and SECRET in blob
    assert sent.headers["plaid-version"] == "2020-09-14"


@pytest.mark.parametrize(
    ("env", "host"),
    [(Environment.SANDBOX, "sandbox.plaid.com"), (Environment.PRODUCTION, "production.plaid.com")],
)
def test_environment_is_explicit(plaid: MockPlaid, env: Environment, host: str) -> None:
    plaid.json("/item/get", {"request_id": "r"})
    plaid.provider(env).get_item("t")
    assert plaid.sent[0].host == host


def test_keys_are_required() -> None:
    with pytest.raises(ValueError):
        DirectProvider("", "s", Environment.SANDBOX)
    with pytest.raises(ValueError):
        DirectProvider("c", "", Environment.SANDBOX)


# --- Link (rule 7) -----------------------------------------------------------------------


def test_new_link_token_has_exactly_rule_7_settings(plaid: MockPlaid) -> None:
    plaid.json(
        "/link/token/create",
        {
            "link_token": "link-sandbox-1",
            "expiration": "2026-12-15T12:00:00Z",
            "request_id": "r",
        },
    )
    tok = plaid.provider().create_link_token(LinkRequest.new("Display", "uuid-1"))
    assert tok.link_token == "link-sandbox-1"
    assert tok.expires_at == dt.datetime(2026, 12, 15, 12, tzinfo=dt.UTC)
    body = plaid.sent[0].body
    assert body["products"] == ["transactions"]
    assert body["additional_consented_products"] == ["liabilities", "investments"]
    assert body["transactions"] == {"days_requested": 730}
    assert body["country_codes"] == ["US", "CA"]
    assert body["language"] == "en"
    assert body["user"] == {"client_user_id": "uuid-1"}
    assert body["client_name"] == "Display"
    assert "redirect_uri" not in body
    assert "access_token" not in body and "update" not in body


@pytest.mark.parametrize("selection", [True, False])
def test_update_mode_link_token(plaid: MockPlaid, selection: bool) -> None:
    plaid.json("/link/token/create", {"link_token": "link-sandbox-2", "request_id": "r"})
    clock = dt.datetime(2026, 12, 15, 9, tzinfo=dt.UTC)
    p = DirectProvider(
        CLIENT_ID,
        SECRET,
        Environment.SANDBOX,
        transport=httpx.MockTransport(plaid.handler),
        clock=lambda: clock,
    )
    tok = p.create_link_token(
        LinkRequest.update("Display", "uuid-1", "access-sandbox-x", account_selection=selection)
    )
    assert tok.expires_at == clock + dt.timedelta(minutes=30)
    body = plaid.sent[0].body
    assert body["access_token"] == "access-sandbox-x"
    assert "products" not in body and "additional_consented_products" not in body
    assert "redirect_uri" not in body
    if selection:
        assert body["update"] == {"account_selection_enabled": True}
    else:
        assert "update" not in body


def test_bad_link_requests_never_reach_plaid(plaid: MockPlaid) -> None:
    p = plaid.provider()
    for req in (
        LinkRequest("x", "u", days_requested=90),
        LinkRequest("x", "u", products=("transactions", "transfer")),
        LinkRequest("x", "u", access_token="tok"),
    ):
        with pytest.raises(ValueError):
            p.create_link_token(req)
    assert plaid.sent == []


def test_link_token_without_token_is_an_error(plaid: MockPlaid) -> None:
    plaid.json("/link/token/create", {"request_id": "r"})
    with pytest.raises(ProviderError):
        plaid.provider().create_link_token(LinkRequest.new("x", "u"))


def _token(expires: dt.datetime) -> LinkToken:
    raw = RawResponse("/link/token/create", "{}", {}, None, 200, 0)
    return LinkToken("link-sandbox-1", expires, raw)


def test_poll_link_exchanges_the_moment_a_public_token_appears(plaid: MockPlaid) -> None:
    future = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    plaid.json("/link/token/get", {"link_sessions": [], "request_id": "r1"})
    plaid.json(
        "/link/token/get",
        {
            "link_sessions": [
                {"results": {"item_add_results": [{"public_token": "public-sandbox-9"}]}}
            ],
            "request_id": "r2",
        },
    )
    plaid.json(
        "/item/public_token/exchange",
        {"access_token": "access-sandbox-9", "item_id": "item-9", "request_id": "r3"},
    )
    p = plaid.provider()
    assert p.poll_link(_token(future)) is None
    ex = p.poll_link(_token(future))
    assert ex is not None and ex.item_id == "item-9"
    assert plaid.sent_to("/item/public_token/exchange")[0].body["public_token"] == (
        "public-sandbox-9"
    )


def test_poll_link_abandoned_and_expired(plaid: MockPlaid) -> None:
    past = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1)
    future = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    plaid.json(
        "/link/token/get",
        {"link_sessions": [{"exit": {"status": "requires_credentials"}}], "request_id": "r"},
    )
    plaid.json("/link/token/get", {"request_id": "r"})
    p = plaid.provider()
    with pytest.raises(ProviderError) as ex:
        p.poll_link(_token(future))
    assert ex.value.error_code == "LINK_ABANDONED"
    with pytest.raises(ProviderError) as ex:
        p.poll_link(_token(past))
    assert ex.value.error_code == "LINK_EXPIRED"
    for code in ("LINK_ABANDONED", "LINK_EXPIRED"):
        assert products.classify(code) is products.ErrorAction.LINK_ABANDONED


# --- rule 12: the HTTP client ------------------------------------------------------------


def test_own_http_client_has_timeouts_and_pool_limits() -> None:
    client = build_http_client()
    try:
        assert client.timeout == httpx.Timeout(TIMEOUT_READ, connect=TIMEOUT_CONNECT)
        pool = client._transport._pool  # type: ignore[attr-defined]
        assert pool._max_connections == POOL_MAX_CONNECTIONS
        assert pool._max_keepalive_connections == POOL_MAX_CONNECTIONS
    finally:
        client.close()


def test_provider_uses_its_own_client_with_the_capture_hook(plaid: MockPlaid) -> None:
    p = plaid.provider()
    http = p._http
    assert http.timeout == httpx.Timeout(TIMEOUT_READ, connect=TIMEOUT_CONNECT)
    assert p._on_response in http.event_hooks["response"]
    assert p._client._client_wrapper.httpx_client.httpx_client is http  # type: ignore[attr-defined]
    p.close()
    assert http.is_closed


def _calls(tree: ast.AST, name: str) -> list[ast.Call]:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            dotted = (
                f.id
                if isinstance(f, ast.Name)
                else f"{f.value.id}.{f.attr}"
                if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                else ""
            )
            if dotted == name:
                out.append(node)
    return out


def test_every_plaid_and_httpx_client_in_the_code_is_explicit() -> None:
    """Rule 12: the SDK defaults to Production and no timeout, so no client may be
    created anywhere without an explicit environment and our own httpx.Client. Every
    httpx.Client has timeouts; a provider's (the Plaid one) also has pool limits."""
    plaid_calls = httpx_calls = 0
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for call in _calls(tree, "Plaid"):
            plaid_calls += 1
            kws = {k.arg for k in call.keywords}
            assert {"environment", "httpx_client", "client_id", "secret"} <= kws, path
        for call in _calls(tree, "httpx.Client"):
            httpx_calls += 1
            kws = {k.arg for k in call.keywords}
            needed = {"timeout", "limits"} if path.parent.name == "providers" else {"timeout"}
            assert needed <= kws, path
        if path.name != "direct.py":
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    assert (node.module or "").split(".")[0] != "plaid", path
                elif isinstance(node, ast.Import):
                    assert all(a.name.split(".")[0] != "plaid" for a in node.names), path
    assert plaid_calls == 1 and httpx_calls >= 1


def test_parallel_threads_each_keep_their_own_body(plaid: MockPlaid) -> None:
    barrier = threading.Barrier(2)

    def slow(request: httpx.Request) -> httpx.Response:
        token = json.loads(request.content)["access_token"]
        barrier.wait(timeout=5)
        return httpx.Response(200, json={"item": {"id": token}, "request_id": token})

    plaid.reply("/item/get", slow, slow)
    p = plaid.provider()
    results: dict[str, str] = {}

    def worker(tok: str) -> None:
        results[tok] = p.get_item(tok).text

    threads = [threading.Thread(target=worker, args=(t,)) for t in ("tok-a", "tok-b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert json.loads(results["tok-a"])["request_id"] == "tok-a"
    assert json.loads(results["tok-b"])["request_id"] == "tok-b"


def test_from_secret_store() -> None:
    values = {"app/client-id": "cid", "app/secret/sandbox": "zz-secret-value"}
    p = from_secret_store(
        values.get, "app/client-id", lambda env: f"app/secret/{env}", Environment.SANDBOX
    )
    assert isinstance(p, DirectProvider)
    p.close()
    with pytest.raises(LookupError) as ex:
        from_secret_store(
            values.get, "app/client-id", lambda env: f"app/secret/{env}", Environment.PRODUCTION
        )
    assert "zz-secret-value" not in str(ex.value) and "production" in str(ex.value)
    with pytest.raises(LookupError):
        from_secret_store({}.get, "app/client-id", lambda env: env, Environment.SANDBOX)


def test_module_constants() -> None:
    assert direct.TRIAL_MAX_CONNECTIONS == 10
    assert dt.timedelta(hours=4) == direct.NEW_LINK_TOKEN_LIFETIME
    assert Decimal("0.01") == json.loads("0.01", parse_float=Decimal)
