# SPDX-License-Identifier: Apache-2.0
"""Replace a bank connection: the data rules (F38; plan: Data model, Connection
continuity).

- `apply_replace` re-points each confirmed account key from the old connection's
  account to the new one, archives the old connection (never deletes it) and
  carries category overrides across.
- Cutover: for each account, views show the old connection's transactions dated
  before the new connection's earliest transaction, and the new connection's from
  that date on (the rule lives in v_transactions; `cutover_date` mirrors it).
- Overrides on old transactions that the cutover hides move to the new
  transaction with the same date, amount and merchant; any that can't be matched
  are reported once as a `replace_unmatched` notice for the Activity tab.

Matching suggestions (type, subtype, mask, name) are lane C's; this module only
applies matches the user confirmed. Every function runs inside the caller's
transaction.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from tallyport.contracts.worker import AccountMatch

Conn = Any


class ReplaceError(ValueError):
    """The matches don't fit the two connections; nothing was changed."""


@dataclass
class CarryResult:
    moved: int = 0
    unmatched: int = 0


@dataclass
class ReplaceResult:
    replaced_keys: list[str] = field(default_factory=list)
    unmatched_keys: list[str] = field(default_factory=list)
    overrides_moved: int = 0
    overrides_unmatched: int = 0


def cutover_date(conn: Conn, new_account_id: str) -> str | None:
    """The new account's earliest transaction date, exactly as v_transactions uses it."""
    row = conn.execute(
        "SELECT MIN(date) FROM transactions WHERE account_id = ? AND removed_at IS NULL",
        (new_account_id,),
    ).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def successors(conn: Conn, item_id: str) -> list[tuple[str, str, str]]:
    """(old_account_id, new_account_id, account_key) for accounts of `item_id` that
    took over from an earlier connection."""
    rows = conn.execute(
        "SELECT o.account_id, n.account_id, n.account_key FROM accounts n"
        " JOIN accounts o ON o.replaced_by_account_id = n.account_id"
        " WHERE n.item_id = ? ORDER BY n.account_id, o.account_id",
        (item_id,),
    ).fetchall()
    return [(str(a), str(b), str(k)) for a, b, k in rows]


def carry_overrides(
    conn: Conn,
    old_account_id: str,
    new_account_id: str,
    *,
    run_id: int | None,
    now: str,
    until: str | None = None,
) -> CarryResult:
    """Move per-transaction overrides on old transactions now hidden by the cutover
    (dated on or after it, and before `until`, the previous cutover, if given) to the
    new transaction with the same date, amount and merchant. A new transaction that
    already has its own override keeps it. Unmatched overrides stay where they are
    (harmless: their transaction is hidden) and are reported in one notice."""
    cut = cutover_date(conn, new_account_id)
    result = CarryResult()
    if cut is None:
        return result
    sql = (
        "SELECT o.override_id, t.date, t.amount_minor, t.merchant_name FROM category_overrides o"
        " JOIN transactions t ON t.transaction_id = o.transaction_id"
        " WHERE t.account_id = ? AND t.date >= ? AND t.removed_at IS NULL"
    )
    args: list[Any] = [old_account_id, cut]
    if until is not None:
        sql += " AND t.date < ?"
        args.append(until)
    used: set[str] = set()
    for override_id, date, amount, merchant in conn.execute(
        sql + " ORDER BY t.date, o.override_id", args
    ).fetchall():
        candidates = conn.execute(
            "SELECT t.transaction_id, EXISTS (SELECT 1 FROM category_overrides c"
            " WHERE c.transaction_id = t.transaction_id) FROM transactions t"
            " WHERE t.account_id = ? AND t.date = ? AND t.amount_minor = ?"
            " AND t.merchant_name IS ? AND t.pending = 0 AND t.removed_at IS NULL"
            " ORDER BY t.transaction_id",
            (new_account_id, date, amount, merchant),
        ).fetchall()
        free = [tid for tid, has in candidates if tid not in used and not has]
        if free:
            used.add(free[0])
            conn.execute(
                "UPDATE category_overrides SET transaction_id = ? WHERE override_id = ?",
                (free[0], override_id),
            )
            result.moved += 1
        elif candidates and all(has and tid not in used for tid, has in candidates):
            pass  # the matching new transaction already carries the user's own override
        else:
            result.unmatched += 1
    if result.unmatched:
        item_id, key = conn.execute(
            "SELECT item_id, account_key FROM accounts WHERE account_id = ?", (new_account_id,)
        ).fetchone()
        conn.execute(
            "INSERT INTO notices (created_at, run_id, kind, item_id, account_key, message_key,"
            " args_json) VALUES (?, ?, 'replace_unmatched', ?, ?, 'notice.replace_unmatched', ?)",
            (now, run_id, item_id, key, json.dumps({"count": result.unmatched})),
        )
    return result


def apply_replace(
    conn: Conn,
    old_item_id: str,
    new_item_id: str,
    matches: Sequence[AccountMatch],
    *,
    run_id: int | None,
    now: str,
) -> ReplaceResult:
    """Re-point confirmed account keys to the new connection and archive the old one.

    A match with new_account_id None leaves that key on the old connection. The new
    account's own fresh key is dropped once nothing uses it, so each account keeps
    one key, its nickname, group and inclusion (F38)."""
    if old_item_id == new_item_id:
        raise ReplaceError("a connection can't replace itself")
    items = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT item_id, archived_at FROM items WHERE item_id IN (?, ?)",
            (old_item_id, new_item_id),
        )
    }
    if old_item_id not in items or new_item_id not in items:
        raise ReplaceError("both connections must exist")
    if items[old_item_id] is not None or items[new_item_id] is not None:
        raise ReplaceError("an archived connection can't take part in Replace")
    keys = [m.old_account_key for m in matches]
    targets = [m.new_account_id for m in matches if m.new_account_id is not None]
    if len(set(keys)) != len(keys) or len(set(targets)) != len(targets):
        raise ReplaceError("each account may be matched once")

    result = ReplaceResult()
    pairs: list[tuple[str, str, str, str]] = []  # old id, new id, new's fresh key, kept key
    for m in matches:
        old = conn.execute(
            "SELECT account_id FROM accounts WHERE account_key = ? AND item_id = ?"
            " AND replaced_by_account_id IS NULL",
            (m.old_account_key, old_item_id),
        ).fetchone()
        if old is None:
            raise ReplaceError("a matched key is not an account of the old connection")
        if m.new_account_id is None:
            result.unmatched_keys.append(m.old_account_key)
            continue
        new = conn.execute(
            "SELECT account_key FROM accounts WHERE account_id = ? AND item_id = ?"
            " AND replaced_by_account_id IS NULL",
            (m.new_account_id, new_item_id),
        ).fetchone()
        if new is None:
            raise ReplaceError("a matched account is not an account of the new connection")
        if conn.execute(
            "SELECT 1 FROM accounts WHERE replaced_by_account_id = ?", (m.new_account_id,)
        ).fetchone():
            raise ReplaceError("a new account already took over another account")
        pairs.append((str(old[0]), m.new_account_id, str(new[0]), m.old_account_key))

    for old_id, new_id, fresh_key, key in pairs:
        stamp = run_id if run_id is not None else _last_run(conn)
        conn.execute(
            "UPDATE accounts SET replaced_by_account_id = ?, changed_run_id = ?"
            " WHERE account_id = ?",
            (new_id, stamp, old_id),
        )
        conn.execute(
            "UPDATE accounts SET account_key = ?, changed_run_id = ? WHERE account_id = ?",
            (key, stamp, new_id),
        )
        if fresh_key != key:
            conn.execute(
                "DELETE FROM account_keys WHERE account_key = ?"
                " AND NOT EXISTS (SELECT 1 FROM accounts WHERE account_key = ?)",
                (fresh_key, fresh_key),
            )
        carried = carry_overrides(conn, old_id, new_id, run_id=run_id, now=now)
        result.overrides_moved += carried.moved
        result.overrides_unmatched += carried.unmatched
        conn.execute(
            "INSERT INTO resync_markers (created_at, reason, account_key, run_id)"
            " VALUES (?, 'replace', ?, ?)",
            (now, key, run_id),
        )
        result.replaced_keys.append(key)

    conn.execute(
        "UPDATE items SET archived_at = ?, status = 'archived', replaced_by_item_id = ?,"
        " changed_run_id = COALESCE(?, changed_run_id) WHERE item_id = ?",
        (now, new_item_id, run_id, old_item_id),
    )
    return result


def _last_run(conn: Conn) -> int:
    row = conn.execute("SELECT MAX(run_id) FROM sync_runs").fetchone()
    if row is None or row[0] is None:
        raise ReplaceError("Replace needs a sync run to stamp the change (F21)")
    return int(row[0])
