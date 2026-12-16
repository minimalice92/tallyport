# SPDX-License-Identifier: Apache-2.0
"""Options tab model, settings export/import, secret forms (F15, F29, F31, F33)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, ClassVar

import pytest

from tallyport.contracts.platform import SecretUnavailable
from tallyport.contracts.services import BackupInfo
from tallyport.contracts.settings import BY_KEY, REGISTRY, Group
from tallyport.contracts.worker import ExitCode, WorkerStatus
from tallyport.testing.fakes import FakeScheduler
from tallyport.ui import options as o
from tallyport.ui import secretforms as sf
from tallyport.ui.glossary import TEXT
from tallyport.ui.workerclient import JobResult

from .conftest import MemorySettings


def test_every_option_has_words() -> None:
    for s in REGISTRY:
        if s.user_visible:
            assert s.glossary_key in TEXT and f"{s.glossary_key}.help" in TEXT, s.key
    for key, values in o.CHOICES.items():
        for v in values:
            assert o.choice_label(key, v)
    for g in o.GROUPS:
        assert o.group_title(g)
        assert all(s.group == g for s in o.visible_settings(g))
    assert "schedule.paused_until" not in [s.key for s in o.visible_settings(Group.SCHEDULE)]


def test_times() -> None:
    assert o.parse_times("6:00, 18:00 ; 06:00") == ["06:00", "18:00"]
    assert o.parse_times("25:00") is None
    assert o.parse_times("") is None
    assert o.parse_times(",".join(f"{h}:01" for h in range(24)) + ",0:02") is None
    assert o.format_times(["00:00", "12:00"]) == "00:00, 12:00"
    sched = o.to_schedule(["06:30"], True, False)
    assert sched.times == [dt.time(6, 30)] and not sched.on_wake


def test_validate() -> None:
    assert o.validate("backup.keep", 5) is None
    assert o.validate("backup.keep", 0) is not None
    assert o.validate("backup.keep", True) is not None
    assert o.validate("backup.schedule", "hourly") is not None
    assert o.validate("schedule.times", ["6:00"]) is not None
    assert o.validate("schedule.times", []) is not None
    assert o.validate("schedule.times", ["06:00"]) is None
    assert o.validate("startup.close_to_tray", "yes") is not None


def test_pending_apply_revert_and_effects() -> None:
    s = MemorySettings()
    m = o.OptionsModel(s)
    assert not m.dirty
    m.set("startup.with_windows", False)
    m.set("schedule.at_logon", False)
    m.set("notify.errors", True)  # same as stored: not pending
    assert m.dirty and m.value("startup.with_windows") is False
    assert s.get("startup.with_windows") is True  # nothing written before Apply
    m.revert()
    assert not m.dirty
    m.set("backup.keep", 0)
    res = m.apply()
    assert not res.ok and s.writes == []
    m.set("backup.keep", 3)
    m.set("startup.with_windows", False)
    m.set("advanced.log_level", "debug")
    m.set("schedule.times", ["07:00"])
    res = m.apply()
    assert res.ok and res.effects == {o.Effect.STARTUP, o.Effect.LOG_LEVEL, o.Effect.RESCHEDULE}
    assert s.get("backup.keep") == 3 and not m.dirty
    with pytest.raises(KeyError):
        m.set("nope", 1)


def test_restore_defaults_is_pending() -> None:
    s = MemorySettings({"notify.weekly_summary": True, "backup.keep": 3})
    m = o.OptionsModel(s)
    m.restore_defaults(Group.NOTIFICATIONS)
    assert m.pending == {"notify.weekly_summary": False}
    assert s.get("notify.weekly_summary") is True


class Startup:
    def __init__(self, fail: bool = False) -> None:
        self.on: bool | None = None
        self.fail = fail

    def enabled(self) -> bool:
        return bool(self.on)

    def set(self, enabled: bool) -> None:
        if self.fail:
            raise OSError("registry")
        self.on = enabled


class BadScheduler(FakeScheduler):
    def register(self, schedule: Any, worker_path: str) -> None:
        raise RuntimeError("schtasks")


def test_apply_effects() -> None:
    import logging

    s = MemorySettings({"schedule.times": ["05:00"], "startup.with_windows": False})
    sch, st = FakeScheduler(), Startup()
    level = logging.getLogger().level
    try:
        problems = o.apply_effects(set(o.Effect), s, scheduler=sch, worker_path="w.exe", startup=st)
    finally:
        logging.getLogger().setLevel(level)
    assert problems == [] and st.on is False
    assert sch.schedule is not None and sch.schedule.times == [dt.time(5)]
    assert sch.worker_path == "w.exe"
    problems = o.apply_effects(
        {o.Effect.RESCHEDULE, o.Effect.STARTUP},
        s,
        scheduler=BadScheduler(),
        worker_path="w.exe",
        startup=Startup(fail=True),
    )
    assert len(problems) == 2
    # From source there is no worker exe and no startup entry: nothing to do.
    assert (
        o.apply_effects(
            set(o.Effect) - {o.Effect.LOG_LEVEL}, s, scheduler=sch, worker_path="", startup=None
        )
        == []
    )


def test_export_import(tmp_path: Path) -> None:
    s = MemorySettings({"backup.keep": 7})
    path = tmp_path / "settings.json"
    o.export_settings(s, path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["format"] == "settings" and doc["values"]["backup.keep"] == 7
    assert "internal.client_user_id" not in doc["values"]  # not exported
    doc["values"]["backup.keep"] = 9
    doc["values"]["backup.schedule"] = "hourly"  # invalid: skipped
    doc["values"]["future.setting"] = 1  # unknown: left to the store
    doc["values"]["startup.with_windows"] = False
    path.write_text(json.dumps(doc), encoding="utf-8")
    t = MemorySettings()
    skipped, effects = o.import_settings(t, path)
    assert t.get("backup.keep") == 9 and t.get("backup.schedule") == "daily"
    assert "backup.schedule" in skipped and "future.setting" in skipped
    assert o.Effect.STARTUP in effects
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(o.ImportError_):
        o.import_settings(t, path)
    path.write_text(json.dumps({"format": "settings", "values": []}), encoding="utf-8")
    with pytest.raises(o.ImportError_):
        o.read_export(path)
    with pytest.raises(o.ImportError_):
        o.read_export(tmp_path / "missing.json")


def test_import_upstream_args_and_messages() -> None:
    assert o.import_args("a.ini", "b.db", secure_delete=True) == [
        "import-upstream",
        "--ini",
        "a.ini",
        "--db",
        "b.db",
        "--secure-delete",
    ]
    assert "--secure-delete" not in o.import_args("a", "b", secure_delete=False)

    def res(code: int, key: str | None) -> JobResult:
        return JobResult(
            "import-upstream", code, WorkerStatus("import-upstream", code, message_key=key)
        )

    left = o.import_message(res(ExitCode.OK, o.LEFTOVERS_KEY), "C:/p/a.ini", "C:/p/b.db")
    assert left is not None and "C:/p/a.ini, C:/p/b.db" in left.text and "delete" in left.text
    ok = o.import_message(res(ExitCode.OK, "worker.imported"), "a", "b")
    assert ok is not None and "imported" in ok.text
    failed = o.import_message(res(ExitCode.FAILED, "worker.import_failed"), "a", "b")
    assert failed is not None and failed.is_error
    assert o.import_message(res(ExitCode.OK, None), "a", "b") is None


# --- secret forms ---------------------------------------------------------------------------
class Keys:
    min_passphrase_length = 12

    def __init__(self, fail: bool = False) -> None:
        self.noted: list[str] = []
        self.saved: dict[str, Any] = {}
        self.fail = fail

    def note_typed_secret(self, value: str | None) -> None:
        self.noted.append(str(value))

    def has_plaid_keys(self, environment: str) -> bool:
        return "plaid" in self.saved

    def save_plaid_keys(self, environment: str, client_id: str, secret: str) -> None:
        if self.fail:
            raise SecretUnavailable("locked")
        self.saved["plaid"] = (environment, client_id, secret)

    def has_backup_passphrase(self) -> bool:
        return "pass" in self.saved

    def save_backup_passphrase(self, passphrase: str) -> None:
        if self.fail:
            raise OSError("cred")
        self.saved["pass"] = passphrase


def test_plaid_keys_form() -> None:
    k, s = Keys(), MemorySettings()
    assert sf.PlaidKeysForm(" ", "").save(k, s) is not None and "plaid" not in k.saved
    assert sf.PlaidKeysForm("id", "sec", "staging").problems()
    assert sf.PlaidKeysForm(" id ", " sec ", "production").save(k, s) is None
    assert k.saved["plaid"] == ("production", "id", "sec")
    assert "sec" in k.noted  # the scrubber learned it before it was stored
    assert s.get("plaid.environment") == "production"
    msg = sf.PlaidKeysForm("id", "sec").save(Keys(fail=True), None)
    assert msg is not None and msg.error_code == "KEYS_SAVE" and "sec" not in msg.body


def test_passphrase_form() -> None:
    k = Keys()
    short = sf.PassphraseForm("short", "short").save(k)
    assert short is not None and "12" in short.text and "short" in k.noted
    assert sf.PassphraseForm("long enough pass", "different one!").problems()
    assert sf.PassphraseForm("long enough pass", "long enough pass").save(k) is None
    assert k.saved["pass"] == "long enough pass"
    bad = sf.PassphraseForm("long enough pass", "long enough pass").save(Keys(fail=True))
    assert bad is not None and bad.error_code == "PASSPHRASE_SAVE"
    sf.typed(None, "x")  # no key service: nothing to note


class Newer(Exception):
    glossary_key = "backup.restore.newer_connections"

    def __init__(self, names: list[str]) -> None:
        super().__init__("newer")
        self.connections = names


class Busy(Exception):
    glossary_key = "backup.restore.busy"


class Backup:
    def __init__(self, fail: Exception | None = None, newer: list[str] | None = None) -> None:
        self.fail = fail
        self.newer = newer
        self.last_warnings: list[str] = []

    def restore(
        self, path: Path, passphrase: str, *, drop_newer_connections: bool = False
    ) -> BackupInfo:
        if self.fail is not None:
            raise self.fail
        if self.newer and not drop_newer_connections:
            raise Newer(self.newer)
        self.last_warnings = ["backup.restore.client_id_mismatch"]
        return BackupInfo(path, dt.datetime.now(dt.UTC), 1, 1, "0.0.0", 3)


def test_restore_form(tmp_path: Path) -> None:
    f = tmp_path / "b.bak"
    f.write_bytes(b"x")
    k = Keys()
    out = sf.RestoreForm(str(f), "secret words").restore(Backup(), k)
    assert out.message is None and out.info is not None and out.info.item_count == 3
    assert "Plaid keys" in out.warnings[0].text
    assert "secret words" in k.noted
    out = sf.RestoreForm(str(f), "x").restore(Backup(fail=ValueError("wrong")), k)
    assert out.message is not None and out.message.error_code == "RESTORE_ValueError"
    out = sf.RestoreForm(str(f), "x").restore(Backup(fail=Busy()), k)
    assert out.message is not None and "in use" in out.message.text
    out = sf.RestoreForm("", "").restore(Backup(), k)
    assert out.message is not None and not out.message.is_error
    out = sf.RestoreForm(str(f), "x").restore(None, k)
    assert out.message is not None and out.message.error_code == "NO_BACKUP"
    backup = Backup(newer=["Tartan", "Gym Bank"])
    out = sf.RestoreForm(str(f), "x").restore(backup, k)
    assert out.confirm is not None and "Tartan, Gym Bank" in out.confirm and out.info is None
    out = sf.RestoreForm(str(f), "x").restore(backup, k, drop_newer_connections=True)
    assert out.info is not None


def test_backup_error_words() -> None:
    class Missing(Exception):
        glossary_key = "backup.error.token_missing"
        connections: ClassVar[list[str]] = ["Tartan"]

    msg = sf.backup_error(Missing(), "backup.failed", "BACKUP")
    assert "Tartan" in msg.text and msg.error_code == "BACKUP_Missing"
    plain = sf.backup_error(OSError("disk"), "backup.failed", "BACKUP")
    assert "free space" in plain.text


def test_settings_cover_registry() -> None:
    assert set(BY_KEY) == {s.key for s in REGISTRY}


def test_startup_setting_follows_run_entry() -> None:
    s = MemorySettings({"startup.with_windows": True})
    st = Startup()
    st.on = False  # removed in Task Manager
    o.sync_startup_setting(s, st)
    assert s.get("startup.with_windows") is False
    st.on = True  # the installer wrote it
    o.sync_startup_setting(s, st)
    assert s.get("startup.with_windows") is True
    o.sync_startup_setting(s, None)  # running from source: nothing to follow

    class Broken(Startup):
        def enabled(self) -> bool:
            raise OSError("registry")

    o.sync_startup_setting(s, Broken())
    assert s.get("startup.with_windows") is True
