# SPDX-License-Identifier: Apache-2.0
"""Replace a connection (F38): account match suggestions."""

from __future__ import annotations

import sqlite3

import pytest

from tallyport.contracts.worker import AccountMatch
from tallyport.sync.replace import MIN_SCORE, AccountInfo, score, suggest_from_db, suggest_matches
from tallyport.testing import fixture_db


def acct(
    ref: str,
    name: str,
    mask: str | None,
    type_: str = "depository",
    subtype: str | None = "checking",
    official: str | None = None,
) -> AccountInfo:
    return AccountInfo(ref, name, official, mask, type_, subtype)


OLD = [
    acct("key-chk", "Everyday Checking", "0000"),
    acct("key-sav", "High Yield Savings", "1111", subtype="savings"),
    acct("key-card", "Rewards Visa", "3333", "credit", "credit card"),
    acct("key-gone", "Old CD", "7777", subtype="cd"),
]
NEW = [
    acct("new-card", "REWARDS VISA", "3333", "credit", "credit card"),
    acct("new-chk", "Everyday Checking", "0000"),
    acct("new-sav", "Savings", "1111", subtype="savings"),
    acct("new-extra", "Second Checking", "2222"),
]


def test_each_old_account_gets_its_best_new_one() -> None:
    matches = suggest_matches(OLD, NEW)
    assert [m.old_account_key for m in matches] == ["key-chk", "key-sav", "key-card", "key-gone"]
    got = {m.old_account_key: m.new_account_id for m in matches}
    assert got == {
        "key-chk": "new-chk",
        "key-sav": "new-sav",
        "key-card": "new-card",
        "key-gone": None,
    }
    chk = matches[0]
    assert (chk.new_name, chk.new_mask, chk.score) == ("Everyday Checking", "0000", 100)
    assert matches[3] == AccountMatch("key-gone", None)


def test_scores() -> None:
    chk = OLD[0]
    assert score(chk, NEW[0]) == 0  # a card never becomes a checking account
    assert score(chk, acct("x", "Everyday Checking", "0000", type_="")) == 0
    assert score(chk, NEW[1]) == 100
    same_but_mask = score(chk, acct("x", "Everyday Checking", "9999"))
    assert same_but_mask == MIN_SCORE - 1  # a different mask is a different account
    assert score(chk, acct("x", "Everyday Checking", None)) == 30 + 20 + 15  # mask unknown
    # name ignores case and punctuation, and either name may match
    assert score(OLD[2], NEW[0]) == 100
    official = acct("x", "Acct", "0000", official="Everyday Checking")
    assert score(chk, official) == 100
    assert score(chk, acct("x", "", "0000")) == 30 + 20 + 35


def test_different_known_masks_are_never_suggested() -> None:
    old = [acct("k1111", "Checking", "1111"), acct("k2222", "Checking", "2222")]
    new = [acct("n2222", "Checking", "2222"), acct("n3333", "Checking", "3333")]
    got = {m.old_account_key: m.new_account_id for m in suggest_matches(old, new)}
    assert got == {"k1111": None, "k2222": "n2222"}  # no 1111 -> 3333


def test_one_to_one_and_threshold() -> None:
    twins_old = [acct("a", "Checking", "1234"), acct("b", "Checking", "5678")]
    new = [acct("n1", "Checking", "5678")]
    got = suggest_matches(twins_old, new)
    assert [(m.old_account_key, m.new_account_id) for m in got] == [("a", None), ("b", "n1")]
    weak = [acct("w", "Brokerage", "9", type_="depository", subtype="money market")]
    assert suggest_matches(weak, [acct("n", "Checking", "1")])[0].new_account_id is None
    assert suggest_matches(weak, [acct("n", "Checking", "1")], min_score=30)[0].score >= 30
    assert suggest_matches([], NEW) == []
    assert [m.new_account_id for m in suggest_matches(OLD[:1], [])] == [None]


@pytest.fixture(scope="module")
def conn() -> sqlite3.Connection:
    return fixture_db.build(None, transactions=10)


def test_from_the_fixture_database(conn: sqlite3.Connection) -> None:
    ids = dict(
        conn.execute(
            "SELECT mask, account_id FROM accounts WHERE item_id = 'item_platypus'"
        ).fetchall()
    )
    matches = {
        m.old_account_key: m for m in suggest_from_db(conn, "item_platypus_old", "item_platypus")
    }
    assert set(matches) == {"acct_checking01", "acct_card00001"}
    assert matches["acct_checking01"].new_account_id == ids["0000"]
    assert matches["acct_card00001"].new_account_id == ids["3333"]
    assert all(m.score == 100 for m in matches.values())
    # a bank with nothing alike: no suggestions
    other = suggest_from_db(conn, "item_tartan", "item_houndstooth")
    assert {m.old_account_key: m.new_account_id for m in other}["acct_mortgage01"] is None
