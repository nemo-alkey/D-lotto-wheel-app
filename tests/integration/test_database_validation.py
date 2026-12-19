"""C4 regression tests: database.insert_draw must validate at the boundary.

Audit 2026-12-15, finding C4: insert_draw accepted out-of-range numbers,
duplicates, bonus-in-main, PB 99, era violations and 3-number draws.

All tests use TEMP databases (monkeypatched engine) — never the live DB.
Rules are reused from powerball_rules (era helpers) and verified against the
stored history: bonus always 1-40 and never a main number; pb=0 legitimate
only before POWERBALL_LAUNCH_DATE (2001-02-17); UNIQUE(draw_date).
"""

from __future__ import annotations

import pytest

import database
import database_engine
import powerball_rules

VALID = ("2026-10-10", [1, 2, 3, 4, 5, 40], 39, 14)


@pytest.fixture
def tmp_db(monkeypatch: pytest.MonkeyPatch, tmp_path):
    eng = database_engine.create_engine(f"sqlite:///{tmp_path / 'c4_test.db'}")
    # C4b sentinel: the engine must point inside the pytest tmp dir.
    assert str(tmp_path) in str(eng.url)
    monkeypatch.setattr(database, "get_engine", lambda: eng)
    database.initialize_database()
    yield eng
    eng.dispose()


def _count(eng) -> int:
    from sqlalchemy import text

    with eng.connect() as conn:
        return conn.execute(text("SELECT COUNT(*) FROM draws")).scalar()


INVALID_CASES = [
    # main numbers out of range / non-int
    ("out-of-range 99", "2026-01-03", [1, 2, 3, 4, 5, 99], 7, 5),
    ("zero in mains", "2026-01-03", [0, 2, 3, 4, 5, 6], 7, 5),
    ("negative main", "2026-01-03", [-1, 2, 3, 4, 5, 6], 7, 5),
    ("string main", "2026-01-03", [1, 2, 3, 4, 5, "7"], 7, 5),
    ("float main", "2026-01-03", [1, 2, 3, 4, 5, 7.5], 7, 5),
    ("None main", "2026-01-03", [1, 2, 3, 4, 5, None], 7, 5),
    ("bool main", "2026-01-03", [1, 2, 3, 4, 5, True], 7, 5),
    # wrong count
    ("3-number draw", "2026-01-17", [1, 2, 3], 7, 5),
    ("7-number draw", "2026-01-17", [1, 2, 3, 4, 5, 6, 7], 8, 5),
    ("empty draw", "2026-01-17", [], 7, 5),
    # duplicates
    ("duplicate mains", "2026-01-07", [1, 1, 2, 3, 4, 5], 7, 5),
    # bonus
    ("bonus in main", "2026-01-10", [1, 2, 3, 4, 5, 6], 6, 5),
    ("bonus 0", "2026-01-10", [1, 2, 3, 4, 5, 6], 0, 5),
    ("bonus 41", "2026-01-10", [1, 2, 3, 4, 5, 6], 41, 5),
    ("bonus string", "2026-01-10", [1, 2, 3, 4, 5, 6], "7", 5),
    ("bonus None", "2026-01-10", [1, 2, 3, 4, 5, 6], None, 5),
    # powerball range / era
    ("pb 99", "2026-01-14", [1, 2, 3, 4, 5, 6], 7, 99),
    ("pb 14 pre-2026 era", "2020-01-01", [1, 2, 3, 4, 5, 6], 7, 14),
    ("pb 11 pre-2026 era", "2026-09-12", [1, 2, 3, 4, 5, 6], 7, 11),
    ("pb 0 post-launch", "2026-01-03", [1, 2, 3, 4, 5, 6], 7, 0),
    ("pb 0 at launch", "2001-02-17", [1, 2, 3, 4, 5, 6], 7, 0),
    ("pb string", "2026-01-03", [1, 2, 3, 4, 5, 6], 7, "5"),
    ("pb None", "2026-01-03", [1, 2, 3, 4, 5, 6], 7, None),
    ("pb negative", "2026-01-03", [1, 2, 3, 4, 5, 6], 7, -3),
    # date
    ("impossible date", "13/13/2025", [1, 2, 3, 4, 5, 6], 7, 5),
    ("empty date", "", [1, 2, 3, 4, 5, 6], 7, 5),
]


class TestInsertDrawRejectsInvalid:
    @pytest.mark.parametrize("label,date,nums,bonus,pb", INVALID_CASES, ids=[c[0] for c in INVALID_CASES])
    def test_invalid_raises_and_db_unchanged(self, tmp_db, label, date, nums, bonus, pb) -> None:
        with pytest.raises(ValueError):
            database.insert_draw(date, nums, bonus, pb)
        assert _count(tmp_db) == 0, f"{label}: partial insert left rows behind"

    def test_rejected_inserts_leave_max_id_untouched(self, tmp_db) -> None:
        from sqlalchemy import text

        assert database.insert_draw(*VALID) == 1
        for label, date, nums, bonus, pb in INVALID_CASES:
            with pytest.raises(ValueError):
                database.insert_draw(date, nums, bonus, pb)
        with tmp_db.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM draws")).scalar() == 1
            assert conn.execute(text("SELECT MAX(draw_id) FROM draws")).scalar() == 1


class TestInsertDrawAcceptsValid:
    @pytest.mark.parametrize(
        "date,nums,bonus,pb",
        [
            ("2026-10-10", [1, 2, 3, 4, 5, 40], 39, 14),  # mains 1 and 40, post-era PB 14
            ("2026-09-16", [1, 2, 3, 4, 5, 39], 40, 14),  # first post-era draw, bonus max
            ("2026-09-12", [1, 2, 3, 4, 5, 39], 40, 10),  # last pre-era draw, PB 10
            ("2008-01-05", [1, 2, 3, 4, 5, 39], 40, 10),  # pre-era PB 10
            ("2001-02-10", [1, 2, 3, 4, 5, 39], 40, 0),   # last pre-launch pb=0
            ("2001-02-17", [1, 2, 3, 4, 5, 39], 40, 1),   # first Powerball draw
            ("1987-08-01", [1, 2, 3, 4, 5, 39], 40, 0),   # earliest stored history
        ],
    )
    def test_valid_boundary_draws_accepted(self, tmp_db, date, nums, bonus, pb) -> None:
        new_id = database.insert_draw(date, nums, bonus, pb)
        assert isinstance(new_id, int) and new_id >= 1
        assert _count(tmp_db) == 1

    def test_launch_constant_matches_history(self) -> None:
        assert powerball_rules.POWERBALL_LAUNCH_DATE.isoformat() == "2001-02-17"


class TestDuplicateDraw:
    def test_duplicate_date_rejected(self, tmp_db) -> None:
        assert database.insert_draw(*VALID) == 1
        with pytest.raises(ValueError, match="already exists"):
            database.insert_draw("2026-10-10", [7, 8, 9, 10, 11, 12], 13, 5)
        assert _count(tmp_db) == 1

    def test_same_numbers_different_date_allowed(self, tmp_db) -> None:
        """Uniqueness rule is draw_date (schema UNIQUE), not the number set."""
        assert database.insert_draw(*VALID) == 1
        assert database.insert_draw("2026-10-14", [1, 2, 3, 4, 5, 40], 39, 14) == 2
        assert _count(tmp_db) == 2


class TestValidateDrawReusable:
    """The validator is exposed for reuse (C5 csv_importer)."""

    def test_validator_raises_without_db_writes(self, tmp_db) -> None:
        with pytest.raises(ValueError):
            database.validate_draw("2026-01-03", [1, 2, 3, 4, 5, 99], 7, 5)
        assert _count(tmp_db) == 0

    def test_check_duplicate_false_skips_db_check(self, tmp_db) -> None:
        database.insert_draw(*VALID)
        # Same date would fail the duplicate check, but field validation passes.
        database.validate_draw(*VALID, check_duplicate=False)
        with pytest.raises(ValueError, match="already exists"):
            database.validate_draw(*VALID, check_duplicate=True)

    def test_validator_accepts_valid(self, tmp_db) -> None:
        database.validate_draw(*VALID)
