# SPDX-License-Identifier: Apache-2.0
"""The log scrubber (rule 4, F28). Every value below is fake and says so."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

import pytest

from tallyport.contracts.services import Scrubber as ScrubberProtocol
from tallyport.secrets.scrubber import (
    BANK_DATA_NAMES,
    REDACTED,
    RULES,
    SECRET_NAMES,
    Scrubber,
    default_scrubber,
    scrub,
)

RECORDED = Path(__file__).resolve().parents[1] / "fixtures" / "recorded"
FAKE_UUID = "0a1b2c3d-0000-4000-8000-123456789abc"


def test_implements_the_contract() -> None:
    assert isinstance(Scrubber(), ScrubberProtocol)
    assert isinstance(default_scrubber(), ScrubberProtocol)


@pytest.mark.parametrize("rule", RULES, ids=lambda r: r.name)
def test_every_rule_changes_its_own_example(rule: Any) -> None:
    out = Scrubber((rule,)).scrub(rule.example)
    assert out != rule.example
    assert REDACTED in out


def test_rule_names_are_unique() -> None:
    names = [r.name for r in RULES]
    assert len(names) == len(set(names))


@pytest.mark.parametrize("kind", ["access", "public", "link", "processor", "user"])
@pytest.mark.parametrize("env", ["sandbox", "development", "production"])
def test_plaid_tokens_of_every_kind_and_environment(kind: str, env: str) -> None:
    token = f"{kind}-{env}-{FAKE_UUID}"
    for text in (token, f"x {token} y", f"({token})", f"'{token}'", f"={token}&"):
        out = scrub(text)
        assert FAKE_UUID not in out
        assert f"{kind}-{env}-{REDACTED}" in out


@pytest.mark.parametrize("name", SECRET_NAMES)
@pytest.mark.parametrize(
    "template",
    [
        '{{"{n}": "v-not-real-123"}}',
        "{{'{n}': 'v-not-real-123'}}",
        "{n}=v-not-real-123",
        "{n} = 'v-not-real-123'",
        "{n}: v-not-real-123",
        "GET /x?a=1&{n}=v-not-real-123&b=2",
        "{N}: v-not-real-123",
    ],
)
def test_secret_names_in_every_notation(name: str, template: str) -> None:
    for spelled in {name, name.replace("_", "-")}:
        text = template.format(n=spelled, N=spelled.upper())
        out = scrub(text)
        assert "v-not-real-123" not in out, (text, out)
        assert REDACTED in out


def test_headers_and_bearer() -> None:
    text = (
        "PLAID-CLIENT-ID: fake-client-not-real\nPLAID-SECRET: test-secret-not-real\n"
        "Authorization: Bearer fake.mcp_token-not-real\nlater Bearer abc.def-not-real"
    )
    out = scrub(text)
    for v in ("fake-client-not-real", "test-secret-not-real", "mcp_token-not-real", "abc.def"):
        assert v not in out


def test_sqlcipher_key_literal_and_hex_keys() -> None:
    key = "00" * 32
    out = scrub(f"PRAGMA key = \"x'{key}'\"; also bare {key} and X'{key.upper()}'")
    assert key not in out
    assert key.upper() not in out


@pytest.mark.parametrize("length", [24, 30, 32, 40, 64])
def test_long_hex_runs(length: int) -> None:
    value = ("0123456789abcdef" * 5)[:length]
    assert value not in scrub(f"id={value}.")
    assert value not in scrub(f"value {value} end")


def test_registered_values_are_removed_anywhere() -> None:
    s = Scrubber()
    s.register("Test-Passphrase not real 42")
    s.register("short")  # ignored: too short to be a secret this app holds
    s.register(None)
    s.register("Test-Passphrase not real 42")  # twice is harmless
    out = s.scrub("prefixTest-Passphrase not real 42suffix and short")
    assert "Test-Passphrase" not in out
    assert out == f"prefix{REDACTED}suffix and short"


def test_registered_longer_value_wins_over_its_prefix() -> None:
    s = Scrubber()
    s.register("fake-value-not-real")
    s.register("fake-value-not-real-and-longer")
    assert s.scrub("fake-value-not-real-and-longer") == REDACTED


def test_registration_is_thread_safe() -> None:
    s = Scrubber()
    values = [f"fake-secret-{i:04d}-not-real" for i in range(200)]
    threads = [threading.Thread(target=s.register, args=(v,)) for v in values]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    out = s.scrub(" ".join(values))
    assert all(v not in out for v in values)


def test_keeps_what_support_needs() -> None:
    text = (
        "endpoint=/transactions/sync error_code=ITEM_LOGIN_REQUIRED "
        "request_id=6e5e27d5815dd71 item_id=LJ55VyldM1fLrz6xQ6d1HekeeP1lgVHL3JnAL "
        "account_key=ak_0001 client_user_id=0a1b2c3d-0000-4000-8000-123456789abc "
        "duration_ms=812 http_status=400 run_id=17 /link/token/create"
    )
    assert scrub(text) == text


def test_amounts_and_bank_text_in_dumps() -> None:
    row = {
        "amount": "12.34",
        "name": "Fake Coffee Shop",
        "merchant_name": "Fake Coffee",
        "mask": "0000",
        "balances": {"current": 110.5, "available": None, "limit": 2000},
        "account_id": "acc-id-kept",
    }
    for text in (json.dumps(row), repr(row), "{'amount': Decimal('12.34')}"):
        out = scrub(text)
        for v in ("12.34", "Fake Coffee", "0000", "110.5", "2000"):
            assert v not in out, (text, out)
        if "account_id" in text:
            assert "acc-id-kept" in out


def test_escaped_quotes_inside_values() -> None:
    out = scrub(r'{"secret": "a\"b-not-real", "next": 1}')
    assert "b-not-real" not in out
    assert '"next": 1' in out


def _walk(node: Any, path: str = "$") -> list[tuple[str, str, Any]]:
    out: list[tuple[str, str, Any]] = []
    if isinstance(node, dict):
        for k, v in node.items():
            out.append((f"{path}.{k}", k, v))
            out.extend(_walk(v, f"{path}.{k}"))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            out.extend(_walk(v, f"{path}[{i}]"))
    return out


RECORDED_FILES = sorted(RECORDED.rglob("*.json"))


def test_recorded_responses_exist() -> None:
    assert len(RECORDED_FILES) >= 20


@pytest.mark.parametrize("path", RECORDED_FILES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_recorded_responses_lose_every_secret_and_bank_value(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    out = scrub(text)
    data = json.loads(out)  # scrubbing keeps a JSON dump valid JSON
    sensitive = {n.lower() for n in SECRET_NAMES + BANK_DATA_NAMES}
    for where, key, value in _walk(data):
        if key.lower() in sensitive and not isinstance(value, dict | list):
            assert value == REDACTED, where
    assert not re.search(r"(access|public|link)-(sandbox|production)-(?!\[redacted)", out)
    # Request and error identifiers survive.
    original = json.loads(text)
    if "request_id" in original:
        assert data["request_id"] == original["request_id"]


def test_idempotent() -> None:
    samples = [r.example for r in RULES] + [p.read_text(encoding="utf-8") for p in RECORDED_FILES]
    samples.append("PLAID-SECRET: test-secret-not-real")
    for text in samples:
        once = scrub(text)
        assert scrub(once) == once


# --- R2 findings ------------------------------------------------------------------------

PREFIXES = ["b", "B", "r", "R", "u", "U", "f", "F", "rb", "br", "Rb", "bR"]


@pytest.mark.parametrize("prefix", PREFIXES)
def test_string_prefixes_under_secret_names(prefix: str) -> None:
    for text in (
        f"{{'secret': {prefix}'abcdefgh123'}}",
        f'{{"secret": {prefix}"abcdefgh123"}}',
        f"passphrase={prefix}'abcdefgh123' and token={prefix}'abcdefgh123'",
        f"secret={prefix}'abcdefgh123'",
    ):
        out = scrub(text)
        assert "abcdefgh123" not in out, (text, out)


@pytest.mark.parametrize("prefix", PREFIXES)
def test_string_prefixes_under_bank_data_names(prefix: str) -> None:
    out = scrub(f"{{'name': {prefix}'Fake Coffee Shop', 'amount': {prefix}'12.34'}}")
    assert "Fake Coffee" not in out and "12.34" not in out


def test_passphrase_and_password_to_end_of_line() -> None:
    out = scrub("passphrase=correct horse battery not real\nnext line kept")
    assert "horse" not in out and "battery" not in out
    assert out.endswith("next line kept")
    out = scrub("password: b'hunter2hunter' and more words")
    assert "hunter2" not in out and "more words" not in out


def test_escaped_keys_inside_a_json_string() -> None:
    text = r'{"body": "{\"secret\": \"abc-not-real\", \"amount\": 12.34}"}'
    out = scrub(text)
    assert "abc-not-real" not in out and "12.34" not in out


@pytest.mark.parametrize(
    "value", ["['abc-not-real', 'def-not-real']", "('abc-not-real',)", '["abc-not-real"]']
)
def test_sequences_under_secret_names(value: str) -> None:
    for text in (f"{{'access_token': {value}}}", f'{{"secret": {value}}}'):
        out = scrub(text)
        assert "not-real" not in out, (text, out)


def test_no_stray_bracket_after_a_redacted_token() -> None:
    assert scrub("GET /x?token=link-sandbox-abc&x=1") == f"GET /x?token={REDACTED}&x=1"
    assert scrub("token=link-sandbox-abc") == f"token={REDACTED}"


def test_registered_value_in_encoded_forms() -> None:
    s = Scrubber()
    value = 'p@ss wörd/"not real"'
    s.register(value)
    import json as _json
    import urllib.parse as up

    for form in (
        up.quote(value, safe=""),
        up.quote(value),
        up.quote_plus(value),
        _json.dumps(value)[1:-1],
        repr(value)[1:-1],
        repr(value.encode("utf-16-le"))[2:-1],
    ):
        assert s.scrub(f"x {form} y") == f"x {REDACTED} y", form
