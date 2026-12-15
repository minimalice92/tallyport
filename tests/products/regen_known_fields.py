# SPDX-License-Identifier: Apache-2.0
"""Regenerates products/known_fields.py from the recorded responses.

    PYTHONPATH=src python -m tests.products.regen_known_fields

Run after re-recording fixtures on purpose (a Plaid API or library upgrade, rule 12);
test_known_fields fails while the file is out of date.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from tallyport.products import fieldmap
from tallyport.products.fieldmap import field_paths
from tallyport.testing.fakes import RECORDED_ENDPOINTS

ROOT = Path(__file__).resolve().parents[2]
RECORDED = ROOT / "tests" / "fixtures" / "recorded"
TARGET = Path(fieldmap.__file__).with_name("known_fields.py")
SKIP = {"/sandbox/public_token/create", "/item/public_token/exchange", "/item/remove"}

HEADER = '''# SPDX-License-Identifier: Apache-2.0
"""Known response field paths per Plaid endpoint, for drift detection (F34).

GENERATED from tests/fixtures/recorded by `python -m tests.products.regen_known_fields`;
do not edit by hand. A path not listed here is reported once as an unknown field
(schema_drift: path only, never the value).
"""

from __future__ import annotations

from typing import Final

KNOWN_FIELDS: Final[dict[str, frozenset[str]]] = {
'''


def known() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for f in sorted(RECORDED.glob("*/*.json")):
        endpoint = RECORDED_ENDPOINTS[f.stem.split("_", 1)[1]]
        if endpoint in SKIP:
            continue
        data = json.loads(f.read_text(encoding="utf-8"), parse_float=Decimal)
        out.setdefault(endpoint, set()).update(field_paths(data))
    return out


def render() -> str:
    lines = [HEADER]
    for endpoint, paths in sorted(known().items()):
        lines.append(f'    "{endpoint}": frozenset(\n        {{\n')
        lines += [f'            "{p}",\n' for p in sorted(paths)]
        lines.append("        }\n    ),\n")
    lines.append("}\n")
    return "".join(lines)


if __name__ == "__main__":
    TARGET.write_text(render(), encoding="utf-8", newline="\n")
