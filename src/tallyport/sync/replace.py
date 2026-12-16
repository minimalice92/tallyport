# SPDX-License-Identifier: Apache-2.0
"""Replace a connection (F38): suggest which new account each old account becomes.

The worker shows these suggestions in the tray's assign-accounts dialog; the user
confirms each one, and only then do the old account keys move (lane A's writer).
Nothing here writes or calls Plaid.

Scoring, 0 to 100, from the bank's own descriptive fields only (names and masks,
never balances or numbers):
- type must match, or the pair is not offered (a card never becomes a checking
  account): 30
- same subtype: 20
- same mask (the last digits the bank shows): 35; both masks known and different
  means a different account, so the pair stays below MIN_SCORE whatever else
  matches (two checking accounts at one bank differ only by mask)
- name likeness (name or official name, case and punctuation ignored): up to 15

Pairs are taken best score first, each account at most once on either side; an old
account whose best remaining pair scores below MIN_SCORE gets no suggestion.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Final

from tallyport.contracts.worker import AccountMatch

W_TYPE: Final = 30
W_SUBTYPE: Final = 20
W_MASK: Final = 35
W_NAME: Final = 15
MIN_SCORE: Final = 50

_WORD = re.compile(r"[^0-9a-z]+")


@dataclass(frozen=True)
class AccountInfo:
    """One account as the dialog sees it. `ref` is the old account_key or the new
    account_id."""

    ref: str
    name: str | None
    official_name: str | None
    mask: str | None
    type: str | None
    subtype: str | None


def _norm(text: str | None) -> str:
    return _WORD.sub(" ", (text or "").lower()).strip()


def _name_likeness(a: AccountInfo, b: AccountInfo) -> float:
    best = 0.0
    for x in (a.name, a.official_name):
        for y in (b.name, b.official_name):
            nx, ny = _norm(x), _norm(y)
            if nx and ny:
                best = max(best, SequenceMatcher(None, nx, ny).ratio())
    return best


def score(old: AccountInfo, new: AccountInfo) -> int:
    """0 when the types differ; otherwise the weighted sum above."""
    if not old.type or old.type != new.type:
        return 0
    total = W_TYPE
    if old.subtype and old.subtype == new.subtype:
        total += W_SUBTYPE
    if old.mask and old.mask == new.mask:
        total += W_MASK
    total += round(W_NAME * _name_likeness(old, new))
    if old.mask and new.mask and old.mask != new.mask:
        return min(total, MIN_SCORE - 1)
    return min(total, 100)


def suggest_matches(
    old: Sequence[AccountInfo], new: Sequence[AccountInfo], *, min_score: int = MIN_SCORE
) -> list[AccountMatch]:
    """One AccountMatch per old account, in the order given."""
    pairs = sorted(
        ((score(o, n), i, j) for i, o in enumerate(old) for j, n in enumerate(new)),
        key=lambda p: (-p[0], p[1], p[2]),
    )
    chosen: dict[int, tuple[int, int]] = {}
    taken: set[int] = set()
    for s, i, j in pairs:
        if s < min_score:
            break
        if i in chosen or j in taken:
            continue
        chosen[i] = (j, s)
        taken.add(j)
    out = []
    for i, o in enumerate(old):
        if i in chosen:
            j, s = chosen[i]
            n = new[j]
            out.append(AccountMatch(o.ref, n.ref, n.name, n.mask, s))
        else:
            out.append(AccountMatch(o.ref, None))
    return out


def _accounts(conn: sqlite3.Connection, item_id: str, ref: str) -> list[AccountInfo]:
    rows = conn.execute(
        f"SELECT {ref}, name, official_name, mask, type, subtype FROM accounts"  # noqa: S608
        " WHERE item_id = ? AND (? = 'account_id' OR account_key IS NOT NULL)"
        " ORDER BY type, subtype, mask, name, account_id",
        (item_id, ref),
    ).fetchall()
    seen: dict[str, AccountInfo] = {}
    for r in rows:
        seen.setdefault(str(r[0]), AccountInfo(str(r[0]), r[1], r[2], r[3], r[4], r[5]))
    return list(seen.values())


def suggest_from_db(
    conn: sqlite3.Connection, old_item_id: str, new_item_id: str
) -> list[AccountMatch]:
    """Suggestions for the worker's replace command: old accounts by account_key, new
    accounts by account_id (the new connection has been synced once)."""
    return suggest_matches(
        _accounts(conn, old_item_id, "account_key"),
        _accounts(conn, new_item_id, "account_id"),
    )


__all__ = ["MIN_SCORE", "AccountInfo", "score", "suggest_from_db", "suggest_matches"]
