"""C5 regression tests: csv_importer must validate every row at the boundary.

Audit 2026-12-15, finding C5: the importer kept negatives/duplicates, accepted
41, stored unparseable dates ("13/13/2025") verbatim, silently guessed
day-first for US dates, and created a fresh schema whose CHECK constraints
diverged from existing DBs.

Policy under test (C5 fix):
  - dates: strict ISO YYYY-MM-DD only; ambiguous/unparseable rejected, never
    guessed;
  - every row validated via database.validate_draw (C4) before insert;
  - duplicates (within file or against DB) SKIPPED — the importer's existing
    intended behavior — with counts reported;
  - canonical schema via database.initialize_database for fresh DBs;
  - two-phase import: validate all rows, then insert valid rows in ONE
    transaction; rejected rows never touch the DB.

All tests use TEMP databases (monkeypatched csv_importer.DB_PATH) and the
C4b live-DB write guard — never the live DB.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import csv_importer
import database
import database_engine

pytestmark = pytest.mark.integration

HEADER = "Date,Numbers,Bonus,Powerball\n"


@pytest.fixture(autouse=True)
def _no_live_db_writes(live_db_write_guard):
    """C4b guard: no test in this module may open the live DB for write."""


@pytest.fixture
def tmp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "import_test.db"
    monkeypatch.setattr(csv_importer, "DB_PATH", str(db_path))
    return db_path


def _write_csv(tmp_path: Path, body: str, name: str = "rows.csv") -> Path:
    p = tmp_path / name
    p.write_text(HEADER + body, encoding="utf-8")
    return p


def _rows(db_path: Path) -> list[tuple]:
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(
            "SELECT draw_date, numbers, bonus, powerball FROM draws ORDER BY draw_date"
        ).fetchall()
    finally:
        conn.close()


# (label, csv body) — every row below must be REJECTED post-fix.
INVALID_ROWS = [
    ("negative main", "2026-01-03,1 2 3 4 5 -6,7,5\n"),
    ("out-of-range 41", "2026-01-03,1 2 3 4 5 41,7,5\n"),
    ("zero main", "2026-01-03,0 2 3 4 5 6,7,5\n"),
    ("duplicate mains", "2026-01-07,1 1 2 3 4 5,7,5\n"),
    ("3 numbers", "2026-01-17,1 2 3,7,5\n"),
    ("7 numbers", "2026-01-17,1 2 3 4 5 6 7,8,5\n"),
    ("non-numeric token", "2026-01-17,1 2 3 4 5 abc,7,5\n"),
    ("bonus in main", "2026-01-10,1 2 3 4 5 6,6,5\n"),
    ("bonus 0", "2026-01-10,1 2 3 4 5 6,0,5\n"),
    ("bonus 41", "2026-01-10,1 2 3 4 5 6,41,5\n"),
    ("bonus non-int", "2026-01-10,1 2 3 4 5 6,abc,5\n"),
    ("pb 99", "2026-01-14,1 2 3 4 5 6,7,99\n"),
    ("pb 14 pre-era", "2020-01-01,1 2 3 4 5 6,7,14\n"),
    ("pb 11 pre-era", "2026-09-12,1 2 3 4 5 6,7,11\n"),
    ("pb 0 post-launch", "2026-01-03,1 2 3 4 5 6,7,0\n"),
    ("impossible date", "13/13/2025,1 2 3 4 5 6,7,5\n"),
    ("ambiguous US date", "01/02/2025,1 2 3 4 5 6,7,5\n"),
    ("compact date", "20250201,1 2 3 4 5 6,7,5\n"),
    ("invalid calendar date", "2025-02-30,1 2 3 4 5 6,7,5\n"),
    ("empty date", ",1 2 3 4 5 6,7,5\n"),
]


class TestInvalidRowsRejected:
    @pytest.mark.parametrize("label,body", INVALID_ROWS, ids=[c[0] for c in INVALID_ROWS])
    def test_invalid_row_rejected_db_unchanged(
        self, tmp_db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], label: str, body: str
    ) -> None:
        src = _write_csv(tmp_path, body)
        assert csv_importer.import_csv(str(src), auto=True) == 0, label
        assert _rows(tmp_db) == [], f"{label}: corrupt row was imported"
        out = capsys.readouterr().out
        assert "Row 2" in out and "REJECTED" in out, f"{label}: no per-row report:\n{out}"

    def test_mixed_file_imports_only_valid(
        self, tmp_db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        body = (
            "2026-01-03,1 2 3 4 5 99,7,5\n"      # invalid: 99
            "2026-01-07,1 1 2 3 4 5,7,5\n"        # invalid: dup mains
            "2026-01-10,1 2 3 4 5 6,7,5\n"        # valid
            "13/13/2025,7 8 9 10 11 12,13,5\n"    # invalid: date
            "2026-01-14,7 8 9 10 11 12,13,5\n"    # valid
            "2026-01-17,1 2 3 4 5 41,7,5\n"       # invalid: 41
        )
        src = _write_csv(tmp_path, body)
        assert csv_importer.import_csv(str(src), auto=True) == 2
        rows = _rows(tmp_db)
        assert [r[0] for r in rows] == ["2026-01-10", "2026-01-14"]
        out = capsys.readouterr().out
        for bad_row in (2, 3, 5, 7):
            assert f"Row {bad_row}" in out and "REJECTED" in out
        assert "Rejected (invalid): 4" in out


class TestDuplicates:
    def test_within_file_duplicate_skipped(self, tmp_db: Path, tmp_path: Path) -> None:
        body = "2026-01-10,1 2 3 4 5 6,7,5\n2026-01-10,7 8 9 10 11 12,13,5\n"
        src = _write_csv(tmp_path, body)
        assert csv_importer.import_csv(str(src), auto=True) == 1
        assert len(_rows(tmp_db)) == 1

    def test_against_existing_db_row_skipped(self, tmp_db: Path, tmp_path: Path) -> None:
        body = "2026-01-10,1 2 3 4 5 6,7,5\n2026-01-14,7 8 9 10 11 12,13,5\n"
        src = _write_csv(tmp_path, body)
        assert csv_importer.import_csv(str(src), auto=True) == 2
        # Re-import the same file: both dates already exist -> all skipped.
        assert csv_importer.import_csv(str(src), auto=True) == 0
        assert len(_rows(tmp_db)) == 2

    def test_duplicate_counts_reported(
        self, tmp_db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        body = "2026-01-10,1 2 3 4 5 6,7,5\n2026-01-10,7 8 9 10 11 12,13,5\n"
        src = _write_csv(tmp_path, body)
        csv_importer.import_csv(str(src), auto=True)
        out = capsys.readouterr().out
        assert "Skipped (duplicate): 1" in out


class TestDatePolicy:
    def test_explicit_iso_accepted(self, tmp_db: Path, tmp_path: Path) -> None:
        src = _write_csv(tmp_path, "2026-01-10,1 2 3 4 5 6,7,5\n")
        assert csv_importer.import_csv(str(src), auto=True) == 1
        assert _rows(tmp_db)[0][0] == "2026-01-10"

    def test_ambiguous_day_first_rejected_not_guessed(
        self, tmp_db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Pre-fix: 01/02/2025 silently became 2025-02-01 (day-first guess).
        src = _write_csv(tmp_path, "01/02/2025,1 2 3 4 5 6,7,5\n")
        assert csv_importer.import_csv(str(src), auto=True) == 0
        assert _rows(tmp_db) == []
        assert "ISO" in capsys.readouterr().out


class TestCanonicalSchema:
    def _canonical_schema(self, tmp_path: Path) -> str:
        eng = database_engine.create_engine(f"sqlite:///{tmp_path / 'ref.db'}")
        try:
            database.initialize_database(eng)
        finally:
            eng.dispose()
        conn = sqlite3.connect(tmp_path / "ref.db")
        try:
            return conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='draws'"
            ).fetchone()[0]
        finally:
            conn.close()

    def test_fresh_schema_is_canonical(self, tmp_db: Path, tmp_path: Path) -> None:
        src = _write_csv(tmp_path, "2026-09-16,1 2 3 4 5 6,7,14\n")
        assert csv_importer.import_csv(str(src), auto=True) == 1
        conn = sqlite3.connect(tmp_db)
        try:
            schema = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='draws'"
            ).fetchone()[0]
            cols = {r[1] for r in conn.execute("PRAGMA table_info(draws)")}
        finally:
            conn.close()
        assert {"draw_number", "rule_era"} <= cols
        assert "CHECK" not in schema  # validation is application-level (C4/C5)
        assert schema == self._canonical_schema(tmp_path)

    def test_fresh_vs_existing_identical_results(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        body = (
            "2026-01-10,1 2 3 4 5 6,7,5\n"       # valid
            "2026-01-14,1 2 3 4 5 41,7,5\n"      # invalid: 41
            "13/13/2025,7 8 9 10 11 12,13,5\n"   # invalid: date
            "2020-01-01,7 8 9 10 11 12,13,14\n"  # invalid: era
        )
        src = _write_csv(tmp_path, body)
        results = []
        for name in ("fresh.db", "existing.db"):
            db_path = tmp_path / name
            if name == "existing.db":
                # Pre-existing live-style schema: no CHECKs, extra columns.
                conn = sqlite3.connect(db_path)
                conn.execute(
                    "CREATE TABLE draws (draw_id INTEGER NOT NULL PRIMARY KEY, "
                    "draw_date TEXT NOT NULL UNIQUE, numbers TEXT NOT NULL, "
                    "bonus INTEGER NOT NULL, powerball INTEGER NOT NULL, "
                    "draw_number INTEGER, rule_era TEXT)"
                )
                conn.commit()
                conn.close()
            monkeypatch.setattr(csv_importer, "DB_PATH", str(db_path))
            n = csv_importer.import_csv(str(src), auto=True)
            results.append((n, _rows(db_path)))
        assert results[0] == results[1]
        assert results[0][0] == 1
        assert [r[0] for r in results[0][1]] == ["2026-01-10"]


class TestValidBoundaryRows:
    @pytest.mark.parametrize(
        "body",
        [
            "1987-08-01,1 2 3 4 5 40,39,0\n",   # earliest history, pre-launch pb=0
            "2001-02-10,1 2 3 4 5 40,39,0\n",   # last pre-launch pb=0
            "2001-02-17,1 2 3 4 5 40,39,1\n",   # first Powerball draw
            "2026-09-12,1 2 3 4 5 40,39,10\n",  # last pre-era PB 10
            "2026-09-16,1 2 3 4 5 39,40,14\n",  # first post-era PB 14, bonus max
        ],
    )
    def test_boundary_rows_accepted(self, tmp_db: Path, tmp_path: Path, body: str) -> None:
        src = _write_csv(tmp_path, body)
        assert csv_importer.import_csv(str(src), auto=True) == 1
        assert len(_rows(tmp_db)) == 1

    def test_missing_pb_column_pre_launch_ok_post_launch_rejected(
        self, tmp_db: Path, tmp_path: Path
    ) -> None:
        p = tmp_path / "nopb.csv"
        p.write_text(
            "Date,Numbers,Bonus\n1987-08-01,1 2 3 4 5 6,7\n2026-01-10,1 2 3 4 5 6,7\n",
            encoding="utf-8",
        )
        assert csv_importer.import_csv(str(p), auto=True) == 1
        assert [r[0] for r in _rows(tmp_db)] == ["1987-08-01"]

    def test_missing_bonus_column_rejected_with_reason(
        self, tmp_db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        p = tmp_path / "nobonus.csv"
        p.write_text("Date,Numbers,Powerball\n2026-01-10,1 2 3 4 5 6,5\n", encoding="utf-8")
        assert csv_importer.import_csv(str(p), auto=True) == 0
        assert _rows(tmp_db) == []
        assert "bonus" in capsys.readouterr().out.lower()


class TestCliExitCode:
    def test_rejected_rows_exit_nonzero(
        self, tmp_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        src = _write_csv(tmp_path, "2026-01-03,1 2 3 4 5 99,7,5\n")
        monkeypatch.setattr("sys.argv", ["csv_importer.py", str(src), "--auto"])
        with pytest.raises(SystemExit) as exc:
            csv_importer.main()
        assert exc.value.code == 1

    def test_all_valid_exit_zero(
        self, tmp_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        src = _write_csv(tmp_path, "2026-01-10,1 2 3 4 5 6,7,5\n")
        monkeypatch.setattr("sys.argv", ["csv_importer.py", str(src), "--auto"])
        with pytest.raises(SystemExit) as exc:
            csv_importer.main()
        assert exc.value.code == 0
