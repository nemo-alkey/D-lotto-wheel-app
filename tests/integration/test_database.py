"""Integration tests for the database layer.

Covers update_draws.py insert/exists helpers against an in-memory SQLite
schema, the real lotto.db schema (read-only), pos_neg_tracker persistence
against a temp file DB, and the SQLAlchemy fetch helpers in database.py
against a TEMP database (C4b: this module must never write the live DB).
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import cast

import pytest

from config.settings import DB_PATH
from database import fetch_all_draws, fetch_recent_draws

pytestmark = pytest.mark.integration

LOTTO_DB = DB_PATH


@pytest.fixture(autouse=True)
def _no_live_db_writes(live_db_write_guard):
    """C4b: no test in this module may open the live DB for write."""


def test_guard_blocks_write_capable_live_open() -> None:
    """The C4b guard itself: a write-capable open of the live DB must raise.

    The guard intercepts BEFORE any real connection, so this test never
    actually opens data/lotto.db for write.
    """
    with pytest.raises(AssertionError, match="C4b guard"):
        sqlite3.connect(LOTTO_DB)


DRAW = {
    "draw_date": "2024-01-01",
    "numbers": [3, 7, 12, 14, 18, 22],
    "bonus": 9,
    "powerball": 4,
}


# ---------------------------------------------------------------------------
# update_draws.insert_draw / draw_exists (sqlite3 connection API)
# ---------------------------------------------------------------------------


class TestInsertDraw:
    def test_insert_draw_round_trip(self, db_connection: sqlite3.Connection) -> None:
        from update_draws import insert_draw

        assert insert_draw(db_connection, DRAW) is True

        row = db_connection.execute(
            "SELECT draw_date, numbers, bonus, powerball FROM draws"
        ).fetchone()
        assert row is not None
        assert row[0] == "2024-01-01"
        assert [int(n) for n in row[1].split(",")] == [3, 7, 12, 14, 18, 22]
        assert row[2] == 9
        assert row[3] == 4

    def test_draw_exists_and_duplicate_rejected(self, db_connection: sqlite3.Connection) -> None:
        from update_draws import draw_exists, insert_draw

        assert draw_exists(db_connection, cast(str, DRAW["draw_date"])) is False
        assert insert_draw(db_connection, DRAW) is True

        assert draw_exists(db_connection, cast(str, DRAW["draw_date"])) is True
        # Same date again -> UNIQUE constraint -> insert_draw returns False
        assert insert_draw(db_connection, DRAW) is False

        # Still exactly one row
        count = db_connection.execute("SELECT COUNT(*) FROM draws").fetchone()[0]
        assert count == 1


# ---------------------------------------------------------------------------
# Real lotto.db schema (read-only)
# ---------------------------------------------------------------------------


class TestRealSchema:
    EXPECTED_COLUMNS = [
        "draw_id",
        "draw_date",
        "numbers",
        "bonus",
        "powerball",
        "draw_number",
        "rule_era",
    ]

    def test_draws_table_and_columns(self) -> None:
        assert os.path.exists(LOTTO_DB), "lotto.db must exist for this test"
        # Open read-only via URI so the test can never mutate the real DB
        conn = sqlite3.connect(f"file:{LOTTO_DB}?mode=ro", uri=True)
        try:
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            assert "draws" in tables

            cols = [r[1] for r in conn.execute("PRAGMA table_info(draws)")]
            assert cols == self.EXPECTED_COLUMNS
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# pos_neg_tracker.save_classification (temp file DB)
# ---------------------------------------------------------------------------


class TestPosNegPersistence:
    def test_save_classification_round_trip(self, tmp_path: Path) -> None:
        from pos_neg_tracker import save_classification

        db_path = str(tmp_path / "test_pos_neg.db")
        classification = {
            "positive": [1, 2, 3, 4, 5],
            "negative": [36, 37, 38, 39, 40],
            "neutral": [10, 11, 12],
        }

        save_classification(42, classification, db_path, shift_detected=2)

        conn = sqlite3.connect(db_path)
        try:
            row = conn.execute(
                "SELECT draw_id, classification_json, shift_detected " "FROM pos_neg_history"
            ).fetchone()
        finally:
            conn.close()

        assert row is not None
        assert row[0] == 42
        assert json.loads(row[1]) == classification
        assert row[2] == 2


# ---------------------------------------------------------------------------
# database.py SQLAlchemy fetch helpers (TEMP database — C4b isolation)
# ---------------------------------------------------------------------------


class TestFetchDraws:
    """Fetch-draw helpers against a TEMP database (C4b: never the live DB).

    The previous version inserted a test draw into data/lotto.db in setUp
    and deleted it in tearDown, mutating the live database file.
    """

    # Sentinel date: NOT present in the live DB, so its presence in the
    # results proves the helpers read the temp database.
    MARKER_DATE = "2026-01-01"

    @pytest.fixture(autouse=True)
    def _temp_db(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        import database
        import database_engine

        eng = database_engine.create_engine(f"sqlite:///{tmp_path / 'fetch_draws.db'}")
        monkeypatch.setattr(database, "get_engine", lambda: eng)
        database.initialize_database()
        assert database.insert_draw(self.MARKER_DATE, [1, 2, 3, 4, 5, 6], 40, 4) == 1
        yield
        eng.dispose()

    def test_fetch_all_draws(self) -> None:
        rows = fetch_all_draws()
        assert len(rows) >= 1
        assert any(r["draw_date"] == self.MARKER_DATE for r in rows)

    def test_fetch_recent_draws(self) -> None:
        rows = fetch_recent_draws(limit=10)
        assert len(rows) >= 1
        assert len(rows) <= 10
        assert any(r["draw_date"] == self.MARKER_DATE for r in rows)
