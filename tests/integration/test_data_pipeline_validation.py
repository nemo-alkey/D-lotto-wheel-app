"""Batch A regression tests: SQLAlchemy 2.x validate path, era-aware
validate_db, and _record_stat commit scope (audit M1/M2/M3).

A1: validate_db must run on a REAL SQLAlchemy 2.x connection — raw-string
    execute() raises ObjectNotExecutableError, so these tests fail if the
    string-accepting fake pattern or raw strings are reintroduced.
A2: era-aware checks — weekly cadence (gap 7) before 2015-10-07, Wed/Sat
    (gaps 3/4) after; pb=0 legitimate before POWERBALL_LAUNCH_DATE
    (2001-02-17); holiday special short-gaps are not false positives.
    Real checks (duplicates, ranges, bonus-in-main, count, era violations,
    missing draws) must still flag.
A3: _record_stat must persist (commit inside the connection context).

All tests use TEMP databases — never the live DB.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text

import data_pipeline
import database_engine

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _no_live_db_writes(live_db_write_guard):
    """C4b guard: no test in this module may open the live DB for write."""


@pytest.fixture
def tmp_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    eng = database_engine.create_engine(f"sqlite:///{tmp_path / 'pipeline_test.db'}")
    monkeypatch.setattr(database_engine, "get_engine", lambda: eng)
    monkeypatch.setattr(data_pipeline, "get_engine", lambda: eng)
    yield eng
    eng.dispose()


def _seed(eng, rows: list[tuple], unique_date: bool = True) -> None:
    """Create a draws table and insert (date, numbers_str, bonus, pb) rows."""
    uniq = "UNIQUE" if unique_date else ""
    with eng.connect() as conn:
        conn.execute(
            text(
                f"CREATE TABLE draws (draw_id INTEGER PRIMARY KEY, "
                f"draw_date TEXT NOT NULL {uniq}, numbers TEXT NOT NULL, "
                f"bonus INTEGER, powerball INTEGER)"
            )
        )
        for i, (d, n, b, p) in enumerate(rows, 1):
            conn.execute(
                text(
                    "INSERT INTO draws (draw_id, draw_date, numbers, bonus, powerball) "
                    "VALUES (:i, :d, :n, :b, :p)"
                ),
                {"i": i, "d": d, "n": n, "b": b, "p": p},
            )
        conn.commit()


GOOD = "1,2,3,4,5,6"
# Twice-weekly era Wed/Sat sequence (gaps 3,4,3), post-era PB.
TWICE_WEEKLY = [
    ("2024-01-03", GOOD, 7, 5),
    ("2024-01-06", GOOD, 7, 5),
    ("2024-01-10", GOOD, 7, 5),
    ("2024-01-13", GOOD, 7, 5),
]
# Weekly-era Saturday sequence (gaps 7), pre-2026 PB.
WEEKLY = [
    ("2014-01-04", GOOD, 7, 10),
    ("2014-01-11", GOOD, 7, 10),
    ("2014-01-18", GOOD, 7, 10),
    ("2014-01-25", GOOD, 7, 10),
]


def _total(issues: dict) -> int:
    return sum(len(v) for v in issues.values())


class TestA1RealEngine:
    def test_validate_runs_on_sqlalchemy2(self, tmp_engine) -> None:
        """A1: raw-string execute crashes on SQLAlchemy 2.x; text() works."""
        _seed(tmp_engine, TWICE_WEEKLY)
        issues = data_pipeline.validate_db()  # must not raise
        assert _total(issues) == 0

    def test_validate_db_uses_each_rows_powerball_era(self, tmp_engine) -> None:
        """Replaces the string-accepting _FakeConnection test (M1 mask)."""
        _seed(
            tmp_engine,
            [
                ("2026-09-12", GOOD, 7, 10),
                ("2026-09-13", GOOD, 7, 11),  # pre-era: 11 invalid
                ("2026-09-16", GOOD, 7, 14),
                ("2026-09-17", GOOD, 7, 15),  # 15 invalid in any era
            ],
        )
        issues = data_pipeline.validate_db()
        assert issues["bad_pb"] == [
            "2026-09-13: powerball 11",
            "2026-09-17: powerball 15",
        ]
        assert issues["bad_numbers"] == []
        assert issues["bad_bonus"] == []


class TestA2EraAware:
    def test_weekly_era_clean_zero_issues(self, tmp_engine) -> None:
        _seed(tmp_engine, WEEKLY)
        assert _total(data_pipeline.validate_db()) == 0

    def test_twice_weekly_era_clean_zero_issues(self, tmp_engine) -> None:
        _seed(tmp_engine, TWICE_WEEKLY)
        assert _total(data_pipeline.validate_db()) == 0

    @pytest.mark.parametrize(
        "dates",
        [
            ["1987-08-01", "1987-08-08", "1987-08-15"],  # earliest history
            ["2001-01-27", "2001-02-03", "2001-02-10"],  # up to last pre-launch draw
        ],
    )
    def test_pb0_pre_launch_legitimate(self, tmp_engine, dates: list[str]) -> None:
        _seed(tmp_engine, [(d, GOOD, 7, 0) for d in dates])
        issues = data_pipeline.validate_db()
        assert issues["bad_pb"] == []
        assert _total(issues) == 0

    def test_pb0_post_launch_flagged(self, tmp_engine) -> None:
        _seed(tmp_engine, [("2001-02-17", GOOD, 7, 0), ("2024-01-03", GOOD, 7, 0)])
        issues = data_pipeline.validate_db()
        assert len(issues["bad_pb"]) == 2

    def test_holiday_special_short_gaps_not_flagged(self, tmp_engine) -> None:
        # Real 1999/2000 New Year special draws (gaps 6,5,3) — legitimate.
        _seed(
            tmp_engine,
            [
                ("1999-12-25", GOOD, 7, 0),
                ("1999-12-31", GOOD, 7, 0),
                ("2000-01-05", GOOD, 7, 0),
                ("2000-01-08", GOOD, 7, 0),
            ],
        )
        issues = data_pipeline.validate_db()
        assert issues["gaps"] == []
        assert _total(issues) == 0

    def test_missing_draw_flagged_weekly_era(self, tmp_engine) -> None:
        _seed(tmp_engine, [WEEKLY[0], WEEKLY[2]])  # gap 14: one missed weekly draw
        issues = data_pipeline.validate_db()
        assert len(issues["gaps"]) == 1

    def test_missing_draw_flagged_twice_weekly_era(self, tmp_engine) -> None:
        _seed(tmp_engine, [TWICE_WEEKLY[0], TWICE_WEEKLY[3]])  # gap 10 > 4
        issues = data_pipeline.validate_db()
        assert len(issues["gaps"]) == 1

    def test_transition_week_not_flagged(self, tmp_engine) -> None:
        _seed(
            tmp_engine,
            [
                ("2015-09-26", GOOD, 7, 10),
                ("2015-10-03", GOOD, 7, 10),  # last weekly draw
                ("2015-10-07", GOOD, 7, 10),  # first Wed draw (gap 4)
                ("2015-10-10", GOOD, 7, 10),
            ],
        )
        assert _total(data_pipeline.validate_db()) == 0

    def test_invalid_rows_still_flagged(self, tmp_engine) -> None:
        _seed(
            tmp_engine,
            [
                ("2024-01-03", "1,2,3,4,5,99", 7, 5),   # out of range
                ("2024-01-06", "1,2,3", 7, 5),           # wrong count
                ("2024-01-10", "1,1,2,3,4,5", 7, 5),     # duplicate mains
                ("2024-01-13", GOOD, 6, 5),              # bonus in main
                ("2024-01-17", GOOD, 0, 5),              # bonus 0
                ("2024-01-20", GOOD, 7, 99),             # pb out of range
                ("2020-01-04", GOOD, 7, 14),             # era violation
            ],
            unique_date=False,
        )
        issues = data_pipeline.validate_db()
        assert len(issues["bad_numbers"]) == 3
        assert len(issues["bad_bonus"]) == 2
        assert len(issues["bad_pb"]) == 2

    def test_duplicate_date_flagged(self, tmp_engine) -> None:
        _seed(
            tmp_engine,
            [("2024-01-03", GOOD, 7, 5), ("2024-01-03", "7,8,9,10,11,12", 13, 5)],
            unique_date=False,  # legacy-style schema without UNIQUE
        )
        issues = data_pipeline.validate_db()
        assert issues["duplicates"] == ["2024-01-03"]


class TestA3RecordStat:
    def test_record_stat_persists(self, tmp_engine) -> None:
        fetcher = data_pipeline.DataFetcher()
        fetcher._record_stat("api", "2024-01-03", True)
        with tmp_engine.connect() as conn:
            n = conn.execute(text("SELECT COUNT(*) FROM pipeline_stats")).scalar()
        assert n == 1, "M3: stat lost — commit outside the connection context"

    def test_record_stat_survives_new_engine(self, tmp_engine, tmp_path: Path) -> None:
        fetcher = data_pipeline.DataFetcher()
        fetcher._record_stat("html", "2024-01-06", False, "timeout")
        tmp_engine.dispose()
        eng2 = database_engine.create_engine(f"sqlite:///{tmp_path / 'pipeline_test.db'}")
        try:
            with eng2.connect() as conn:
                row = conn.execute(
                    text("SELECT source_used, draw_date, success, error_message FROM pipeline_stats")
                ).fetchone()
        finally:
            eng2.dispose()
        assert row == ("html", "2024-01-06", 0, "timeout")
