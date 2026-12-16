# SPDX-License-Identifier: Apache-2.0
"""Response field paths for drift detection (F34). Rows are built by the one
field-map evaluator, storage.fieldmaps; this only lists the paths a response has."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def field_paths(node: Any, prefix: str = "$") -> set[str]:
    """Every JSON path in a response, arrays as `[]` (schema_drift.field_path form)."""
    out = {prefix}
    if isinstance(node, Mapping):
        for k, v in node.items():
            out |= field_paths(v, f"{prefix}.{k}")
    elif isinstance(node, list):
        for v in node:
            out |= field_paths(v, f"{prefix}[]")
    return out


__all__ = ["field_paths"]
