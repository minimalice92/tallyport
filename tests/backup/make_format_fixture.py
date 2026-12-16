# SPDX-License-Identifier: Apache-2.0
"""Write the checked-in synthetic backup for the current format (rule 16).

    python -m tests.backup.make_format_fixture

Run it once when BACKUP_FORMAT_VERSION goes up, commit the new file, and never
regenerate an older one: those files stand for backups users already have. Only
the fixture database, fake tokens and a synthetic passphrase go in.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from tallyport.contracts.services import BACKUP_FORMAT_VERSION
from tests.backup.helpers import FIXTURE_TIME, Clock, make_db, make_service, make_store

DATA = Path(__file__).parent / "data"


def fixture_path(version: int) -> Path:
    return DATA / f"format-{version}.zip"


def main() -> int:
    dest = fixture_path(BACKUP_FORMAT_VERSION)
    if dest.exists():
        print(f"{dest.name} exists; older format fixtures are never regenerated")
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = make_db(root / "data" / "fixture.db")
        service = make_service(
            make_store(), db, app_version="format-fixture", clock=Clock(FIXTURE_TIME)
        )
        info = service.back_up(root / "out")
        DATA.mkdir(exist_ok=True)
        info.path.replace(dest)
    print(f"wrote {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
