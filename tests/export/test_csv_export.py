# SPDX-License-Identifier: Apache-2.0
"""CSV export of views against the fixture database (F10, rule 11)."""

from __future__ import annotations

import csv
import datetime as dt
import re
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from tallyport.contracts.services import Exporter
from tallyport.export import CsvExporter, UnknownView, suggested_name
from tallyport.export.csv_export import cell, date_filter
from tallyport.testing import fixture_db

DECIMAL = re.compile(r"-?\d+(\.\d+)?")


class FixtureReader:
    """Just enough of contracts.services.Reader over the plain fixture database
    (lane A's SqlReader takes its place at integration)."""

    def __init__(self) -> None:
        self.conn = fixture_db.build(transactions=300)
        self.queries: list[str] = []

    def query(
        self,
        sql: str,
        params: Sequence[Any] | Mapping[str, Any] = (),
        *,
        timeout_s: float = 2.0,
        max_rows: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        self.queries.append(sql)
        cur = self.conn.execute(sql, params)
        names = [d[0] for d in cur.description]
        return iter([dict(zip(names, r, strict=True)) for r in cur.fetchall()])

    def views(self) -> list[str]:
        return [
            r[0]
            for r in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='view' AND name LIKE 'v\\_%' ESCAPE '\\'"
            )
        ]

    def describe(self, name: str) -> list[dict[str, Any]]:
        cur = self.conn.execute(
            "SELECT object, column_name, kind FROM catalog WHERE object = ?"
            " ORDER BY column_name <> '', rowid",
            (name,),
        )
        return [{"object": o, "column_name": c, "kind": k} for o, c, k in cur.fetchall()]

    def data_as_of(self) -> dt.datetime | None:
        return None

    def close(self) -> None:
        self.conn.close()

    def count(self, sql: str, params: Sequence[Any] = ()) -> int:
        return int(self.conn.execute(sql, params).fetchone()[0])


@pytest.fixture(scope="module")
def reader() -> Iterator[FixtureReader]:
    r = FixtureReader()
    yield r
    r.close()


def read_csv(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f))


def test_implements_contract(reader: FixtureReader) -> None:
    assert isinstance(CsvExporter(reader), Exporter)


def test_whole_view_with_exact_amounts(reader: FixtureReader, tmp_path: Path) -> None:
    dest = tmp_path / "out" / "tx.csv"
    n = CsvExporter(reader).export_csv("v_transactions", None, None, dest)
    assert n == reader.count("SELECT COUNT(*) FROM v_transactions") > 0
    raw = dest.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # BOM for Excel
    assert b"\r\n" in raw
    rows = read_csv(dest)
    header, body = rows[0], rows[1:]
    assert len(body) == n
    cols = [r[1] for r in reader.conn.execute("PRAGMA table_info(v_transactions)")]
    assert header == cols
    amount, minor, exp = (
        header.index("amount"),
        header.index("amount_minor"),
        header.index("currency_exponent"),
    )
    expected = {
        r[0]: r[1] for r in reader.conn.execute("SELECT transaction_id, amount FROM v_transactions")
    }
    for row in body:
        assert DECIMAL.fullmatch(row[amount])
        assert row[amount] == expected[row[0]]
        digits = row[amount].replace("-", "").replace(".", "").lstrip("0") or "0"
        assert digits == str(abs(int(row[minor]))) or int(row[minor]) == 0
        assert row[amount].count(".") == (1 if int(row[exp]) else 0)
    assert {r[header.index("currency")] for r in body} >= {"USD", "CAD"}
    assert [p.name for p in dest.parent.iterdir()] == ["tx.csv"]  # no temp file left


def test_date_range(reader: FixtureReader, tmp_path: Path) -> None:
    start, end = dt.date(2026, 10, 1), dt.date(2026, 10, 31)
    dest = tmp_path / "oct.csv"
    n = CsvExporter(reader).export_csv("v_transactions", start, end, dest)
    assert n == reader.count(
        "SELECT COUNT(*) FROM v_transactions WHERE date BETWEEN ? AND ?",
        ("2026-10-01", "2026-10-31"),
    )
    assert n > 0
    rows = read_csv(dest)
    di = rows[0].index("date")
    dates = [r[di] for r in rows[1:]]
    assert all("2026-10-01" <= d <= "2026-10-31" for d in dates)
    assert dates == sorted(dates)


def test_open_ended_ranges(reader: FixtureReader, tmp_path: Path) -> None:
    exporter = CsvExporter(reader)
    after = exporter.export_csv("v_transactions", dt.date(2026, 11, 1), None, tmp_path / "a.csv")
    before = exporter.export_csv("v_transactions", None, dt.date(2026, 10, 31), tmp_path / "b.csv")
    assert after + before == reader.count("SELECT COUNT(*) FROM v_transactions")


def test_month_view_range(reader: FixtureReader, tmp_path: Path) -> None:
    dest = tmp_path / "m.csv"
    n = CsvExporter(reader).export_csv(
        "v_monthly_by_category", dt.date(2026, 11, 15), dt.date(2026, 11, 20), dest
    )
    rows = read_csv(dest)
    assert n == len(rows) - 1 > 0
    assert {r[rows[0].index("month")] for r in rows[1:]} == {"2026-11"}


def test_view_without_dates_exports_whole(reader: FixtureReader, tmp_path: Path) -> None:
    n = CsvExporter(reader).export_csv(
        "v_accounts", dt.date(2026, 1, 1), dt.date(2026, 1, 2), tmp_path / "acc.csv"
    )
    assert n == reader.count("SELECT COUNT(*) FROM v_accounts")


def test_empty_range_writes_header(reader: FixtureReader, tmp_path: Path) -> None:
    dest = tmp_path / "none.csv"
    n = CsvExporter(reader).export_csv("v_spending", dt.date(1999, 1, 1), dt.date(1999, 1, 2), dest)
    assert n == 0
    rows = read_csv(dest)
    assert rows == [[r[1] for r in reader.conn.execute("PRAGMA table_info(v_spending)")]]


@pytest.mark.parametrize(
    "view",
    ["transactions", "items", "v_nope", 'v_transactions"; DROP TABLE items; --', "V_ACCOUNTS"],
)
def test_only_views(reader: FixtureReader, tmp_path: Path, view: str) -> None:
    with pytest.raises(UnknownView):
        CsvExporter(reader).export_csv(view, None, None, tmp_path / "x.csv")
    assert not (tmp_path / "x.csv").exists()


def test_reversed_range(reader: FixtureReader, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="start date"):
        CsvExporter(reader).export_csv(
            "v_transactions", dt.date(2026, 2, 1), dt.date(2026, 1, 1), tmp_path / "x.csv"
        )


def test_failed_query_leaves_no_file(reader: FixtureReader, tmp_path: Path) -> None:
    class Failing(FixtureReader):
        def __init__(self, inner: FixtureReader) -> None:
            self.conn = inner.conn
            self.queries = []

        def query(self, *a: Any, **k: Any) -> Iterator[dict[str, Any]]:
            raise TimeoutError("slow")

    dest = tmp_path / "x.csv"
    with pytest.raises(TimeoutError):
        CsvExporter(Failing(reader)).export_csv("v_transactions", None, None, dest)
    assert list(tmp_path.iterdir()) == []


def test_existing_part_name_is_untouched(reader: FixtureReader, tmp_path: Path) -> None:
    unrelated = tmp_path / "x.csv.part"
    unrelated.write_text("someone else's file")
    CsvExporter(reader).export_csv("v_accounts", None, None, tmp_path / "x.csv")
    assert unrelated.read_text() == "someone else's file"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x.csv", "x.csv.part"]


def test_write_failure_removes_part(
    reader: FixtureReader, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tallyport.export.csv_export as mod

    def boom(value: Any) -> str:
        raise RuntimeError("disk full")

    monkeypatch.setattr(mod, "cell", boom)
    with pytest.raises(RuntimeError):
        CsvExporter(reader).export_csv("v_accounts", None, None, tmp_path / "x.csv")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (None, ""),
        (-1234, "-1234"),
        (True, "1"),
        (b"\x01\xff", "01ff"),
        ("-12.34", "-12.34"),
        ("+5", "+5"),
        ("Coffee", "Coffee"),
        ('=HYPERLINK("http://x")', '\'=HYPERLINK("http://x")'),
        ("+1 555 0100", "'+1 555 0100"),
        ("-cmd|' /C calc'!A0", "'-cmd|' /C calc'!A0"),
        ("@SUM(A1)", "'@SUM(A1)"),
        ("\tx", "'\tx"),
    ],
)
def test_cell(value: Any, text: str) -> None:
    assert cell(value) == text


def test_date_filter_shapes() -> None:
    assert date_filter("date", None, None) == ("", [])
    assert date_filter("month", dt.date(2026, 3, 9), None) == ('"month" >= ?', ["2026-03"])
    assert date_filter("seen_at", None, dt.date(2026, 3, 9)) == (
        'substr("seen_at", 1, 10) <= ?',
        ["2026-03-09"],
    )


def test_suggested_name() -> None:
    assert suggested_name("v_transactions", None, None) == "transactions.csv"
    assert (
        suggested_name("v_spending", dt.date(2026, 1, 1), None) == "spending-2026-01-01_to_now.csv"
    )
    assert (
        suggested_name("v_spending", None, dt.date(2026, 2, 1))
        == "spending-start_to_2026-02-01.csv"
    )
