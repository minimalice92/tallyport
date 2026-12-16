<!-- SPDX-License-Identifier: Apache-2.0 -->
<p align="center"><img src="../assets/icons/tallyport.svg" alt="Tallyport logo" width="64" height="64"></p>

<h1 align="center">Adding a product</h1>

For contributors. Every Plaid product Tallyport syncs (transactions, liabilities, investments, recurring) is one **product module**: a class implementing `ProductModule` in `src/tallyport/contracts/products.py`, registered in one list in `src/tallyport/products/__init__.py`. The sync loop, progress bar, error handling, Connections tab and catalog talk only to that interface. A new product is a new module plus its migration, catalog entries, recorded fixtures and tests; **nothing in the core changes** (CLAUDE.md rule 23). If you find yourself adding `if product == ...` to the sync engine, stop: the interface is missing something, and that is a contract change for the coordinator.

The same seams cover smaller changes:

| Change | Path |
| --- | --- |
| A new Plaid product | A new module (this guide) |
| A new column from a field Plaid already sends | One field-map line, a migration adding the column and its catalog entry, then `rebuild` |
| A new app feature | Behind a flag in Options → Advanced → Features in preview, off by default, for one release |
| A new setting | One entry in the settings registry (`contracts/settings.py`) with type, default and description |
| A view needs different columns | A new view (`v_name_v2`) next to the old one; never change a view's columns in place |

## Before you start

- **Read-only only.** Tallyport requests only read products (rule 6). Nothing that moves money, ever.
- **Consent is fixed at link time.** Every bank connection is linked with `products: ["transactions"]` and `additional_consented_products: ["liabilities", "investments"]` (rule 7). A product outside that consent can't be called on existing connections without a fresh link, which costs Trial connections. Adding one to the Link request is a decision for the project owner, not a code change.
- **Sandbox only.** Record fixtures from Plaid Sandbox. Never from a real bank.
- **Check the plan's Implementation notes** for the product's endpoints, limits and error codes before writing code; if a note is wrong, fix it in the same change.

## What you add

| Piece | Where | Owner |
| --- | --- | --- |
| Provider method (`get_<product>`) and its contract test | `contracts/provider.py`, `providers/direct.py`, `testing/fakes.py`, `tests/contracts/` | Contract change: ask the coordinator |
| Tables, indexes, views and catalog entries | A new migration in `storage/migrations/` | Coordinator (every migration) |
| The module | `src/tallyport/products/<product>.py` | Sync lane |
| Registration | `build_registry()` in `products/__init__.py` | Sync lane |
| Recorded Sandbox responses | `tests/fixtures/recorded/` | Sync lane |
| Known response fields for drift detection | `products/known_fields.py`, regenerated with `python -m tests.products.regen_known_fields` | Sync lane |
| Tests | `tests/products/` | Sync lane |
| `product.<name>` and `step.<name>` labels | `ui/glossary.py` | GUI lane |
| Docs | `docs/schema.md` (regenerate), `CHANGELOG.md`, the user guide if users see it | Docs |

## The interface

```python
class ProductModule(Protocol):
    name: str  # "transactions", "liabilities", ...
    phase: Phase  # FRESH (commits first) or DETAIL
    status_label: str  # glossary key, e.g. "product.liabilities"
    default_weight_ms: int  # progress estimate before any history exists
    tables: Sequence[TableMap]  # the tables it fills, as field maps
    errors: Mapping[str, ErrorAction]  # additions to the shared ERROR_TABLE

    def due(self, item: ItemContext, ctx: DueContext) -> bool: ...
    def fetch(self, provider, item, should_cancel, on_page) -> list[RawResponse]: ...
    def normalize(self, item: ItemContext, raw: list[RawResponse]) -> NormalizedBatch: ...
```

- **`due`** decides whether this run calls the product (the plan's due-schedule). Respect `item.product_state`: `NOT_APPLICABLE` means stop calling; `NOT_ENABLED` only on Sync now. `products.base.state_allows` does both.
- **`fetch`** makes Plaid calls through the provider and nothing else: no database, no parsing, no retries (the engine retries transient errors by `error_code`). Call `on_page(pages_done, has_more)` after each page so the progress bar moves, and check `should_cancel()` between pages.
- **`normalize`** turns the raw responses into rows through the field maps. It must be a pure function of its input: `rebuild` re-runs the same maps over stored `plaid_json` years later. Drop rows for `item.excluded_account_ids`.
- **`errors`** adds product-specific codes, for example `NO_<PRODUCT>_ACCOUNTS: ErrorAction.NOT_APPLICABLE`. Everything is keyed by `error_code`, never HTTP status (rule 18). An unknown code is a `BUG`: logged with its request ID, never swallowed.

## Field maps

Each normalized column is one line: column, JSON path into the row's own object, SQLite type, converter.

```python
FieldMap("statement_balance_minor", "$.last_statement_balance", "INTEGER", "decimal_to_minor")
```

Converters live in `tallyport.storage.fieldmaps.CONVERTERS`: `identity`, `text`, `decimal_text`, `decimal_to_minor`, `currency`, `currency_exponent`, `bool_to_int`, `json`, `json_list`, `upper` and a few more. A product may register its own with `products.base.register(name, fn)`.

Money rules (rule 11): amounts go through `decimal_to_minor`, which parses the exact decimal text and rounds half-to-even to the currency's minor unit (never `round(x * 100)`, never a float). Every amount column has `currency` and `currency_exponent` on the same row. Rates are exact decimal text (`decimal_text`), never integers. Every row also keeps `plaid_json` (the object as exact JSON) and `plaid_api_version`; `products.base.map_object` adds both.

Values that don't come from the object itself (the snapshot date, the account's currency) are **context columns**: listed in `table_map(..., context=...)`, stored on the row, and handed back to the converters by `rebuild`.

## Template module

Copy this to `src/tallyport/products/<product>.py` and replace `example` throughout. It follows the shape of the liabilities module: one call per run, once a day and on Sync now, one snapshot per account per day.

```python
# SPDX-License-Identifier: Apache-2.0
"""Example product through /example/get (phase 2).

Due on the first run each day and on Sync now. One snapshot per account per local
day. A bank with no eligible accounts answers NO_EXAMPLE_ACCOUNTS: not applicable,
stop calling until accounts change.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any, Final

from tallyport.contracts.products import (
    DueContext,
    ErrorAction,
    FieldMap,
    ItemContext,
    NormalizedBatch,
    Phase,
    TableMap,
)
from tallyport.contracts.provider import ConnectionProvider, RawResponse
from tallyport.products.base import (
    Clock,
    base_ctx,
    build_rows,
    first_run_today,
    local_now,
    resolve_currency,
    state_allows,
    table_map,
    unknown_fields,
)

# Stored on each row but not read from the row's own object; rebuild reads them back.
_CONTEXT: Final = ("as_of_date", "currency", "currency_exponent")

EXAMPLE_TABLE = table_map(
    table="example_snapshots",  # created, with catalog entries, by its migration
    rows_path="$.examples[*]",  # where the rows live in the response
    key=("account_id",),  # plus as_of_date from the context
    fields=(
        FieldMap("account_id", "$.account_id", "TEXT", "text", required=True),
        FieldMap("balance_minor", "$.balance", "INTEGER", "decimal_to_minor"),
        FieldMap("rate_percent", "$.rate", "TEXT", "decimal_text"),
        FieldMap("due_date", "$.due_date", "TEXT", "text"),
    ),
    context=_CONTEXT,
)


def _ctx_for(
    base: Mapping[str, Any], accounts: Mapping[str, Mapping[str, Any]], obj: Mapping[str, Any]
) -> Mapping[str, Any]:
    """Context for one row: the snapshot fields plus its account's currency."""
    balances = (accounts.get(str(obj.get("account_id"))) or {}).get("balances") or {}
    return dict(base) | resolve_currency(
        balances.get("iso_currency_code"), balances.get("unofficial_currency_code")
    )


class ExampleModule:
    name = "example"
    phase = Phase.DETAIL
    status_label = "product.example"  # add to ui/glossary.py
    default_weight_ms = 1000
    tables: Sequence[TableMap] = (EXAMPLE_TABLE,)
    errors: Mapping[str, ErrorAction] = {"NO_EXAMPLE_ACCOUNTS": ErrorAction.NOT_APPLICABLE}

    def __init__(self, clock: Clock = local_now) -> None:
        self._clock = clock

    def due(self, item: ItemContext, ctx: DueContext) -> bool:
        return state_allows(item, ctx) and (ctx.sync_now or first_run_today(item, ctx))

    def fetch(
        self,
        provider: ConnectionProvider,
        item: ItemContext,
        should_cancel: Callable[[], bool],
        on_page: Callable[[int, bool], None],
    ) -> list[RawResponse]:
        resp = provider.get_example(item.access_token)  # new provider method: contract change
        on_page(1, False)
        return [resp]

    def normalize(self, item: ItemContext, raw: list[RawResponse]) -> NormalizedBatch:
        batch = NormalizedBatch(product=self.name, raw=list(raw))
        now = self._clock()
        rows: list[Mapping[str, Any]] = []
        for resp in raw:
            accounts = {str(a.get("account_id")): a for a in resp.data.get("accounts") or ()}
            ctx_for = partial(_ctx_for, base_ctx(item, resp, now), accounts)
            rows += build_rows(EXAMPLE_TABLE, resp, ctx_for, item.excluded_account_ids)
        batch.rows = {EXAMPLE_TABLE.table: rows}
        batch.unknown_fields = unknown_fields(raw)  # drift: paths only, never values
        return batch


__all__ = ["EXAMPLE_TABLE", "ExampleModule"]
```

Then add it to `build_registry()` in `products/__init__.py`, in phase order.

## The migration

The coordinator writes it; describe what you need. A migration module in `storage/migrations/` defines `VERSION`, `DESCRIPTION`, `statements()` and either a `SCHEMA` (the `Table` / `View` / `Col` declarations in `schema_dsl.py`, from which both the DDL and the catalog come) or plain SQL plus explicit `CATALOG` entries. For the template:

- Table `example_snapshots`, `STRICT`, with `account_id` (references `accounts`), `as_of_date`, the mapped columns, `currency`, `currency_exponent`, `plaid_json`, `plaid_api_version`, `added_run_id`, `changed_run_id`, and primary key `(account_id, as_of_date)`.
- A catalog entry for the table and every column: description, type, unit (`minor units` for money), sign convention, example value, and known values for enum columns. CI fails on any table, view or column without one.
- If consumers should see it, a new view (`v_example_latest`) that identifies accounts by `account_key`, gives exact decimal text next to each `*_minor` column, carries a `source` column, and never adds amounts across currencies.

Then run `python tools/schema_doc.py` to regenerate `docs/schema.md`.

## Tests

- **Recorded fixtures:** record the endpoint's responses from a Sandbox bank connection into `tests/fixtures/recorded/` (no tokens: `tests/test_repository.py` checks), and regenerate `known_fields.py`.
- **Module tests** in `tests/products/`: `due` across the schedule and product states; `normalize` on the recording, with exact minor units and currency; excluded accounts dropped; product error codes classified; unknown fields reported.
- **Rebuild round trip:** normalized rows rebuilt from their `plaid_json` come out identical.
- **Through the engine:** the fake provider (`tallyport.testing.fakes.FakeProvider`) replays the recording through a full sync: progress moves and reaches 100% only after commit, Cancel rolls back only the bank in flight, and the product appears in the catalog.
- **Live Sandbox** (`pytest -m sandbox`): the weekly drift job compares fresh responses against the recordings.

## Checklist

- [ ] The product is read-only and within the consent every bank connection already has (or the owner approved the Link change)
- [ ] Provider method and contract test agreed with the coordinator
- [ ] Migration with catalog entries for every table, view and column; `docs/schema.md` regenerated
- [ ] Module with field maps, due-schedule, error entries, progress weight; registered in `build_registry()`
- [ ] Amounts through `decimal_to_minor` with currency on the row; `plaid_json` and `plaid_api_version` on every row
- [ ] Recorded Sandbox fixtures; `known_fields.py` regenerated
- [ ] Tests above; coverage stays at or above 85%
- [ ] Glossary labels; behind a feature flag if users see something new
- [ ] `CHANGELOG.md` entry; user docs updated in the same change
- [ ] `ruff`, `mypy`, `pytest`, `tools/repo_checks.py all` and the license checks pass

## Adding a field Plaid already sends

Plaid's whole response is already in `plaid_json`, so a new column needs no new call:

1. Add one `FieldMap` line to the product's table map.
2. Ask the coordinator for a migration that adds the column (and, if consumers need it, a new or extended view) with its catalog entry.
3. After the migration, run the worker's `rebuild` command to fill the column for all history without calling Plaid. Rebuild writes a resync marker so change-feed consumers re-read.

Fields Plaid adds that nobody maps yet show up once in the Activity tab as "Plaid added new data fields" and in the `schema_drift` table (path and type only, never the value).
