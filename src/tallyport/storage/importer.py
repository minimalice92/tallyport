# SPDX-License-Identifier: Apache-2.0
"""One-time import from an upstream plaid-sync INI and database (F18).

Upstream keeps the Plaid keys and every access token in a plain INI file, and
its data in a plain SQLite file. The import:

1. moves the client ID, the secret and each access token into the secret store
   (rule 4); a credential already stored with a different value is kept, never
   overwritten, and reported;
2. finds each token's item_id through `resolve_item` (the worker passes the
   provider's /item/get, so only the worker calls Plaid, rule 5; no Item is
   ever created, rule 3);
3. writes items, accounts, balances, transactions (removed ones as tombstones),
   securities, holdings and investment transactions through the single writer
   in one run with trigger `migration`, each row normalized by the product
   modules' field maps from the object upstream stored;
4. applies upstream's per-section `accounts =` filter as excluded accounts;
5. lists the plain-text leftovers (the INI, its `.bkp` copies and the upstream
   database) so the app can offer `secure_delete` for each.

The transactions cursor is deliberately not imported: the first sync then
re-reads the full history with the fields Tallyport requests, and upserts it
onto the imported rows by transaction_id.
"""

from __future__ import annotations

import configparser
import os
import secrets
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final

from tallyport.branding import Identity, identity
from tallyport.contracts.platform import SecretStore
from tallyport.contracts.products import NormalizedBatch, TableMap
from tallyport.contracts.provider import PLAID_API_VERSION, RawResponse
from tallyport.contracts.storage import ItemUpdate
from tallyport.storage.fieldmaps import exact_json, map_row, parse_exact
from tallyport.storage.writer import DbSyncWriter

IMPORT_TRIGGER: Final = "migration"
# Upstream INI sections that are not bank logins.
_NOT_ACCOUNTS: Final = frozenset({"PLAID", "plaid-sync"})
# Upstream's environments; Plaid retired Development, so its keys are not imported.
_ENVIRONMENTS: Final = {"sandbox": "sandbox", "production": "production"}
# Tallyport tables the import fills, each through its field map.
_IMPORTED: Final = (
    "accounts",
    "balances",
    "transactions",
    "securities",
    "investment_holdings",
    "investment_transactions",
)


class UpstreamImportError(Exception):
    """The upstream files can't be imported; nothing was written to the database."""


@dataclass(frozen=True)
class UpstreamLogin:
    section: str  # the user's name for the login in the INI
    access_token: str  # memory only
    accounts: tuple[str, ...]  # upstream's filter: masks or account_ids; empty = all


@dataclass(frozen=True)
class UpstreamConfig:
    client_id: str | None
    secret: str | None
    environment: str
    dbfile: Path | None
    logins: tuple[UpstreamLogin, ...]

    def __repr__(self) -> str:  # never show the secret or tokens
        return f"UpstreamConfig(environment={self.environment!r}, logins={len(self.logins)})"


@dataclass
class ImportResult:
    run_id: int | None = None
    item_ids: list[str] = field(default_factory=list)
    rows: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)  # codes and names, never values
    leftovers: list[Path] = field(default_factory=list)  # plain-text files to offer deleting


def read_config(ini_path: Path) -> UpstreamConfig:
    cp = configparser.ConfigParser(interpolation=None)
    if not cp.read(ini_path, encoding="utf-8"):
        raise UpstreamImportError("the upstream INI file can't be read")
    plaid = cp["PLAID"] if cp.has_section("PLAID") else {}
    sync = cp["plaid-sync"] if cp.has_section("plaid-sync") else {}
    dbfile = sync.get("dbfile")
    logins = []
    for name in cp.sections():
        if name in _NOT_ACCOUNTS or "access_token" not in cp[name]:
            continue
        raw = cp[name].get("accounts", "")
        logins.append(
            UpstreamLogin(
                name,
                cp[name]["access_token"].strip(),
                tuple(a.strip() for a in raw.split(",") if a.strip()),
            )
        )
    db = None
    if dbfile:
        db = Path(dbfile)
        if not db.is_absolute():
            db = ini_path.parent / db
    return UpstreamConfig(
        plaid.get("client_id"),
        plaid.get("secret"),
        str(plaid.get("environment", "sandbox")).strip().lower(),
        db,
        tuple(logins),
    )


def leftovers(ini_path: Path, config: UpstreamConfig | None = None) -> list[Path]:
    """The INI, upstream's `<ini>.<time>.bkp` copies and the plain database."""
    found = [ini_path] if ini_path.exists() else []
    found += sorted(ini_path.parent.glob(ini_path.name + ".*.bkp"))
    if config and config.dbfile and config.dbfile.exists():
        found.append(config.dbfile)
    return found


def secure_delete(path: Path) -> None:
    """Overwrite a file with random bytes, flush it to disk, then delete it.

    On SSDs and copy-on-write storage the old blocks may survive; the user guide
    says so and recommends device encryption where Windows offers it."""
    size = path.stat().st_size
    with path.open("r+b") as f:
        left = size
        while left > 0:
            chunk = min(left, 1 << 20)
            f.write(secrets.token_bytes(chunk))
            left -= chunk
        f.flush()
        os.fsync(f.fileno())
    path.unlink()


def _store(store: SecretStore, target: str, value: str, result: ImportResult) -> None:
    current = store.get(target)
    if current is None:
        store.set(target, value)
    elif current != value:
        result.warnings.append(f"credential_kept:{target}")


class _Upstream:
    """Read access to upstream's plain database."""

    def __init__(self, path: Path) -> None:
        if not path.exists():
            raise UpstreamImportError("the upstream database file doesn't exist")
        self.conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        self.tables = {
            r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }

    def rows(self, sql: str, *args: Any) -> list[tuple[Any, ...]]:
        return list(self.conn.execute(sql, args).fetchall())

    def close(self) -> None:
        self.conn.close()


def import_upstream(
    ini_path: Path,
    writer: DbSyncWriter,
    store: SecretStore,
    resolve_item: Callable[[str], RawResponse],
    table_maps: Mapping[str, TableMap],
    *,
    app_version: str,
    ident: Identity | None = None,
    upstream_db: Path | None = None,
) -> ImportResult:
    """Run the import. `upstream_db` overrides the INI's dbfile. `table_maps` maps a
    Tallyport table to the field map for one stored Plaid object of that table (the
    product modules' maps)."""
    ident = ident or identity()
    config = read_config(ini_path)
    if upstream_db is not None:
        config = replace(config, dbfile=upstream_db)
    result = ImportResult()
    env = _ENVIRONMENTS.get(config.environment)
    if env is None:
        result.warnings.append(f"environment_not_imported:{config.environment}")
    if config.dbfile is None:
        raise UpstreamImportError("the upstream INI names no database file")
    upstream = _Upstream(config.dbfile)
    try:
        resolved: list[tuple[UpstreamLogin, RawResponse, str]] = []
        for login in config.logins:
            resp = resolve_item(login.access_token)
            item = resp.data.get("item") or {}
            item_id = str(item.get("item_id") or "")
            if not item_id:
                raise UpstreamImportError(f"no item_id for the login {login.section}")
            resolved.append((login, resp, item_id))

        if config.client_id:
            _store(store, ident.cred_client_id, config.client_id.strip(), result)
        if config.secret and env is not None:
            _store(store, ident.cred_secret(env), config.secret.strip(), result)
        for login, _, item_id in resolved:
            _store(store, ident.cred_item(item_id), login.access_token, result)

        missing = [t for t in _IMPORTED if t not in table_maps]
        result.warnings += [f"no_field_map:{t}" for t in missing]
        run = writer.begin_run(IMPORT_TRIGGER, app_version)
        result.run_id = run
        for login, resp, item_id in resolved:
            update = _item_update(
                run, login, resp, item_id, env or "production", upstream, table_maps, result
            )
            # Accounts first, then upstream's filter, then the data: the writer never
            # writes rows of excluded accounts (F12).
            data = update.batches[0]
            accounts_only = NormalizedBatch(
                "import", data.raw, rows={"accounts": data.rows.pop("accounts", [])}
            )
            writer.commit_item(
                ItemUpdate(
                    run, item_id, "fresh", batches=[accounts_only], item_fields=update.item_fields
                )
            )
            _apply_filter(writer, login, item_id)
            writer.commit_item(ItemUpdate(run, item_id, "fresh", batches=[data]))
            result.item_ids.append(item_id)
        writer.finish_run(run, "ok", None)
        _unattributed(upstream, result)
    finally:
        upstream.close()
    result.leftovers = leftovers(ini_path, config)
    return result


def run_import_command(
    ini_path: Path,
    conn: Any,
    store: SecretStore,
    get_item: Callable[[str], RawResponse],
    table_maps: Mapping[str, TableMap],
    *,
    app_version: str,
    upstream_db: Path | None = None,
    delete_leftovers: bool = False,
    ident: Identity | None = None,
) -> ImportResult:
    """Entry point for the worker's `import-upstream` command (contract v3).

    `conn` is the app's open database, `get_item` the provider's get_item (injected:
    this module never imports provider code), `table_maps` the product modules'
    maps by table. With delete_leftovers (`--secure-delete`) every plain-text
    leftover is securely deleted after a successful import; one that can't be
    deleted is kept and reported as `not_deleted:<file name>`."""
    result = import_upstream(
        ini_path,
        DbSyncWriter(conn),
        store,
        get_item,
        table_maps,
        app_version=app_version,
        upstream_db=upstream_db,
        ident=ident,
    )
    if delete_leftovers:
        kept = []
        for path in result.leftovers:
            try:
                secure_delete(path)
            except OSError:
                kept.append(path)
                result.warnings.append(f"not_deleted:{path.name}")
        result.leftovers = kept
    return result


def _item_update(
    run: int,
    login: UpstreamLogin,
    resp: RawResponse,
    item_id: str,
    env: str,
    up: _Upstream,
    maps: Mapping[str, TableMap],
    result: ImportResult,
) -> ItemUpdate:
    item = resp.data.get("item") or {}
    status = (resp.data.get("status") or {}).get("transactions") or {}
    fields = {
        "provider": "direct",
        "plaid_env": env,
        "institution_id": item.get("institution_id"),
        "institution_name": item.get("institution_name") or login.section,
        "status": "active",
        "consent_expires_at": item.get("consent_expiration_time"),
        "last_successful_update": status.get("last_successful_update"),
        "last_failed_update": status.get("last_failed_update"),
        "plaid_json": resp.text,
        "plaid_api_version": resp.plaid_api_version,
    }
    rows: dict[str, list[Mapping[str, Any]]] = {}
    tombstones: dict[str, list[str]] = {}

    def add(table: str, obj: Any, context: dict[str, Any]) -> None:
        if table not in maps:
            return
        row = map_row(maps[table].fields, obj, context)
        row["plaid_json"] = exact_json(obj)
        row["plaid_api_version"] = PLAID_API_VERSION
        rows.setdefault(table, []).append(row)
        result.rows[table] = result.rows.get(table, 0) + 1

    # Accounts: the newest balance object of each account upstream saw for this Item.
    accounts: dict[str, Any] = {}
    balances = []
    if "balances" in up.tables:
        for date, account_id, updated, text in up.rows(
            "SELECT date, account_id, updated, plaid_json FROM balances WHERE item_id = ?"
            " ORDER BY date",
            item_id,
        ):
            obj = parse_exact(text)
            accounts[account_id] = obj
            balances.append((date, account_id, updated, obj))
    ids = set(accounts)
    for account_id, obj in accounts.items():
        add("accounts", obj, {"account_id": account_id, "item_id": item_id})
    for date, account_id, updated, obj in balances:
        add("balances", obj, {"account_id": account_id, "as_of_date": date, "fetched_at": updated})

    if "transactions" in up.tables and ids:
        q = ",".join("?" * len(ids))
        for tid, archived, text in up.rows(
            f"SELECT transaction_id, archived, plaid_json FROM transactions"  # noqa: S608
            f" WHERE account_id IN ({q}) ORDER BY transaction_id",
            *sorted(ids),
        ):
            add("transactions", parse_exact(text), {})
            if archived:
                tombstones.setdefault("transactions", []).append(tid)
    if ids:
        q = ",".join("?" * len(ids))
        sec_ids: set[str] = set()
        if "holdings" in up.tables:
            for date, text in up.rows(
                f"SELECT date, plaid_json FROM holdings WHERE account_id IN ({q})",  # noqa: S608
                *sorted(ids),
            ):
                obj = parse_exact(text)
                sec_ids.add(str(obj.get("security_id")))
                add("investment_holdings", obj, {"as_of_date": date})
        if "investment_transactions" in up.tables:
            for text, archived, iid in up.rows(
                "SELECT plaid_json, archived, investment_transaction_id FROM"  # noqa: S608
                f" investment_transactions WHERE account_id IN ({q})",
                *sorted(ids),
            ):
                obj = parse_exact(text)
                if obj.get("security_id"):
                    sec_ids.add(str(obj["security_id"]))
                add("investment_transactions", obj, {})
                if archived:
                    tombstones.setdefault("investment_transactions", []).append(iid)
        if "securities" in up.tables and sec_ids:
            s = ",".join("?" * len(sec_ids))
            for (text,) in up.rows(
                f"SELECT plaid_json FROM securities WHERE security_id IN ({s})",  # noqa: S608
                *sorted(sec_ids),
            ):
                add("securities", parse_exact(text), {})
    batch = NormalizedBatch("import", [resp], rows=rows, tombstones=tombstones)
    return ItemUpdate(run, item_id, "fresh", batches=[batch], item_fields=fields)


def _unattributed(up: _Upstream, result: ImportResult) -> None:
    """Upstream transactions of accounts it never fetched balances for can't be tied
    to a bank login; the first sync fetches them again from Plaid."""
    if "transactions" not in up.tables:
        return
    known = "SELECT DISTINCT account_id FROM balances" if "balances" in up.tables else "SELECT NULL"
    n = up.rows(
        f"SELECT COUNT(*) FROM transactions WHERE account_id NOT IN ({known})"  # noqa: S608
    )[0][0]
    if n:
        result.warnings.append(f"unattributed_transactions:{n}")


def _apply_filter(writer: DbSyncWriter, login: UpstreamLogin, item_id: str) -> None:
    """Upstream stored only the listed accounts (by mask or account_id); the rest
    start excluded (F12), which the user can change in Connections."""
    if not login.accounts:
        return
    wanted = set(login.accounts)
    conn = writer.conn
    conn.execute("BEGIN IMMEDIATE")
    try:
        for account_id, key, mask in conn.execute(
            "SELECT account_id, account_key, mask FROM accounts WHERE item_id = ?", (item_id,)
        ).fetchall():
            if account_id not in wanted and (mask or "") not in wanted:
                conn.execute("UPDATE account_keys SET included = 0 WHERE account_key = ?", (key,))
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


__all__: Sequence[str] = (
    "ImportResult",
    "UpstreamConfig",
    "UpstreamImportError",
    "UpstreamLogin",
    "import_upstream",
    "leftovers",
    "read_config",
    "run_import_command",
    "secure_delete",
)
