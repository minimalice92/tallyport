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
from tallyport.contracts.platform import SecretUnavailable
from tallyport.contracts.provider import ProviderError
from tallyport.contracts.services import LinkMode, LinkSession
from tallyport.link.page import CSP, LinkPage, PageResult
from tallyport.link.session import (
    BUDGET_EXHAUSTED,
    LINK_MAY_EXIST,
    LINK_NOT_SAVED,
    LINK_RECORD_FAILED,
    LocalLinkSession,
    stripped,
)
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


BROWSER_THREADS: list[threading.Thread] = []


def wait_for_browsers() -> None:
    """The page answers the browser after run() has its result; wait for the replies."""
    while BROWSER_THREADS:
        BROWSER_THREADS.pop().join(timeout=10)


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
        thread = threading.Thread(target=run, args=(url,), daemon=True)
        BROWSER_THREADS.append(thread)
        thread.start()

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
    writer = kw.pop("writer", FakeWriter())
    s = LocalLinkSession(
        9,
        fake,
        secrets,
        writer,
        client_user_id="0b6c1a3e-user",
        items_used=kw.pop("items_used", lambda: 3),
        open_accounts=kw.pop("open_accounts", lambda item_id: frozenset()),
        on_deselected=kw.pop("on_deselected", lambda item_id, ids: None),
        sleep=kw.pop("sleep", lambda s: None),
        **kw,
    )
    return s, secrets, writer


# --- new link ------------------------------------------------------------------------------


def test_new_link_exchanges_stores_and_records_before_anything_else() -> None:
    fake = provider()
    writer = FakeWriter()
    s, secrets, _ = session(fake, writer=writer)
    assert isinstance(s, LinkSession)
    order: list[str] = []
    real_set, real_commit = secrets.set, writer.commit_item

    def tracking_set(target: str, value: str) -> None:
        order.append(f"store after {len(fake.calls)} calls")
        real_set(target, value)

    def tracking_commit(update: Any) -> None:
        order.append(f"commit after {len(fake.calls)} calls")
        real_commit(update)

    secrets.set = tracking_set  # type: ignore[method-assign]
    writer.commit_item = tracking_commit  # type: ignore[method-assign]
    seen: list[Any] = []
    out = s.run(LinkMode.NEW, None, browser(SUCCESS, seen=seen))
    wait_for_browsers()
    assert (out.mode, out.item_id, out.error_code) == (LinkMode.NEW, "item-new", None)
    assert secrets.values == {IDENTITY.cred_item("item-new"): "access-sandbox-new"}
    # create, exchange; the token stored and the items row committed before any
    # other Plaid call (and before the page's reply); then the details commit.
    first = [c.endpoint for c in fake.calls[:2]]
    assert first == ["/link/token/create", "/item/public_token/exchange"]
    assert order == ["store after 2 calls", "commit after 2 calls", "commit after 4 calls"]
    assert fake.items_created == 1
    req = fake.link_requests[0]
    assert req.products == ("transactions",)
    assert req.additional_consented_products == ("liabilities", "investments")
    assert req.days_requested == 730 and req.access_token is None
    assert req.client_name == IDENTITY.link_client_name
    minimal, details = writer.commits
    assert {minimal.run_id, details.run_id} == {9}  # the worker's run
    assert writer.runs == [] and writer.finished == []
    f = minimal.item_fields
    assert (f["provider"], f["plaid_env"], f["status"]) == ("fake", "sandbox", "active")
    assert f["institution_name"] == "First Platypus Bank" and f["linked_at"].endswith("Z")
    assert minimal.batches == []
    (exchange,) = minimal.calls
    assert exchange.endpoint == "/item/public_token/exchange"
    assert "access_token" not in exchange.data and "access-sandbox-new" not in exchange.text
    assert exchange.data["item_id"] == "item-new" and exchange.request_id == "ex-1"
    assert [c.endpoint for c in details.calls] == ["/item/get", "/accounts/get"]
    assert details.item_fields["institution_name"] == "First Platypus Bank"
    assert len(details.batches[0].rows["accounts"]) == 14
    assert seen[0][0] == 200 and json.loads(seen[0][1]) == {"ok": True, "message": "link.done"}


def test_stripped_keeps_everything_but_the_token() -> None:
    from tallyport.contracts.provider import RawResponse

    resp = RawResponse(
        "/item/public_token/exchange",
        json.dumps(EXCHANGE),
        dict(EXCHANGE),
        "ex-1",
        200,
        5,
    )
    out = stripped(resp)
    assert out.data == {"item_id": "item-new", "request_id": "ex-1"}
    assert json.loads(out.text) == out.data
    assert (out.request_id, out.http_status, out.duration_ms) == ("ex-1", 200, 5)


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
    wait_for_browsers()
    assert (out.item_id, out.error_code, out.request_id) == (None, "INVALID_PUBLIC_TOKEN", "r-x")
    assert len(fake.calls_to("/item/public_token/exchange")) == 1
    assert len(fake.calls_to("/link/token/create")) == 1
    assert json.loads(seen[0][1]) == {"ok": False, "message": "link.failed"}
    assert secrets.values == {} and writer.commits == []


def test_a_failed_retry_after_a_timeout_says_the_connection_may_exist() -> None:
    timeout = ProviderError("/item/public_token/exchange", "TIMEOUT")
    used = ProviderError("/item/public_token/exchange", "INVALID_PUBLIC_TOKEN", request_id="r-2")
    fake = provider(**{"/item/public_token/exchange": [timeout, used]})
    s, secrets, writer = session(fake)
    out = s.run(LinkMode.NEW, None, browser(SUCCESS))
    assert (out.item_id, out.error_code, out.request_id) == (None, LINK_MAY_EXIST, "r-2")
    assert len(fake.calls_to("/link/token/create")) == 1  # never linked again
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


class FlakyStore(MemorySecretStore):
    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures
        self.attempts = 0

    def set(self, target: str, value: str) -> None:
        self.attempts += 1
        if self.attempts <= self.failures:
            raise SecretUnavailable("vault busy")
        super().set(target, value)


def test_the_token_store_is_retried_then_reported_distinctly() -> None:
    fake = provider()
    store = FlakyStore(failures=2)
    s, _, writer = session(fake, secrets=store)
    out = s.run(LinkMode.NEW, None, browser(SUCCESS))
    assert (out.item_id, out.error_code) == ("item-new", None) and store.attempts == 3
    # Never saved: a distinct code, the item_id, no other Plaid call, nothing recorded.
    fake = provider()
    store = FlakyStore(failures=99)
    seen: list[Any] = []
    s, _, writer = session(fake, secrets=store)
    out = s.run(LinkMode.NEW, None, browser(SUCCESS, seen=seen))
    wait_for_browsers()
    assert (out.item_id, out.error_code) == ("item-new", LINK_NOT_SAVED)
    assert store.attempts == 3 and store.values == {}
    assert [c.endpoint for c in fake.calls] == ["/link/token/create", "/item/public_token/exchange"]
    assert writer.commits == []
    assert json.loads(seen[0][1]) == {"ok": False, "message": "link.failed"}


def test_writer_failure_reports_the_item_id() -> None:
    fake = provider()
    writer = FakeWriter()
    writer.fail_commit_for.add("item-new")
    s, secrets, _ = session(fake, writer=writer)
    out = s.run(LinkMode.NEW, None, browser(SUCCESS))
    assert (out.item_id, out.error_code) == ("item-new", LINK_RECORD_FAILED)
    assert IDENTITY.cred_item("item-new") in secrets.values  # the key is kept
    assert not fake.calls_to("/item/get")


def test_details_failure_after_the_record_keeps_the_connection() -> None:
    err = ProviderError("/item/get", "INTERNAL_SERVER_ERROR", request_id="r-9")
    fake = provider(**{"/item/get": [err]})
    s, secrets, writer = session(fake)
    out = s.run(LinkMode.NEW, None, browser(SUCCESS))
    assert (out.item_id, out.error_code) == ("item-new", "INTERNAL_SERVER_ERROR")
    assert IDENTITY.cred_item("item-new") in secrets.values
    minimal, details = writer.commits
    assert minimal.item_fields["status"] == "active"
    assert details.batches == [] and details.calls[-1].data["error_code"] == "INTERNAL_SERVER_ERROR"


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


def test_update_accounts_excludes_deselected_accounts_instead_of_closing() -> None:
    fake = provider()
    deselected: list[tuple[str, list[str]]] = []
    s, _, writer = session(
        fake,
        secrets=stored(),
        open_accounts=lambda item_id: frozenset({"gone-1", KNOWN_ACCOUNT}),
        on_deselected=lambda item_id, ids: deselected.append((item_id, list(ids))),
    )
    out = s.run(LinkMode.UPDATE_ACCOUNTS, "item-1", browser(SUCCESS))
    assert out.error_code is None
    assert fake.link_requests[0].account_selection
    (commit,) = writer.commits
    assert commit.closed_account_ids == []  # excluded and purge offered, not closed
    assert deselected == [("item-1", ["gone-1"])]
    assert len(commit.batches[0].rows["accounts"]) == 14


def test_update_accounts_succeeds_when_excluding_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """R5 (M4a): the Item and its accounts are recorded, so a failure to exclude the
    deselected accounts is logged and the outcome stays a success (never a re-link)."""

    def broken(item_id: str, ids: Any) -> None:
        raise RuntimeError("database is locked")

    fake = provider()
    s, _, writer = session(
        fake,
        secrets=stored(),
        open_accounts=lambda item_id: frozenset({"gone-1", KNOWN_ACCOUNT}),
        on_deselected=broken,
    )
    with caplog.at_level("ERROR"):
        out = s.run(LinkMode.UPDATE_ACCOUNTS, "item-1", browser(SUCCESS))
    assert (out.item_id, out.error_code) == ("item-1", None)
    assert len(writer.commits) == 1
    assert "could not exclude 1 accounts" in caplog.text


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


def test_page_replies_even_when_the_handler_fails() -> None:
    def broken(result: PageResult) -> tuple[bool, str]:
        raise RuntimeError("boom")

    p = LinkPage("link-sandbox-x", broken)
    t = threading.Thread(target=p.serve, args=(10,), daemon=True)
    t.start()
    try:
        status, body, _ = request(result_url(p.url), "POST", SUCCESS)
    finally:
        p._done.set()
        t.join(5)
    assert status == 200 and json.loads(body) == {"ok": False, "message": "link.failed"}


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


def test_link_port_is_not_shared() -> None:
    """R6 M1: another socket can't bind the Link page's port while it listens."""
    import socket

    p = LinkPage("link-sandbox-x", lambda r: (True, "link.done"))
    try:
        other = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            # The attack: SO_REUSEADDR lets a Windows socket share a port in use
            # unless the listener is exclusive.
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with pytest.raises(OSError):
                other.bind(("127.0.0.1", p.port))
        finally:
            other.close()
    finally:
        p.close()
