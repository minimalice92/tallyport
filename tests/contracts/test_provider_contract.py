# SPDX-License-Identifier: Apache-2.0
"""Provider contract: Link settings (rule 7), the Item budget (rule 3), error
classification by error_code (rule 18), and fakes that satisfy the protocols."""

from __future__ import annotations

import dataclasses
from decimal import Decimal
from pathlib import Path

import pytest

from tallyport.contracts import platform, products, provider, services, settings
from tallyport.testing import fakes

RECORDED = Path(__file__).parent.parent / "fixtures" / "recorded"


def test_link_request_has_rule_7_defaults_and_no_redirect_uri() -> None:
    req = provider.LinkRequest(client_name="x", client_user_id="u")
    assert req.products == ("transactions",)
    assert req.additional_consented_products == ("liabilities", "investments")
    assert req.days_requested == 730
    assert "redirect_uri" not in {f.name for f in dataclasses.fields(req)}
    assert set(req.products + req.additional_consented_products) <= provider.READ_PRODUCTS


def test_fakes_satisfy_protocols() -> None:
    assert isinstance(fakes.FakeProvider(), provider.ConnectionProvider)
    assert isinstance(fakes.MemorySecretStore(), platform.SecretStore)
    assert isinstance(fakes.FakeScheduler(), platform.Scheduler)
    assert isinstance(fakes.FakeMutex("m"), platform.NamedMutex)
    assert isinstance(fakes.FakeNotifier(), platform.Notifier)
    assert isinstance(fakes.FakePowerEvents(), platform.PowerEvents)
    assert isinstance(fakes.FlagCancel(), services.CancelToken)
    assert isinstance(fakes.RecordingProgress(), services.ProgressSink)


def test_recorded_replay_keeps_decimals() -> None:
    fake = fakes.FakeProvider.from_recorded(RECORDED / "user_good")
    resp = fake.get_accounts("access-sandbox-x")
    assert resp.endpoint == "/accounts/get"
    assert resp.request_id
    assert provider.decimal_fields_ok(resp.data)
    bal = resp.data["accounts"][0]["balances"]["current"]
    assert isinstance(bal, (int, Decimal))  # never float


def test_item_budget_is_enforced() -> None:
    fake = fakes.FakeProvider(item_budget=1)
    fake.script("/sandbox/public_token/create", {}, {})
    fake.script("/item/public_token/exchange", {"access_token": "a", "item_id": "i"})
    spec = provider.SandboxItemSpec(institution_id="ins_109508")
    assert fake.sandbox_create_item(spec).item_id == "i"
    with pytest.raises(fakes.BudgetExceeded):
        fake.sandbox_create_item(spec)
    assert fake.limits().slots_returned_on_removal is False


def test_sandbox_helpers_refused_outside_sandbox() -> None:
    fake = fakes.FakeProvider(environment=provider.Environment.PRODUCTION)
    with pytest.raises(provider.ProviderError) as ex:
        fake.sandbox_reset_login("t")
    assert ex.value.error_code == "SANDBOX_ONLY"


def test_scripted_errors_and_unscripted_calls() -> None:
    err = provider.ProviderError("/transactions/sync", "PRODUCT_NOT_READY", request_id="r1")
    fake = fakes.FakeProvider({"/transactions/sync": [err]}, repeat_last=False)
    with pytest.raises(provider.ProviderError) as ex:
        fake.sync_transactions("t", provider.SyncPageRequest(cursor=None))
    assert "r1" in str(ex.value)
    with pytest.raises(provider.ProviderError):
        fake.get_item("t")
    assert len(fake.calls_to("/transactions/sync")) == 1


def test_link_token_update_mode_is_recorded() -> None:
    fake = fakes.FakeProvider({"/link/token/create": [{"link_token": "link-sandbox-1"}]})
    tok = fake.create_link_token(
        provider.LinkRequest.update("x", "u", "tok", account_selection=True)
    )
    assert tok.link_token == "link-sandbox-1"
    assert fake.calls[-1].args["mode"] == "update"


@pytest.mark.parametrize(
    ("code", "action"),
    [
        ("PRODUCT_NOT_READY", products.ErrorAction.RETRY_NEXT_RUN),
        ("NO_LIABILITY_ACCOUNTS", products.ErrorAction.NOT_APPLICABLE),
        ("NO_INVESTMENT_ACCOUNTS", products.ErrorAction.NOT_APPLICABLE),
        ("PRODUCTS_NOT_SUPPORTED", products.ErrorAction.NOT_APPLICABLE),
        ("ITEM_LOGIN_REQUIRED", products.ErrorAction.RELOGIN),
    ],
)
def test_error_table_by_code(code: str, action: products.ErrorAction) -> None:
    assert products.classify(code) == action


def test_unknown_error_code_is_not_silently_ignored() -> None:
    assert products.classify("SOMETHING_NEW") not in (
        products.ErrorAction.NOT_APPLICABLE,
        products.ErrorAction.RETRY_NEXT_RUN,
    )


def test_settings_registry_is_consistent() -> None:
    keys = [s.key for s in settings.REGISTRY]
    assert len(keys) == len(set(keys))
    for s in settings.REGISTRY:
        assert isinstance(s.default, s.type), s.key
        assert s.description.strip(), s.key
        assert s.glossary_key == f"setting.{s.key}"
        assert s.key.split(".")[0] in {g.value for g in settings.Group}, s.key
        if s.group is settings.Group.INTERNAL:
            assert not s.user_visible and not s.exported


def test_hosted_stub_conforms_and_never_calls_out() -> None:
    from tallyport.providers.hosted import HostedProvider

    hosted = HostedProvider("https://example.invalid")
    assert isinstance(hosted, provider.ConnectionProvider)
    assert hosted.limits().max_connections is None
    calls = [
        lambda: hosted.create_link_token(provider.LinkRequest("x", "u")),
        lambda: hosted.exchange_public_token("p"),
        lambda: hosted.get_item("t"),
        lambda: hosted.remove_item("t"),
        lambda: hosted.get_accounts("t"),
        lambda: hosted.sync_transactions("t", provider.SyncPageRequest(cursor=None)),
        lambda: hosted.refresh_transactions("t"),
        lambda: hosted.get_recurring("t"),
        lambda: hosted.get_liabilities("t"),
        lambda: hosted.get_holdings("t"),
        lambda: hosted.sandbox_create_item(provider.SandboxItemSpec("ins_1")),
        lambda: hosted.sandbox_reset_login("t"),
    ]
    for call in calls:
        with pytest.raises(provider.ProviderError):
            call()
    hosted.close()


def test_frozen_files_exist() -> None:
    from tallyport import contracts

    root = Path(contracts.__file__).parent.parent
    for rel in contracts.FROZEN_FILES:
        assert (root / rel).is_file(), rel


def test_link_request_shapes() -> None:
    provider.LinkRequest.new("x", "u").check()
    upd = provider.LinkRequest.update("x", "u", "tok", account_selection=False)
    upd.check()
    assert upd.products == ()
    bad = [
        provider.LinkRequest("x", "u", access_token="tok"),  # update mode with products
        provider.LinkRequest("x", "u", days_requested=90),
        provider.LinkRequest("x", "u", products=("transactions", "auth")),
    ]
    for req in bad:
        with pytest.raises(ValueError):
            req.check()


def test_poll_link_states() -> None:
    fake = fakes.FakeProvider(
        {
            "/link/token/create": [{"link_token": "link-sandbox-1"}],
            "/link/token/get": [{}, {"public_token": "public-sandbox-1"}, {"abandoned": True}],
            "/item/public_token/exchange": [{"access_token": "a", "item_id": "i"}],
        }
    )
    tok = fake.create_link_token(provider.LinkRequest.new("x", "u"))
    assert fake.poll_link(tok) is None
    exchange = fake.poll_link(tok)
    assert exchange is not None
    assert exchange.item_id == "i"
    with pytest.raises(provider.ProviderError):
        fake.poll_link(tok)


def test_recorded_text_is_kept_byte_for_byte() -> None:
    folder = RECORDED / "user_good"
    fake = fakes.FakeProvider.from_recorded(folder)
    resp = fake.get_accounts("t")
    assert resp.text == (folder / "04_accounts_get.json").read_text(encoding="utf-8")
    assert "23631.9805" in fakes.dumps_exact({"v": Decimal("23631.9805")})


def _numbers(value: object) -> list[Decimal]:
    if isinstance(value, dict):
        return [n for v in value.values() for n in _numbers(v)]
    if isinstance(value, list):
        return [n for v in value for n in _numbers(v)]
    return [value] if isinstance(value, Decimal) else []


def test_every_recorded_amount_converts_exactly_or_rounds_half_even() -> None:
    import json

    from tallyport.money import from_minor, plaid_to_minor

    seen_sub_cent = False
    for path in RECORDED.glob("*/*.json"):
        data = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
        for n in _numbers(data):
            minor = plaid_to_minor(n, 2)
            assert abs(from_minor(minor, 2) - n) <= Decimal("0.005"), (path.name, n)
            seen_sub_cent |= n != n.quantize(Decimal("0.01"))
    assert seen_sub_cent  # Sandbox does send sub-cent values (R1 C1)
    assert plaid_to_minor(Decimal("0.125"), 2) == 12
    assert plaid_to_minor(Decimal("0.135"), 2) == 14
    assert plaid_to_minor("-23631.9805", 2) == -2363198


def test_link_poll_errors_are_classified() -> None:
    for code in ("LINK_ABANDONED", "LINK_EXPIRED"):
        assert products.classify(code) is products.ErrorAction.LINK_ABANDONED


def test_table_sets_cover_every_table() -> None:
    from tallyport.contracts.storage import PLAID_TABLES, SHARED_TABLES, USER_TABLES
    from tallyport.storage.migrations import m0001_initial

    owners = {t.name: t.owner for t in m0001_initial.SCHEMA.tables}
    assert {n for n, o in owners.items() if o == "sync"} == PLAID_TABLES
    assert {n for n, o in owners.items() if o == "user"} == USER_TABLES
    assert {n for n, o in owners.items() if o == "shared"} == SHARED_TABLES
