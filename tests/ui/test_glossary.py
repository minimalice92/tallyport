# SPDX-License-Identifier: Apache-2.0
"""Every key the tray can be asked to show exists in the glossary (rule 22)."""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

from tallyport.branding import identity
from tallyport.contracts.worker import RunResult
from tallyport.ui import glossary
from tallyport.ui.glossary import TEXT, t, t_or

UI = Path(glossary.__file__).parent

# lane D's MessageKey (src/tallyport/worker/main.py); checked against the real class
# when it is present.
WORKER_KEYS = {
    "worker.skipped_running",
    "worker.skipped_paused",
    "worker.busy",
    "worker.link_abandoned",
    "worker.link_failed",
    "worker.budget_exhausted",
    "worker.secrets_unavailable",
    "worker.schema_too_new",
    "worker.usage",
    "worker.internal_error",
    "worker.update_available",
    "worker.up_to_date",
    "worker.key_rotated",
    "worker.key_rotation_failed",
    "worker.database_in_use",
    "worker.rebuilt",
    "worker.imported",
    "worker.import_failed",
    "worker.imported_leftovers_not_deleted",
    "worker.task_registered",
    "worker.task_unregistered",
    "worker.task_failed",
    "worker.uninstall_cleanup_done",
    "worker.uninstall_cleanup_partial",
}
STEPS = {
    "item",
    "accounts",
    "refresh",
    "transactions",
    "liabilities",
    "holdings",
    "investments",
    "investment_transactions",
    "recurring",
}
HEALTH = {"ok", "login_required", "needs_action", "error", "disconnected", "removed", "archived"}


def test_worker_message_keys() -> None:
    assert TEXT.keys() >= WORKER_KEYS
    try:
        main = importlib.import_module(glossary.__name__.split(".")[0] + ".worker.main")
    except ImportError:
        pytest.skip("lane D's worker main is not on this branch yet")
    assert main.MessageKey.all() <= TEXT.keys()


def test_progress_and_status_keys() -> None:
    for step in STEPS:
        assert f"step.{step}" in TEXT
    from tallyport.worker.progress import DETAIL_STEPS

    assert {f"step.{s}" for s in DETAIL_STEPS} <= TEXT.keys()
    assert "waiting.retry" in TEXT
    for h in HEALTH:
        assert f"health.{h}" in TEXT
    for r in RunResult:
        assert f"general.last_{r.value}" in TEXT
    for p in ("plan", "fresh", "detail", "commit", "done"):
        assert f"phase.{p}" in TEXT
    for product in ("transactions", "liabilities", "investments", "recurring"):
        assert f"product.{product}" in TEXT


def test_every_literal_key_in_ui_code_exists() -> None:
    pattern = re.compile(r"""\bt(?:_or)?\(\s*["']([a-z_]+\.[A-Za-z0-9_.]+)["']""")
    missing = []
    for path in UI.rglob("*.py"):
        for key in pattern.findall(path.read_text(encoding="utf-8")):
            if key not in TEXT:
                missing.append(f"{path.name}: {key}")
    assert not missing


def test_texts_format_and_fill_the_app_name() -> None:
    for key in TEXT:
        args = dict.fromkeys(glossary.placeholders(key), "x")
        text = t(key, **args)
        assert "{" not in text and "}" not in text, key
    assert t("menu.open").endswith(identity().display_name)


def test_plain_words() -> None:
    for key, text in TEXT.items():
        assert not re.search(r"\bItems?\b", text), key  # "bank connection", never "Item"
        assert "update mode" not in text.lower(), key  # "re-login"


def test_unknown_keys_do_not_crash() -> None:
    assert t("no.such.key") == "no.such.key"
    assert t_or("no.such.key", "health.ok") == TEXT["health.ok"]
    assert t_or(None, "health.ok") == TEXT["health.ok"]
    assert t("worker.update_available") == f"{identity().display_name}  is available."
