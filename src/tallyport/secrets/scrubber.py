# SPDX-License-Identifier: Apache-2.0
"""The log scrubber (rule 4, F28): every log line, crash report and diagnostics export
passes through `Scrubber.scrub` before it reaches a file.

What it removes is listed in one place, `RULES`, in the order the rules run, so a
reviewer can audit coverage from this table and the matching tests in
tests/secrets/test_scrubber.py (one test per rule). In short:

1. Exact values: every secret the process has read from or written to the secret
   store is registered (`register`) and replaced wherever it appears.
2. Shapes: Plaid tokens, `Bearer` credentials, SQLCipher raw-key literals and long
   hexadecimal runs (Plaid client IDs are 24 hex digits, secrets 30, the database
   key 64), whatever field they sit in.
3. Names: the value after a secret-bearing name (access_token, secret, client_id,
   passphrase, password, token, authorization, ...) in JSON, Python reprs,
   `name=value` pairs, query strings and HTTP headers.
4. Bank data: values of the Plaid fields that carry amounts, balances, account
   numbers or transaction text, when they appear as JSON or repr keys, so a dumped
   response can't leak transaction detail into a diagnostics zip (F28).

It keeps what a support request needs: error codes, request IDs, item and account
IDs, endpoint names and timings. Over-redaction is preferred to a leak.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

REDACTED: Final = "[redacted]"

# Registered exact values shorter than this are ignored: too short to be a secret this
# app holds, and replacing them would garble ordinary text.
MIN_REGISTERED_LENGTH: Final = 8

# Names whose value is always secret, in any notation (JSON, repr, name=value, header).
SECRET_NAMES: Final = (
    "access_token",
    "public_token",
    "link_token",
    "processor_token",
    "user_token",
    "secret",
    "client_secret",
    "client_id",
    "plaid_client_id",
    "plaid_secret",
    "password",
    "passphrase",
    "backup_passphrase",
    "db_key",
    "database_key",
    "api_key",
    "token",
    "bearer_token",
    "mcp_token",
    "authorization",
    "cookie",
    "set_cookie",
)

# Plaid response fields that carry money, account numbers or transaction text. Their
# values are removed when they appear as quoted keys (JSON or a Python repr), which is
# how a response or a row would reach a log. Not applied to bare name=value text, where
# words such as "limit" or "name" are ordinary log vocabulary.
BANK_DATA_NAMES: Final = (
    # account numbers (Auth is never requested, but a stray dump must still be clean)
    "account",
    "account_number",
    "routing",
    "wire_routing",
    "iban",
    "bic",
    "mask",
    # names and free text
    "name",
    "official_name",
    "merchant_name",
    "original_description",
    "description",
    # amounts and balances
    "amount",
    "amount_minor",
    "current",
    "available",
    "limit",
    "balance",
    "last_statement_balance",
    "minimum_payment_amount",
    "last_payment_amount",
    "next_monthly_payment",
    "last_statement_balance_minor",
    "statement_balance_minor",
    "principal_balance",
    "ytd_interest_paid",
    "ytd_principal_paid",
    "origination_principal_amount",
    "average_amount",
    "last_amount",
    "quantity",
    "institution_price",
    "institution_value",
    "cost_basis",
    "close_price",
    "price",
    "fees",
)


def _name_alternation(names: tuple[str, ...]) -> str:
    # client_id also matches client-id, clientid and CLIENT-ID.
    parts = sorted({re.escape(n).replace("_", "[-_]?") for n in names}, key=len, reverse=True)
    return "|".join(parts)


_SECRET_ALT = _name_alternation(SECRET_NAMES)
_BANK_ALT = _name_alternation(BANK_DATA_NAMES)

# Names whose value is redacted to the end of the line in name=value text, since a
# typed passphrase may hold spaces.
LINE_SECRET_NAMES: Final = ("password", "passphrase", "backup_passphrase")
_LINE_ALT = _name_alternation(LINE_SECRET_NAMES)

# Values after a key. Order matters: escaped quotes (JSON inside a JSON string), then
# quoted strings with an optional Python prefix (b'', r'', rb'', u'', f''), then, for
# secret names, a list or tuple, then a scalar (number, true, false, null, None).
_ESCAPED_VALUE = r"(?P<evq>\\[\"'])(?:(?!(?P=evq)).)*?(?P=evq)"
_QUOTED_VALUE = r"(?:[bBrRuUfF]{1,2})?(?P<vq>[\"'])(?:(?!(?P=vq))[^\\]|\\.)*(?P=vq)"
_SEQUENCE_VALUE = r"\[[^\]]*\]|\([^)]*\)"
_SCALAR_VALUE = r"[-+]?[\w.]+(?:\([^)]*\))?"  # 12.34, null, None, Decimal('12.34')
_NOT_DONE = r"(?!\[redacted\])"  # keeps scrub() idempotent
# An unquoted name=value value: up to a separator, but a "[redacted]" left by an
# earlier rule is part of it (no stray "]").
_BARE_VALUE = r"(?:Bearer\s+)?(?:\[redacted\]|[^\s,;&'\"}\])\[])+"


def _quoted_key(alternation: str, *, sequences: bool) -> re.Pattern[str]:
    values = [_ESCAPED_VALUE, _QUOTED_VALUE]
    if sequences:
        values.append(_SEQUENCE_VALUE)
    values.append(_SCALAR_VALUE)
    return re.compile(
        r"(?P<head>(?P<kq>\\?[\"'])(?:"
        + alternation
        + r")(?P=kq)\s*:\s*)"
        + _NOT_DONE
        + r"(?:"
        + "|".join(values)
        + r")",
        re.IGNORECASE,
    )


def _quoted_key_sub(m: re.Match[str]) -> str:
    quote = m.group("evq") or m.group("vq") or '"'
    return f"{m.group('head')}{quote}{REDACTED}{quote}"


@dataclass(frozen=True)
class Rule:
    """One scrubbing rule. `example` is a fake input the rule must change; the test
    suite runs every rule's example, so the table and the tests can't drift."""

    name: str
    covers: str
    pattern: re.Pattern[str]
    replace: str | Callable[[re.Match[str]], str]
    example: str


RULES: Final[tuple[Rule, ...]] = (
    Rule(
        "plaid_token",
        "Plaid access, public, link, processor and user tokens in any environment",
        re.compile(
            r"\b(?P<kind>access|public|link|processor|user)-"
            r"(?P<env>sandbox|development|production)-[A-Za-z0-9-]+",
            re.IGNORECASE,
        ),
        lambda m: f"{m.group('kind')}-{m.group('env')}-{REDACTED}",
        "token access-sandbox-0a1b2c3d-0000-4000-8000-123456789abc used",
    ),
    Rule(
        "secret_in_quoted_key",
        "JSON or repr value under a secret name, e.g. {'secret': '...'}",
        _quoted_key(_SECRET_ALT, sequences=True),
        _quoted_key_sub,
        '{"client_id": "fake-client-not-real", "secret": "test-secret-not-real"}',
    ),
    Rule(
        "line_secret_to_end_of_line",
        "password= and passphrase= values in plain text, to the end of the line",
        re.compile(
            r"(?P<head>(?<![\w-])(?:" + _LINE_ALT + r")\s*[=:]\s*)[^\r\n]+",
            re.IGNORECASE,
        ),
        lambda m: f"{m.group('head')}{REDACTED}",
        "user set passphrase=correct horse battery not real",
    ),
    Rule(
        "secret_in_name_value",
        "name=value, name: value, query strings and HTTP headers under a secret name",
        re.compile(
            r"(?P<head>(?<![\w-])(?:"
            + _SECRET_ALT
            + r")\s*[=:]\s*)"
            + _NOT_DONE
            + r"(?:"
            + "|".join((_ESCAPED_VALUE, _QUOTED_VALUE, _BARE_VALUE))
            + r")",
            re.IGNORECASE,
        ),
        lambda m: f"{m.group('head')}{REDACTED}",
        "GET /cb?public_token=pt-not-real&state=1 PLAID-SECRET: test-secret-not-real",
    ),
    Rule(
        "bearer",
        "Bearer credentials anywhere (the MCP HTTP token)",
        re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE),
        f"Bearer {REDACTED}",
        "sent Bearer fake.mcp-token_not-real to 127.0.0.1",
    ),
    Rule(
        "sqlcipher_key_literal",
        "SQLCipher raw-key literals such as PRAGMA key = \"x'...'\"",
        re.compile(r"\b[xX]'[0-9A-Fa-f]*'"),
        f"x'{REDACTED}'",
        "PRAGMA key = \"x'00112233'\"",
    ),
    Rule(
        "long_hex",
        "Hex runs of 24 or more digits: Plaid client IDs (24), secrets (30), keys (64)",
        re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f]{24,}(?![0-9A-Za-z])"),
        REDACTED,
        "id 0123456789abcdef01234567 and 30-digit 0123456789abcdef0123456789abcd",
    ),
    Rule(
        "bank_data_in_quoted_key",
        "Amounts, balances, account numbers and transaction text in dumped responses",
        _quoted_key(_BANK_ALT, sequences=False),
        _quoted_key_sub,
        '{"amount": 12.34, "name": "Fake Coffee", "mask": "0000"}',
    ),
)


def _encoded_forms(value: str) -> set[str]:
    """The value as it may appear in a log: as is, URL-encoded, JSON-escaped, as a
    Python repr, and as the repr of its UTF-16-LE bytes (the credential blob)."""
    return {
        value,
        urllib.parse.quote(value, safe=""),
        urllib.parse.quote(value),
        urllib.parse.quote_plus(value),
        json.dumps(value)[1:-1],
        repr(value)[1:-1],
        repr(value.encode("utf-16-le"))[2:-1],
    }


class Scrubber:
    """Implements contracts.services.Scrubber. Thread-safe."""

    def __init__(self, rules: tuple[Rule, ...] = RULES) -> None:
        self._rules = rules
        self._lock = threading.Lock()
        self._values: frozenset[str] = frozenset()
        self._literal: re.Pattern[str] | None = None

    def register(self, value: str | None) -> None:
        """Redact this exact value from now on, wherever it appears. The secret store
        registers every value it reads or writes; call it for any other secret too."""
        if value is None or len(value) < MIN_REGISTERED_LENGTH:
            return
        forms = {f for f in _encoded_forms(value) if len(f) >= MIN_REGISTERED_LENGTH}
        with self._lock:
            if forms <= self._values:
                return
            self._values = self._values | forms
            ordered = sorted(self._values, key=len, reverse=True)
            self._literal = re.compile("|".join(re.escape(v) for v in ordered))

    def scrub(self, text: str) -> str:
        literal = self._literal
        if literal is not None:
            text = literal.sub(REDACTED, text)
        for rule in self._rules:
            text = rule.pattern.sub(rule.replace, text)
        return text


_default = Scrubber()


def default_scrubber() -> Scrubber:
    """The process-wide scrubber used by file logging and the secret store."""
    return _default


def scrub(text: str) -> str:
    return _default.scrub(text)
