# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import datetime as dt
from pathlib import Path

from tallyport.backup import is_due, run_if_due
from tests.backup.helpers import make_db, make_service, make_store

NOW = dt.datetime(2026, 12, 10, 6, 0, tzinfo=dt.UTC)


def test_is_due() -> None:
    assert is_due("daily", None, NOW)
    assert not is_due("off", None, NOW)
    assert not is_due("daily", NOW - dt.timedelta(hours=5), NOW)
    assert is_due("daily", NOW - dt.timedelta(hours=23, minutes=1), NOW)
    assert not is_due("weekly", NOW - dt.timedelta(days=3), NOW)
    assert is_due("weekly", NOW - dt.timedelta(days=7), NOW)
    assert is_due("garbled", NOW - dt.timedelta(days=1), NOW)  # treated as daily
    assert is_due("daily", NOW + dt.timedelta(days=2), NOW)  # clock went back


def test_run_if_due_backs_up_and_prunes(tmp_path: Path) -> None:
    service = make_service(make_store(), make_db(tmp_path / "d" / "live.db"))
    folder = tmp_path / "backups"
    for _ in range(3):
        service.back_up(folder)
    newest = service.list_backups(folder)[0].created_at
    assert run_if_due(service, folder, "daily", 2, newest + dt.timedelta(hours=1)) is None
    info = run_if_due(service, folder, "daily", 2, newest + dt.timedelta(days=1))
    assert info is not None
    assert len(service.list_backups(folder)) == 2
    assert run_if_due(service, folder, "off", 2, NOW) is None
    assert run_if_due(service, Path(""), "daily", 2, NOW) is None
