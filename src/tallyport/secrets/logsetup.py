# SPDX-License-Identifier: Apache-2.0
"""File logging and crash hooks for every process (rules 4 and 19).

Call `setup_logging("worker")` (or "tray", "cli") as the first thing in `main`:

- Logs go to `%LOCALAPPDATA%\\<app-id>\\logs\\<process>.log`, rotated, UTF-8. The
  root logger gets this one handler and no other.
- Scrubbing happens twice: a log record factory formats and scrubs every record's
  message where it is made (so any handler sees only scrubbed text, and a message
  whose arguments don't fit becomes a notice, not an error), and the handler's
  formatter scrubs the final text again, traceback included.
- `logging.raiseExceptions` is off in every build: logging's own error report would
  print the raw record to stderr. A handler error writes a fixed notice to the log.
- Windowed builds have `sys.stdout` and `sys.stderr` = None. They are replaced by
  streams that write to the log (scrubbed), so a stray print or warning can't crash
  the process. A console build keeps its real streams untouched: MCP over stdio
  needs stdout for protocol messages only, and nothing here writes to it.
- `sys.excepthook`, `threading.excepthook` and `sys.unraisablehook` write any
  unhandled or unraisable exception to the log, scrubbed, never to a console.
- Python warnings are captured into the log.
"""

from __future__ import annotations

import io
import logging
import logging.handlers
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, Final, TextIO, cast

from tallyport import branding
from tallyport.secrets.scrubber import Scrubber, default_scrubber

LOG_MAX_BYTES: Final = 1_000_000
LOG_BACKUPS: Final = 5
LOG_FORMAT: Final = "%(asctime)s %(levelname)s %(process)d %(threadName)s %(name)s: %(message)s"
LEVELS: Final = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}
PROCESS_NAMES: Final = frozenset({"tray", "worker", "cli"})

log = logging.getLogger(__name__)


class ScrubbingFormatter(logging.Formatter):
    """Scrubs the whole formatted record: message, arguments, traceback and stack."""

    def __init__(self, scrubber: Scrubber, fmt: str = LOG_FORMAT) -> None:
        super().__init__(fmt)
        self.scrubber = scrubber

    def format(self, record: logging.LogRecord) -> str:
        return self.scrubber.scrub(super().format(record))

    def formatException(
        self,
        ei: tuple[type[BaseException], BaseException, TracebackType | None]
        | tuple[None, None, None],
    ) -> str:
        # Cached on the record as exc_text; scrub it there too, in case another
        # formatter ever reuses the cache.
        return self.scrubber.scrub(super().formatException(ei))


class ScrubbedFileHandler(logging.handlers.RotatingFileHandler):
    """Rotating file handler whose error path never prints the record. logging's
    default handleError writes the raw message and arguments to stderr; this one
    writes a fixed, argument-free notice to the log file itself."""

    def handleError(self, record: logging.LogRecord) -> None:
        try:
            if self.stream is not None:
                self.stream.write(
                    f"{record.levelname} logging error in {record.name} at "
                    f"{record.pathname}:{record.lineno}; the record was dropped\n"
                )
                self.flush()
        except Exception:  # noqa: S110 (nowhere left to report it)
            pass


def _scrubbing_record_factory(
    previous: Callable[..., logging.LogRecord], scrubber: Scrubber
) -> Callable[..., logging.LogRecord]:
    """Scrub every record where it is made, so any handler (ours, a library's, a test's)
    only ever sees scrubbed text. The message is formatted once here; a message whose
    arguments don't fit its format becomes a scrubbed notice instead of an error."""

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        try:
            text = record.getMessage()
        except Exception:
            text = f"[log message could not be formatted] {record.msg!s}"
        record.msg = scrubber.scrub(text)
        record.args = None
        return record

    return factory


def _unraisable_hook(logger: logging.Logger) -> Callable[[Any], None]:
    def hook(unraisable: Any) -> None:
        exc = unraisable.exc_value
        logger.error(
            "unraisable exception: %s",
            unraisable.err_msg or "Exception ignored",
            exc_info=(unraisable.exc_type, exc, unraisable.exc_traceback)
            if exc is not None
            else None,
        )

    return hook


class _LogStream(io.TextIOBase):
    """Stands in for a missing sys.stdout or sys.stderr in a windowed build."""

    def __init__(self, logger: logging.Logger, level: int) -> None:
        self._logger = logger
        self._level = level
        self._buffer = ""

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        self._buffer += s
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            if line.strip():
                self._logger.log(self._level, "%s", line)
        return len(s)

    def flush(self) -> None:
        if self._buffer.strip():
            self._logger.log(self._level, "%s", self._buffer)
        self._buffer = ""


@dataclass
class LoggingSetup:
    """What setup_logging changed, so tests (and a clean shutdown) can undo it."""

    path: Path
    handler: logging.Handler
    _saved: dict[str, Any] = field(default_factory=dict)

    def restore(self) -> None:
        root = logging.getLogger()
        root.removeHandler(self.handler)
        self.handler.close()
        for h in self._saved["handlers"]:
            root.addHandler(h)
        root.setLevel(self._saved["level"])
        sys.excepthook = self._saved["excepthook"]
        sys.unraisablehook = self._saved["unraisablehook"]
        logging.setLogRecordFactory(self._saved["record_factory"])
        threading.excepthook = self._saved["threading_excepthook"]
        sys.stdout = self._saved["stdout"]
        sys.stderr = self._saved["stderr"]
        logging.raiseExceptions = self._saved["raise_exceptions"]
        logging.captureWarnings(False)


def _crash_hook(
    logger: logging.Logger,
) -> Callable[[type[BaseException], BaseException, TracebackType | None], None]:
    def hook(exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            return
        logger.critical("unhandled exception", exc_info=(exc_type, exc, tb))
        for h in logging.getLogger().handlers:
            h.flush()

    return hook


def _thread_hook(logger: logging.Logger) -> Callable[[threading.ExceptHookArgs], None]:
    def hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_value is None or issubclass(args.exc_type, SystemExit):
            return
        name = args.thread.name if args.thread is not None else "?"
        logger.critical(
            "unhandled exception in thread %s",
            name,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    return hook


def setup_logging(
    process: str,
    *,
    level: str = "info",
    identity: branding.Identity | None = None,
    local_appdata: str | None = None,
    scrubber: Scrubber | None = None,
) -> LoggingSetup:
    """Configure file logging and crash hooks for this process. Returns the log path
    and a handle that can undo the setup."""
    if process not in PROCESS_NAMES:
        raise ValueError(f"unknown process name: {process!r}")
    ident = identity or branding.identity()
    scr = scrubber or default_scrubber()
    log_dir = ident.log_dir(local_appdata)
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"{process}.log"

    handler = ScrubbedFileHandler(
        path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
    )
    handler.setFormatter(ScrubbingFormatter(scr))

    root = logging.getLogger()
    saved: dict[str, Any] = {
        "handlers": list(root.handlers),
        "level": root.level,
        "excepthook": sys.excepthook,
        "unraisablehook": sys.unraisablehook,
        "record_factory": logging.getLogRecordFactory(),
        "threading_excepthook": threading.excepthook,
        "stdout": sys.stdout,
        "stderr": sys.stderr,
        "raise_exceptions": logging.raiseExceptions,
    }
    # Only our scrubbed handler: an inherited stream handler would bypass the scrubber.
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(handler)
    root.setLevel(LEVELS.get(level, logging.INFO))
    logging.setLogRecordFactory(_scrubbing_record_factory(saved["record_factory"], scr))
    # Never let logging report its own errors on stderr: that report carries the raw
    # message and arguments. Errors go to the log as a notice (ScrubbedFileHandler).
    logging.raiseExceptions = False

    crash = logging.getLogger("crash")
    sys.excepthook = _crash_hook(crash)
    threading.excepthook = _thread_hook(crash)
    sys.unraisablehook = _unraisable_hook(crash)

    if sys.stdout is None:
        sys.stdout = _stream(logging.getLogger("stdout"), logging.INFO)
    if sys.stderr is None:
        sys.stderr = _stream(logging.getLogger("stderr"), logging.WARNING)
    logging.captureWarnings(True)
    log.info("logging started for %s", process)
    return LoggingSetup(path, handler, saved)


def _stream(logger: logging.Logger, level: int) -> TextIO:
    return cast(TextIO, _LogStream(logger, level))
