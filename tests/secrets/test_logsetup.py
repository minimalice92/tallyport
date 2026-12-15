# SPDX-License-Identifier: Apache-2.0
"""File logging and crash hooks (rules 4 and 19). Uses a temporary AppData folder."""

from __future__ import annotations

import logging
import sys
import threading
import warnings
from collections.abc import Iterator
from pathlib import Path

import pytest

from tallyport.branding import Identity
from tallyport.secrets.logsetup import LoggingSetup, setup_logging
from tallyport.secrets.scrubber import Scrubber

IDENT = Identity(app_id="logtest", display_name="Log Test")
TOKEN = "access-sandbox-0a1b2c3d-0000-4000-8000-123456789abc"


@pytest.fixture
def started(tmp_path: Path) -> Iterator[LoggingSetup]:
    setup = setup_logging("worker", identity=IDENT, local_appdata=str(tmp_path), level="debug")
    try:
        yield setup
    finally:
        setup.restore()


def _read(setup: LoggingSetup) -> str:
    setup.handler.flush()
    return setup.path.read_text(encoding="utf-8")


def test_log_file_lives_in_the_app_log_folder(started: LoggingSetup, tmp_path: Path) -> None:
    assert started.path == tmp_path / "logtest" / "logs" / "worker.log"
    assert "logging started for worker" in _read(started)


def test_only_the_scrubbed_handler_is_installed(started: LoggingSetup) -> None:
    # pytest adds its own capture handlers around each test; nothing else may be there.
    ours = [h for h in logging.getLogger().handlers if not type(h).__module__.startswith("_pytest")]
    assert ours == [started.handler]


def test_messages_arguments_and_tracebacks_are_scrubbed(started: LoggingSetup) -> None:
    log = logging.getLogger("lane_b.test")
    log.info("exchanged %s", TOKEN)
    log.info({"secret": "test-secret-not-real"})
    try:
        raise RuntimeError(f"bad token {TOKEN}")
    except RuntimeError:
        log.exception("failed with secret=test-secret-not-real")
    text = _read(started)
    assert "0a1b2c3d-0000" not in text
    assert "test-secret-not-real" not in text
    assert "RuntimeError" in text  # the traceback itself is kept


def test_registered_values_are_scrubbed(tmp_path: Path) -> None:
    scr = Scrubber()
    setup = setup_logging("tray", identity=IDENT, local_appdata=str(tmp_path), scrubber=scr)
    try:
        scr.register("a passphrase that is not real")
        logging.getLogger("x").warning("user typed a passphrase that is not real")
        assert "not real" not in _read(setup)
    finally:
        setup.restore()


def test_unhandled_exception_goes_to_the_log(started: LoggingSetup) -> None:
    try:
        raise ValueError(f"boom {TOKEN}")
    except ValueError as ex:
        sys.excepthook(type(ex), ex, ex.__traceback__)
    text = _read(started)
    assert "CRITICAL" in text
    assert "unhandled exception" in text
    assert "ValueError: boom access-sandbox-[redacted]" in text


def test_keyboard_interrupt_is_not_a_crash(started: LoggingSetup) -> None:
    ex = KeyboardInterrupt()
    sys.excepthook(KeyboardInterrupt, ex, None)
    assert "CRITICAL" not in _read(started)


def test_unhandled_exception_in_a_thread_goes_to_the_log(started: LoggingSetup) -> None:
    def fail() -> None:
        raise OSError(f"thread failed with {TOKEN}")

    t = threading.Thread(target=fail, name="bank-1")
    t.start()
    t.join()
    text = _read(started)
    assert "unhandled exception in thread bank-1" in text
    assert "0a1b2c3d-0000" not in text


def test_thread_system_exit_is_ignored(started: LoggingSetup) -> None:
    def leave() -> None:
        raise SystemExit(0)

    t = threading.Thread(target=leave)
    t.start()
    t.join()
    assert "CRITICAL" not in _read(started)


def test_warnings_are_captured(started: LoggingSetup) -> None:
    warnings.warn(f"careful with {TOKEN}", UserWarning, stacklevel=1)
    text = _read(started)
    assert "careful with access-sandbox-[redacted]" in text


def test_windowed_build_gets_log_streams(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    setup = setup_logging("worker", identity=IDENT, local_appdata=str(tmp_path))
    try:
        assert sys.stdout is not None and sys.stderr is not None
        print("printed", TOKEN)
        print("partial line", end="")
        sys.stdout.flush()
        sys.stderr.write("to stderr\n")
        assert sys.stdout.writable()
        text = _read(setup)
        assert "printed access-sandbox-[redacted]" in text
        assert "partial line" in text
        assert "WARNING" in text and "to stderr" in text
    finally:
        setup.restore()
    assert sys.stdout is None and sys.stderr is None


def test_console_build_keeps_its_streams(started: LoggingSetup) -> None:
    assert sys.stdout is started._saved["stdout"]
    assert sys.stderr is started._saved["stderr"]


def test_restore_puts_everything_back(tmp_path: Path) -> None:
    before = (list(logging.getLogger().handlers), sys.excepthook, threading.excepthook)
    setup = setup_logging("cli", identity=IDENT, local_appdata=str(tmp_path))
    setup.restore()
    after = (list(logging.getLogger().handlers), sys.excepthook, threading.excepthook)
    assert before == after


def test_unknown_process_name_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        setup_logging("nope", identity=IDENT, local_appdata=str(tmp_path))


# --- R2 findings ------------------------------------------------------------------------


@pytest.mark.parametrize("process", ["cli", "worker"])
def test_formatting_error_never_reaches_stderr(
    tmp_path: Path, process: str, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = setup_logging(process, identity=IDENT, local_appdata=str(tmp_path))
    try:
        logging.getLogger("x").info("exchanged %d", TOKEN)  # wrong format for the argument
        logging.getLogger("x").info("two %s %s", TOKEN)  # too few arguments
        text = _read(setup)
    finally:
        setup.restore()
    err = capsys.readouterr()
    assert err.err == "" and err.out == ""
    assert "0a1b2c3d-0000" not in text
    assert "log message could not be formatted" in text


def test_handler_error_writes_a_notice_not_the_record(started: LoggingSetup) -> None:
    record = logging.LogRecord("x", logging.INFO, "p.py", 7, "secret %s", (TOKEN,), None)
    started.handler.handleError(record)
    text = _read(started)
    assert "logging error in x at p.py:7" in text
    assert "0a1b2c3d-0000" not in text


def test_records_are_scrubbed_for_every_handler(started: LoggingSetup) -> None:
    seen: list[logging.LogRecord] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record)

    extra = Collect()
    logging.getLogger().addHandler(extra)
    try:
        logging.getLogger("lane_b.extra").warning("token %s", TOKEN)
    finally:
        logging.getLogger().removeHandler(extra)
    assert seen and seen[0].args is None
    assert "0a1b2c3d-0000" not in seen[0].getMessage()


def test_unraisable_exceptions_go_to_the_log(started: LoggingSetup) -> None:
    class Leaky:
        def __del__(self) -> None:
            raise RuntimeError(f"cleanup failed with {TOKEN}")

    obj = Leaky()
    del obj
    import gc

    gc.collect()
    text = _read(started)
    assert "unraisable exception" in text
    assert "RuntimeError" in text and "0a1b2c3d-0000" not in text


def test_unraisable_hook_without_exception(started: LoggingSetup) -> None:
    from types import SimpleNamespace

    sys.unraisablehook(
        SimpleNamespace(  # type: ignore[arg-type]
            exc_type=None, exc_value=None, exc_traceback=None, err_msg=None, object=None
        )
    )
    assert "unraisable exception: Exception ignored" in _read(started)


def test_restore_puts_hooks_and_factory_back(tmp_path: Path) -> None:
    before = (sys.unraisablehook, logging.getLogRecordFactory(), logging.raiseExceptions)
    setup_logging("cli", identity=IDENT, local_appdata=str(tmp_path)).restore()
    assert (sys.unraisablehook, logging.getLogRecordFactory(), logging.raiseExceptions) == before
