# SPDX-License-Identifier: Apache-2.0
"""packaging/ is a folder of build scripts, not a package (its name would shadow the
PyPI `packaging` library), so the tests import its modules from the folder itself."""

from __future__ import annotations

import sys
from pathlib import Path

PACKAGING_DIR = Path(__file__).resolve().parents[2] / "packaging"
if str(PACKAGING_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGING_DIR))
