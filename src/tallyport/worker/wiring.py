# SPDX-License-Identifier: Apache-2.0
"""The real WorkerServices, assembled from lanes A, B and C at the integration gate.

Until then the packed worker has nothing to run against: `build_services` raises
ServicesNotWired and the worker exits INTERNAL with that logged. The coordinator
replaces this body (plan: Integration gate, "fakes replaced by the real pieces").

The provider's Plaid environment comes from
`tallyport.worker.environment.resolve_environment(settings, secret_store, identity)`.
"""

from __future__ import annotations

from tallyport.branding import Identity
from tallyport.worker.services import ServicesNotWired, WorkerServices


def build_services(identity: Identity, local_appdata: str | None = None) -> WorkerServices:
    raise ServicesNotWired("worker services are wired at the integration gate")
