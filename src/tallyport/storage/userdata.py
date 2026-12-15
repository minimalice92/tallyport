# SPDX-License-Identifier: Apache-2.0
"""Tray-side writes: user tables only (rule 5; contracts.storage.UserDataStore).

Every change that alters what the views show without a sync stamping the rows
(nickname, group, inclusion, category overrides) writes a resync_markers row in
the same transaction, so change-feed consumers (F21) know to re-read the account;
a merchant rule affects every account and writes one marker with no account_key.
"""

from __future__ import annotations

from typing import Any

from tallyport.storage.db import Conn, transaction, utc_now


class UserDataStore:
    """Implements contracts.storage.UserDataStore on its own connection."""

    def __init__(self, conn: Conn) -> None:
        self.conn = conn

    # --- helpers -------------------------------------------------------------------------
    def _marker(self, reason: str, account_key: str | None, now: str) -> None:
        self.conn.execute(
            "INSERT INTO resync_markers (created_at, reason, account_key, run_id)"
            " VALUES (?, ?, ?, NULL)",
            (now, reason, account_key),
        )

    def _ensure_group(self, name: str, now: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO account_groups (name, sort_order, created_at)"
            " VALUES (?, (SELECT COALESCE(MAX(sort_order), -1) + 1 FROM account_groups), ?)",
            (name, now),
        )

    @staticmethod
    def _clean(value: str, what: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError(f"{what} can't be empty")
        return text

    def _override_key(self, transaction_id: str | None) -> str | None:
        if transaction_id is None:
            return None
        row = self.conn.execute(
            "SELECT a.account_key FROM transactions t JOIN accounts a"
            " ON a.account_id = t.account_id WHERE t.transaction_id = ?",
            (transaction_id,),
        ).fetchone()
        if row is None:
            raise KeyError("no such transaction")
        return str(row[0])

    # --- connections -----------------------------------------------------------------------
    def set_connection_nickname(self, item_id: str, nickname: str | None) -> None:
        """None (or blank) clears it; views then show the bank's name."""
        now = utc_now()
        with transaction(self.conn):
            if (
                self.conn.execute("SELECT 1 FROM items WHERE item_id = ?", (item_id,)).fetchone()
                is None
            ):
                raise KeyError("no such bank connection")
            value = nickname.strip() if nickname else None
            self.conn.execute(
                "INSERT INTO connection_settings (item_id, nickname, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT (item_id) DO UPDATE SET nickname = excluded.nickname,"
                " updated_at = excluded.updated_at",
                (item_id, value or None, now),
            )

    # --- accounts ----------------------------------------------------------------------------
    def set_account_fields(
        self,
        account_key: str,
        *,
        nickname: str | None = None,
        group: str | None = None,
        included: bool | None = None,
    ) -> None:
        """None leaves a field as it is. Unknown groups are created."""
        now = utc_now()
        with transaction(self.conn):
            row = self.conn.execute(
                "SELECT nickname, account_group, included FROM account_keys WHERE account_key = ?",
                (account_key,),
            ).fetchone()
            if row is None:
                raise KeyError("no such account")
            changes: dict[str, Any] = {}
            if nickname is not None and self._clean(nickname, "nickname") != row[0]:
                changes["nickname"] = self._clean(nickname, "nickname")
                self._marker("nickname", account_key, now)
            if group is not None and self._clean(group, "group") != row[1]:
                changes["account_group"] = self._clean(group, "group")
                self._ensure_group(changes["account_group"], now)
                self._marker("group", account_key, now)
            if included is not None and int(included) != row[2]:
                changes["included"] = int(included)
                self._marker("include" if included else "exclude", account_key, now)
            if changes:
                sets = ", ".join(f"{c} = ?" for c in changes)
                self.conn.execute(
                    f"UPDATE account_keys SET {sets} WHERE account_key = ?",  # noqa: S608
                    [*changes.values(), account_key],
                )

    def add_group(self, name: str) -> None:
        with transaction(self.conn):
            self._ensure_group(self._clean(name, "group"), utc_now())

    def rename_group(self, old: str, new: str) -> None:
        """Every account in the group follows (ON UPDATE CASCADE) and gets a marker."""
        now = utc_now()
        new = self._clean(new, "group")
        with transaction(self.conn):
            if (
                self.conn.execute("SELECT 1 FROM account_groups WHERE name = ?", (old,)).fetchone()
                is None
            ):
                raise KeyError("no such group")
            if self.conn.execute("SELECT 1 FROM account_groups WHERE name = ?", (new,)).fetchone():
                raise ValueError("a group with that name exists")
            keys = [
                r[0]
                for r in self.conn.execute(
                    "SELECT account_key FROM account_keys WHERE account_group = ?", (old,)
                )
            ]
            self.conn.execute("UPDATE account_groups SET name = ? WHERE name = ?", (new, old))
            for key in keys:
                self._marker("group", key, now)

    # --- category overrides ---------------------------------------------------------------
    def add_category_override(
        self,
        *,
        transaction_id: str | None,
        merchant: str | None,
        category_primary: str,
        category_detailed: str | None,
    ) -> int:
        """One transaction, or every transaction from a merchant (exactly one of the
        two). A second override for the same target replaces the first."""
        if (transaction_id is None) == (merchant is None):
            raise ValueError("give a transaction or a merchant, not both")
        primary = self._clean(category_primary, "category")
        now = utc_now()
        with transaction(self.conn):
            key = self._override_key(transaction_id)
            column = "transaction_id" if transaction_id is not None else "merchant"
            target = transaction_id if transaction_id is not None else merchant
            self.conn.execute(
                f"DELETE FROM category_overrides WHERE {column} = ?",  # noqa: S608
                (target,),
            )
            cur = self.conn.execute(
                "INSERT INTO category_overrides (transaction_id, merchant, category_primary,"
                " category_detailed, created_at) VALUES (?, ?, ?, ?, ?)",
                (transaction_id, merchant, primary, category_detailed, now),
            )
            self._marker("category_override", key, now)
            return int(cur.lastrowid)

    def remove_category_override(self, override_id: int) -> None:
        now = utc_now()
        with transaction(self.conn):
            row = self.conn.execute(
                "SELECT transaction_id FROM category_overrides WHERE override_id = ?",
                (override_id,),
            ).fetchone()
            if row is None:
                raise KeyError("no such category override")
            key = None if row[0] is None else self._override_key(row[0])
            self.conn.execute(
                "DELETE FROM category_overrides WHERE override_id = ?", (override_id,)
            )
            self._marker("category_override", key, now)
