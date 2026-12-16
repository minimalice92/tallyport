# SPDX-License-Identifier: Apache-2.0
"""ProviderError survives the exception machinery (contracts v6)."""

from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from tallyport.contracts.provider import ProviderError


@contextmanager
def passthrough() -> Iterator[None]:
    yield


def test_provider_error_passes_through_a_context_manager() -> None:
    with pytest.raises(ProviderError) as info, passthrough():
        raise ProviderError("/transactions/sync", "PRODUCT_NOT_READY", request_id="r-1")
    assert info.value.error_code == "PRODUCT_NOT_READY"
    assert info.value.request_id == "r-1"


def test_provider_errors_compare_by_identity() -> None:
    a = ProviderError("/x", "E")
    b = ProviderError("/x", "E")
    assert a != b and len({a, b}) == 2
