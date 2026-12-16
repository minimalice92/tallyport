# SPDX-License-Identifier: Apache-2.0
"""Connections tab: tree, budget warnings, assign-accounts dialog, link flow (F1, F12, F25)."""

from __future__ import annotations

import dataclasses
from typing import Any

from tallyport.contracts.provider import Limits
from tallyport.contracts.worker import Command, ExitCode, Trigger, WorkerStatus
from tallyport.ui import connections as c
from tallyport.ui.data import TrayData
from tallyport.ui.services import TRIAL_LIMITS
from tallyport.ui.workerclient import JobResult

from .conftest import MemoryUserData


def test_tree_from_fixture(data: TrayData) -> None:
    nodes = c.tree(data.status(), data.accounts())
    assert len(nodes) == 3  # the archived connection is not listed
    tartan = next(n for n in nodes if n.bank.connection_id == "item_tartan")
    assert tartan.label == "Family login (Tartan Bank)"
    assert tartan.accounts and all(a.detail for a in tartan.accounts)
    hound = next(n for n in nodes if n.bank.connection_id == "item_houndstooth")
    assert hound.health == "Needs re-login"
    assert c.BankAction.RELOGIN in hound.actions and c.BankAction.DISCONNECT in hound.actions
    busy = c.tree(data.status(), data.accounts(), worker_busy=True)
    assert all(n.actions == {c.BankAction.RENAME} for n in busy)


def test_account_label_and_detail(data: TrayData) -> None:
    a = data.accounts()[0]
    assert c.account_label(dataclasses.replace(a, mask="1234")).endswith("••1234")
    assert c.account_label(dataclasses.replace(a, mask=None)) == a.nickname
    closed = dataclasses.replace(a, closed=True, included=False, group=None)
    assert c.account_detail(closed) == "No group · closed at the bank · excluded"


def test_disconnected_bank_actions(data: TrayData) -> None:
    b = dataclasses.replace(data.status().active_banks[0], health="disconnected")
    acts = c.bank_actions(b, worker_busy=False)
    assert c.BankAction.RELOGIN not in acts and c.BankAction.DISCONNECT in acts
    archived = dataclasses.replace(b, health="archived")
    assert c.bank_actions(archived, worker_busy=False) == frozenset()


def test_budget_texts(data: TrayData) -> None:
    b = c.budget(data.status(), TRIAL_LIMITS)
    assert b.limit == 10 and b.left == 10 - b.used and not b.exhausted
    text = c.add_bank_confirmation(b)
    assert "for good" in text and "phone number" in text
    low = c.Budget(used=9, limit=10, warn_when_remaining=2)
    assert "reserve" in c.add_bank_confirmation(low)
    assert c.Budget(10, 10, 2).exhausted
    unlimited = c.Budget(3, None, 0)
    assert unlimited.left is None and c.add_bank_confirmation(unlimited).startswith("Add a bank")
    assert "Tartan" in c.add_bank_confirmation(b, replacing="Tartan")
    assert "does not give back" in c.disconnect_confirmation("Tartan")
    assert c.remove_args("i1", keep_data=True) == ["remove", "--item", "i1", "--keep-data"]
    assert c.remove_args("i1", keep_data=False) == ["remove", "--item", "i1"]
    assert c.budget(data.status(), Limits(None, True, 0, False)).left is None


def test_assign_model(data: TrayData) -> None:
    bank = data.status().bank("item_tartan")
    assert bank is not None
    m = c.AssignModel.build(bank, data.accounts("item_tartan"), data.groups())
    assert m.connection_name == "Family login" and m.rows
    assert m.validate() == [] and m.changes() == [] and not m.name_changed()
    m.rows[0].nickname = "  Joint checking "
    m.rows[0].included = not m.rows[0].included
    m.connection_name = "Joint"
    store = MemoryUserData()
    m.save(store)  # type: ignore[arg-type]
    assert store.calls[0] == ("set_connection_nickname", ("item_tartan", "Joint"), {})
    _name, (key,), kw = store.calls[1]
    assert key == m.rows[0].account_key and kw["nickname"] == "Joint checking"
    assert kw["included"] is m.rows[0].included and kw["group"] is None
    for r in m.rows:
        r.included = False
    r = m.rows[0]
    r.nickname, r.group = " ", ""
    problems = m.validate()
    assert any("name" in p for p in problems) and any("group" in p for p in problems)
    assert any("at least one" in p for p in problems)
    r.nickname = "x" * 61
    m.connection_name = "y" * 61
    assert len([p for p in m.validate() if "at most" in p]) == 2


def test_assign_for_new_account(data: TrayData) -> None:
    bank = data.status().bank("item_platypus")
    assert bank is not None
    acc = data.accounts("item_platypus")[0]
    row = c.AssignRow(acc.account_key, acc.plaid_name, None, "New", "Family", True, None)
    m = c.AssignModel("item_platypus", "First Platypus Bank", "", [row], ["Personal"])
    assert m.changes() == [
        (acc.account_key, {"nickname": "New", "group": "Family", "included": True})
    ]


def test_group_edits(data: TrayData) -> None:
    store = MemoryUserData()
    c.set_group(store, ["k1", "k2"], " Family ")  # type: ignore[arg-type]
    assert [call[2] for call in store.calls] == [{"group": "Family"}, {"group": "Family"}]
    try:
        c.set_group(store, ["k1"], " ")  # type: ignore[arg-type]
        raise AssertionError("empty group accepted")
    except ValueError:
        pass
    assert c.rename_group(store, "Personal", "Mine")
    assert not c.rename_group(store, "Personal", "Personal")
    assert not c.rename_group(object(), "a", "b")
    acc = data.accounts()[0]
    flipped = c.toggle_included(store, acc)  # type: ignore[arg-type]
    assert flipped.included is not acc.included


def _result(code: int, item_id: str | None) -> JobResult:
    return JobResult("link", code, WorkerStatus(command="link", exit_code=code, item_id=item_id))


def test_link_flow() -> None:
    started: list[list[str]] = []
    callbacks: list[Any] = []
    synced: list[Trigger] = []
    opened: list[str] = []

    def start(args: list[str], cb: Any) -> bool:
        started.append(args)
        callbacks.append(cb)
        return True

    def sync(trigger: Trigger) -> bool:
        synced.append(trigger)
        return True

    events: list[str] = []

    def open_assign(item: str) -> None:
        events.append(f"dialog:{item}")
        assert synced == []  # nothing syncs before the user has chosen accounts
        opened.append(item)

    flow = c.LinkFlow(
        start, sync, open_assign, lambda: events.append("hold"), lambda: events.append("release")
    )
    assert flow.begin()
    assert started == [["link"]]
    callbacks[0](_result(ExitCode.LINK_ABANDONED, None))
    assert synced == [] and opened == []  # nothing linked, nothing retried
    callbacks[0](_result(ExitCode.OK, "item_new"))
    assert events == ["hold", "dialog:item_new", "release"]
    assert opened == ["item_new"] and synced == [Trigger.LINK]

    def broken(item: str) -> None:
        raise RuntimeError("dialog")

    synced.clear()
    flow2 = c.LinkFlow(start, sync, broken)
    flow2.after_link("item_2")  # a failing dialog still releases and syncs
    assert synced == [Trigger.LINK]
    flow.begin(Command.REPLACE, ["--old-item", "x"])
    assert started[-1] == ["replace", "--old-item", "x"]


def test_controller_run_command(services: Any, spawner: Any) -> None:
    from tallyport.ui.controller import TrayController

    class Sink:
        def show(self, tray: object) -> None:
            pass

    ctl = TrayController(services, Sink())
    told: list[Any] = []

    class Win:
        def status_changed(self) -> None:
            pass

        def progress_changed(self) -> None:
            pass

        def message(self, msg: Any) -> None:
            told.append(msg)

    ctl.listeners.append(Win())
    done: list[int] = []
    assert ctl.run_command(c.remove_args("item_tartan", keep_data=True), lambda r: done.append(1))
    assert ctl.busy() and "busy" in told[-1].text
    spawner.last.finish(ExitCode.SECRETS_UNAVAILABLE)
    services.worker.poll()
    assert done == [1] and ctl.recovery and len(told) == 1  # recovery, not a message
    assert not ctl.busy()


def test_controller_holds_syncs(services: Any) -> None:
    from tallyport.testing.fakes import FakeMutex
    from tallyport.ui.controller import TrayController

    class Sink:
        def show(self, tray: object) -> None:
            pass

    ctl = TrayController(services, Sink())
    assert ctl.hold_syncs()
    assert "sync-test" in FakeMutex.held  # a scheduled run would skip now
    assert not ctl.sync_now(trigger=Trigger.LINK)
    ctl.on_wake()
    assert not ctl.syncing
    ctl.release_syncs()
    assert "sync-test" not in FakeMutex.held
    assert ctl.sync_now(trigger=Trigger.LINK)


def test_purge_helpers(data: TrayData) -> None:
    accounts = data.accounts("item_tartan")
    a = accounts[0]
    assert c.purge_args(a.account_key) == ["purge-account", "--account-key", a.account_key]
    assert not c.can_purge(dataclasses.replace(a, included=True))
    excluded = dataclasses.replace(a, included=False)
    assert c.can_purge(excluded)
    text = c.purge_confirmation(excluded)
    assert "permanent" in text and c.account_label(a) in text
    before = [dataclasses.replace(x, included=True) for x in accounts]
    after = [excluded, *before[1:]]
    assert [x.account_key for x in c.newly_excluded(before, after)] == [a.account_key]
    assert c.newly_excluded(after, after) == []
