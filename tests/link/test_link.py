# SPDX-License-Identifier: Apache-2.0
"""The local Link page and LocalLinkSession, driven over real HTTP on 127.0.0.1.

A "browser" thread plays the page's part (GET the page, POST the result), so the
server's checks, exchange-first ordering and each mode are exercised end to end
against FakeProvider. No real Link and no Plaid calls."""

from __future__ import annotations

import datetime as dt
import http.client
import json
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import pytest

from tallyport import branding
from tallyport.contracts.provider import ProviderError
from tallyport.contracts.services import LinkMode, LinkSession
from tallyport.contracts.worker import RunResult
from tallyport.link.page import CSP, LinkPage, PageResult
from tallyport.link.session import BUDGET_EXHAUSTED, LocalLinkSession
from tallyport.testing.fakes import FakeProvider, MemorySecretStore
from tests.sync.fakes import FakeWriter, recorded

IDENTITY = branding.identity()
KNOWN_ACCOUNT = "ovBB5NEKbPcbQg7pX7R3TPbdd4oLpJCX94qe7"  # returned by recorded /accounts/get
EXCHANGE = {"access_token": "access-sandbox-new", "item_id": "item-new", "request_id": "ex-1"}
SUCCESS = {
    "kind": "success",
    "public_token": "public-sandbox-1",
    "institution": {"institution_id": "ins_109508", "name": "First Platypus Bank"},
    "accounts": 2,
}


def request(
    url: str,
    method: str = "GET",
    body: Any = None,
    *,
    path: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes, http.client.HTTPResponse]:
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
    hdrs = {"Origin": f"http://127.0.0.1:{parts.port}", "Content-Type": "application/json"}
    hdrs.update(headers or {})
    data = json.dumps(body).encode() if body is not None and not isinstance(body, bytes) else body
    conn.request(method, path or parts.path, body=data, headers=hdrs)
    resp = conn.getresponse()
    out = resp.read()
    conn.close()
    return resp.status, out, resp


BROWSER_ERRORS: list[Exception] = []


@pytest.fixture(autouse=True)
def no_browser_errors() -> Any:
    BROWSER_ERRORS.clear()
    yield
    assert BROWSER_ERRORS == []


def result_url(url: str) -> str:
    return url.rsplit("/", 1)[0] + "/result"


def browser(*posts: Any, seen: list[Any] | None = None) -> Callable[[str], None]:
    """An open_browser that loads the page, then posts each body in turn."""

    def run(url: str) -> None:
        try:
            status, page, _ = request(url)
            assert status == 200 and b"link-sandbox" in page
            for body in posts:
                out = request(result_url(url), "POST", body)
                if seen is not None:
                    seen.append(out[:2])
        except Exception as ex:  # end the page so the test fails instead of hanging
            BROWSER_ERRORS.append(ex)
            request(result_url(url), "POST", {"kind": "exit", "status": "browser-error"})

    def open_browser(url: str) -> None:
        threading.Thread(target=run, args=(url,), daemon=True).start()

    return open_browser


def provider(**scripts: Any) -> FakeProvider:
    fake = FakeProvider()
    fake.script("/link/token/create", {"link_token": "link-sandbox-abc", "request_id": "lt-1"})
    fake.script("/item/public_token/exchange", EXCHANGE)
    fake.script("/item/get", recorded("03"))
    fake.script("/accounts/get", recorded("04"))
    for endpoint, values in scripts.items():
        fake._scripts[endpoint].clear()
        fake.script(endpoint, *values)
    return fake


def session(
    fake: FakeProvider, **kw: Any
) -> tuple[LocalLinkSession, MemorySecretStore, FakeWriter]:
    secrets = kw.pop("secrets", MemorySecretStore())
    writer = FakeWriter()
    s = LocalLinkSession(
        fake,
        secrets,
        writer,
        client_user_id="0b6c1a3e-user",
        items_used=kw.pop("items_used", lambda: 3),
        sleep=kw.pop("sleep", lambda s: None),
        **kw,
    )
    return s, secrets, writer


# --- new link ------------------------------------------------------------------------------


def test_new_link_exchanges_first_then_records() -> None:
    fake = provider()
    s, secrets, writer = session(fake)
    assert isinstance(s, LinkSession)
    order: list[str] = []
    real_set = secrets.set

    def tracking_set(target: str, value: str) -> None:
        order.append(f"store:{len(fake.calls)}")
        real_set(target, value)

    secrets.set = tracking_set  # type: ignore[method-assign]
    seen: list[Any] = []
    out = s.run(LinkMode.NEW, None, browser(SUCCESS, seen=seen))
    assert (out.mode, out.item_id, out.error_code) == (LinkMode.NEW, "item-new", None)
    assert secrets.values == {IDENTITY.cred_item("item-new"): "access-sandbox-new"}
    # token stored right after the exchange, before /item/get or the reply
    first = [c.endpoint for c in fake.calls[:2]]
    assert first == ["/link/token/create", "/item/public_token/exchange"]
    assert order == ["store:2"]
    assert fake.items_created == 1
    req = fake.link_requests[0]
    assert req.products == ("transactions",)
    assert req.additional_consented_products == ("liabilities", "investments")
    assert req.days_requested == 730 and req.access_token is None
    assert req.client_name == IDENTITY.link_client_name
    (commit,) = writer.commits
    assert commit.item_id == "item-new" and commit.run_id == 1
    assert writer.runs == [("link", "0.0.0")] and writer.finished == [(1, RunResult.OK, None)]
    f = commit.item_fields
    assert (f["provider"], f["plaid_env"], f["status"]) == ("fake", "sandbox", "active")
    assert f["institution_name"] == "First Platypus Bank" and f["linked_at"].endswith("Z")
    assert [c.endpoint for c in commit.calls] == [
        "/item/public_token/exchange",
        "/item/get",
        "/accounts/get",
    ]
    assert len(commit.batches[0].rows["accounts"]) == 14
    assert seen[0][0] == 200 and json.loads(seen[0][1]) == {"ok": True, "message": "link.done"}
    item_get = [c.text for c in commit.calls if "item/get" in c.endpoint]
    assert "access-sandbox-new" not in json.dumps(item_get)


def test_replace_is_a_new_link() -> None:
    fake = provider()
    s, _, _ = session(fake)
    out = s.run(LinkMode.REPLACE, "item-old", browser(SUCCESS))
    assert (out.mode, out.item_id) == (LinkMode.REPLACE, "item-new")
    assert fake.link_requests[0].access_token is None


def test_budget_used_up_refuses_before_any_call() -> None:
    fake = provider()
    s, _, _ = session(fake, items_used=lambda: 10)
    called: list[str] = []
    out = s.run(LinkMode.NEW, None, called.append)
    assert out.error_code == BUDGET_EXHAUSTED and out.item_id is None
    assert fake.calls == [] and called == []


def test_exit_without_success_creates_nothing() -> None:
    fake = provider()
    s, secrets, writer = session(fake)
    exit_body = {"kind": "exit", "error_code": None, "status": "requires_credentials"}
    out = s.run(LinkMode.NEW, None, browser(exit_body))
    assert (out.item_id, out.exit_status, out.error_code) == (None, "requires_credentials", None)
    assert fake.items_created == 0 and not fake.calls_to("/item/public_token/exchange")
    assert secrets.values == {} and writer.commits == []


def test_exchange_retries_transient_errors_only() -> None:
    down = ProviderError("/item/public_token/exchange", "INTERNAL_SERVER_ERROR", http_status=500)
    fake = provider(**{"/item/public_token/exchange": [down, down, EXCHANGE]})
    slept: list[float] = []
    s, secrets, _ = session(fake, sleep=slept.append)
    out = s.run(LinkMode.NEW, None, browser(SUCCESS))
    assert out.item_id == "item-new" and len(slept) == 2
    assert len(fake.calls_to("/item/public_token/exchange")) == 3
    assert IDENTITY.cred_item("item-new") in secrets.values
    # a permanent error is not retried and nothing is linked again
    bad = ProviderError("/item/public_token/exchange", "INVALID_PUBLIC_TOKEN", request_id="r-x")
    fake = provider(**{"/item/public_token/exchange": [bad]})
    s, secrets, writer = session(fake)
    seen: list[Any] = []
    out = s.run(LinkMode.NEW, None, browser(SUCCESS, seen=seen))
    assert (out.item_id, out.error_code, out.request_id) == (None, "INVALID_PUBLIC_TOKEN", "r-x")
    assert len(fake.calls_to("/item/public_token/exchange")) == 1
    assert len(fake.calls_to("/link/token/create")) == 1
    assert json.loads(seen[0][1]) == {"ok": False, "message": "link.failed"}
    assert secrets.values == {} and writer.commits == []


def test_exchange_gives_up_when_the_public_token_expires() -> None:
    down = ProviderError("/item/public_token/exchange", "TIMEOUT")
    fake = provider(**{"/item/public_token/exchange": [down]})
    now = [dt.datetime(2026, 12, 15, 12, tzinfo=dt.UTC)]

    def sleep(seconds: float) -> None:
        now[0] += dt.timedelta(minutes=10)

    s, _, _ = session(fake, sleep=sleep, clock=lambda: now[0])
    fake._scripts["/link/token/create"].clear()
    fake.script("/link/token/create", {"link_token": "link-sandbox-abc"})
    out = s.run(LinkMode.NEW, None, browser(SUCCESS))
    assert out.error_code == "TIMEOUT"
    assert len(fake.calls_to("/item/public_token/exchange")) == 4  # 0, 10, 20, 30 minutes


def test_record_failure_after_exchange_keeps_the_token() -> None:
    err = ProviderError("/item/get", "INTERNAL_SERVER_ERROR", request_id="r-9")
    fake = provider(**{"/item/get": [err]})
    s, secrets, writer = session(fake)
    out = s.run(LinkMode.NEW, None, browser(SUCCESS))
    assert (out.item_id, out.error_code) == ("item-new", "INTERNAL_SERVER_ERROR")
    assert IDENTITY.cred_item("item-new") in secrets.values
    (commit,) = writer.commits
    assert commit.item_fields["status"] == "active"
    assert commit.calls[-1].data["error_code"] == "INTERNAL_SERVER_ERROR"


# --- update modes ----------------------------------------------------------------------------


def stored(item_id: str = "item-1") -> MemorySecretStore:
    return MemorySecretStore({IDENTITY.cred_item(item_id): "access-sandbox-old"})


def test_relogin_uses_update_mode_and_never_exchanges() -> None:
    fake = provider()
    s, secrets, writer = session(fake, secrets=stored(), items_used=lambda: 10)
    out = s.run(LinkMode.RELOGIN, "item-1", browser(SUCCESS))
    assert (out.item_id, out.error_code) == ("item-1", None)
    req = fake.link_requests[0]
    assert req.access_token == "access-sandbox-old" and not req.account_selection
    assert req.products == ()
    assert not fake.calls_to("/item/public_token/exchange") and fake.items_created == 0
    assert secrets.values == {IDENTITY.cred_item("item-1"): "access-sandbox-old"}
    (commit,) = writer.commits
    assert commit.item_fields["status"] == "active" and not commit.batches


def test_update_accounts_closes_deselected_accounts() -> None:
    fake = provider()
    s, _, writer = session(
        fake,
        secrets=stored(),
        open_accounts=lambda item_id: frozenset({"gone-1", KNOWN_ACCOUNT}),
    )
    out = s.run(LinkMode.UPDATE_ACCOUNTS, "item-1", browser(SUCCESS))
    assert out.error_code is None
    assert fake.link_requests[0].account_selection
    (commit,) = writer.commits
    assert commit.closed_account_ids == ["gone-1"]
    assert len(commit.batches[0].rows["accounts"]) == 14


def test_update_mode_without_a_stored_token() -> None:
    fake = provider()
    s, _, _ = session(fake)
    out = s.run(LinkMode.RELOGIN, "item-1", browser())
    assert out.error_code == "ACCESS_TOKEN_MISSING" and fake.calls == []
    with pytest.raises(ValueError, match="id"):
        s.run(LinkMode.RELOGIN, None, browser())


def test_link_token_error_is_reported() -> None:
    err = ProviderError("/link/token/create", "INVALID_API_KEYS", request_id="r-1")
    fake = provider(**{"/link/token/create": [err]})
    s, _, _ = session(fake)
    opened: list[str] = []
    out = s.run(LinkMode.NEW, None, opened.append)
    assert (out.error_code, out.request_id) == ("INVALID_API_KEYS", "r-1") and opened == []


# --- the page's hardening ------------------------------------------------------------------


@pytest.fixture
def page() -> Any:
    results: list[PageResult] = []

    def on_result(r: PageResult) -> tuple[bool, str]:
        results.append(r)
        return True, "link.done"

    p = LinkPage("link-sandbox-<x>", on_result)
    t = threading.Thread(target=p.serve, args=(10,), daemon=True)
    t.start()
    p.results = results  # type: ignore[attr-defined]
    yield p
    p._done.set()
    t.join(5)


def test_page_serves_only_its_path_on_loopback(page: Any) -> None:
    assert page.url.startswith(f"http://127.0.0.1:{page.port}/{page.path_token}/")
    assert len(page.path_token) >= 32
    status, body, resp = request(page.url)
    assert status == 200
    csp = CSP.format(nonce=page.nonce)
    assert f'nonce="{page.nonce}"' in body.decode()
    assert "connect-src 'self'" in csp and "default-src 'none'" in csp
    assert resp.getheader("Cache-Control") == "no-store"
    assert resp.getheader("Referrer-Policy") == "no-referrer"
    assert resp.getheader("X-Frame-Options") == "DENY"
    assert b"link-sandbox-\\u003cx>" in body  # token escaped inside the script
    for path in ("/", "/link.html", f"/{page.path_token}x/link.html", f"/{page.path_token}/"):
        assert request(page.url, path=path)[0] == 404
    assert request(page.url, headers={"Host": "evil.example"})[0] == 404
    assert request(page.url, headers={"Host": "localhost"})[0] == 404
    assert request(page.url, "PUT", b"{}")[0] == 405


def test_page_refuses_foreign_or_malformed_posts(page: Any) -> None:
    url = result_url(page.url)
    assert request(url, "POST", SUCCESS, headers={"Origin": "https://evil.example"})[0] == 404
    assert request(url, "POST", SUCCESS, headers={"Origin": ""})[0] == 404
    assert request(url, "POST", SUCCESS, headers={"Content-Type": "text/plain"})[0] == 404
    assert request(url, "POST", b"{}", headers={"Content-Length": "70000"})[0] == 413
    assert request(url, "POST", b"not json")[0] == 400
    assert request(url, "POST", [1, 2])[0] == 400
    assert request(url, "POST", {"kind": "success"})[0] == 400
    assert request(url, "POST", {"kind": "other"})[0] == 400
    assert page.results == []
    assert request(url, "POST", SUCCESS)[0] == 200
    assert page._handle_result(SUCCESS)[0] == 409  # one result only
    (r,) = page.results
    assert (r.kind, r.public_token) == ("success", "public-sandbox-1")
    assert r.institution_id == "ins_109508"


def test_page_times_out() -> None:
    p = LinkPage("link-sandbox-x", lambda r: (True, "link.done"))
    r = p.serve(0.05)
    assert (r.kind, r.error_code) == ("timeout", "LINK_EXPIRED")


def test_page_text_comes_from_the_glossary() -> None:
    p = LinkPage("t", lambda r: (True, "x"), text=lambda key: f"<{key}>")
    try:
        body = p.html().decode()
    finally:
        p.close()
    assert "&lt;link.page_title&gt;" in body and "<link.page_title>" not in body
