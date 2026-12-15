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
    tok = fake.create_link_token(provider.LinkRequest("x", "u", access_token="tok"))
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
