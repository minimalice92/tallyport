# SPDX-License-Identifier: Apache-2.0
"""Export to CSV (F10): pick a view, an optional date range and a file; lane F's
exporter writes it through a read-only reader opened just for the export (views
only, never a base table)."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from tallyport.contracts.services import Reader
from tallyport.contracts.settings import SettingsStore
from tallyport.ui.errors import UserMessage
from tallyport.ui.glossary import t, t_or

log = logging.getLogger(__name__)
DEFAULT_VIEW = "v_transactions"


def view_label(view: str) -> str:
    return t_or(f"view.{view}", "view.unknown", name=view)


def view_choices(views: list[str]) -> list[tuple[str, str]]:
    """(view, friendly name), public v_* views only, sorted by name; transactions first."""
    out = sorted(((v, view_label(v)) for v in views if v.startswith("v_")), key=lambda x: x[1])
    out.sort(key=lambda x: x[0] != DEFAULT_VIEW)
    return out


def suggested_name(view: str, start: dt.date | None, end: dt.date | None) -> str:
    """Same naming as lane F's exporter: transactions-2026-01-01_to_2026-06-30.csv."""
    parts = [view.removeprefix("v_")]
    if start or end:
        a = start.isoformat() if start else "start"  # glossary: ok
        b = end.isoformat() if end else "now"  # glossary: ok
        parts.append(f"{a}_to_{b}")
    return "-".join(parts) + ".csv"


def default_range(settings: SettingsStore, today: dt.date) -> tuple[dt.date, dt.date]:
    try:
        days = int(settings.get("export.default_range_days"))
    except Exception:
        days = 365
    return today - dt.timedelta(days=days), today


def default_folder(settings: SettingsStore, home: Path | None = None) -> Path:
    try:
        folder = str(settings.get("export.folder") or "")
    except Exception:
        folder = ""
    return Path(folder) if folder else (home or Path.home()) / "Documents"  # glossary: ok


@dataclass
class ExportRequest:
    view: str
    start: dt.date | None
    end: dt.date | None
    dest: Path

    def problems(self) -> list[str]:
        out = []
        if self.start and self.end and self.start > self.end:
            out.append(t("export.bad_range"))
        if not str(self.dest).strip() or self.dest.name in ("", "."):
            out.append(t("export.need_file"))
        return out


class Exporter:
    """Opens the reader, exports, closes it. The exporter class comes from lane F."""

    def __init__(self, open_reader: Callable[[], Reader], exporter: Callable[[Reader], object]):
        self.open_reader = open_reader
        self.exporter = exporter

    def views(self) -> list[str]:
        reader = self.open_reader()
        try:
            return reader.views()
        finally:
            reader.close()

    def run(self, req: ExportRequest) -> UserMessage:
        problems = req.problems()
        if problems:
            return UserMessage(problems[0], "", is_error=False)
        try:
            reader = self.open_reader()
        except Exception as ex:
            log.error("could not open the data for export: %s", type(ex).__name__)
            return UserMessage(t("export.no_data"), "", f"EXPORT_{type(ex).__name__}")
        try:
            rows = self.exporter(reader).export_csv(  # type: ignore[attr-defined]
                req.view, req.start, req.end, req.dest
            )
        except Exception as ex:
            log.error("export failed: %s", type(ex).__name__)
            return UserMessage(t("export.failed"), "", f"EXPORT_{type(ex).__name__}")
        finally:
            reader.close()
        return UserMessage(
            t("export.done", rows=rows, view=view_label(req.view), path=str(req.dest)),
            "",
            is_error=False,
        )
