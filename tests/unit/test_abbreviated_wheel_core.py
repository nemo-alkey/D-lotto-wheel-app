"""Batch C — pure pool/PB logic extracted from abbreviated_wheel.py (M10).

The Streamlit page keeps only thin UI wiring; these tests exercise the
importable core without any Streamlit runtime. Era rules are reused from
powerball_rules (POWERBALL_LAUNCH_DATE + era helpers), never hardcoded.
"""

from __future__ import annotations

import random
import sqlite3
from collections import Counter
from datetime import date, timedelta

import pytest

import abbreviated_wheel_core as core
from powerball_rules import POWERBALL_LAUNCH_DATE


def _rows(pbs_and_dates):
    return [(pb, d) for pb, d in pbs_and_dates]


class TestEraValidPB:
    def test_pre_launch_zero_excluded(self):
        assert not core.era_valid_pb(0, "2000-01-01")
        assert not core.era_valid_pb(0, POWERBALL_LAUNCH_DATE - timedelta(days=1))

    def test_launch_boundary(self):
        assert not core.era_valid_pb(1, POWERBALL_LAUNCH_DATE - timedelta(days=1))
        assert core.era_valid_pb(1, POWERBALL_LAUNCH_DATE)

    def test_era_max_enforced(self):
        assert core.era_valid_pb(10, "2020-01-01")
        assert not core.era_valid_pb(11, "2020-01-01")  # pre-change max 10
        assert core.era_valid_pb(14, "2026-09-16")
        assert not core.era_valid_pb(15, "2026-09-16")

    def test_bad_values(self):
        assert not core.era_valid_pb(None, "2020-01-01")
        assert not core.era_valid_pb(-1, "2020-01-01")
        assert not core.era_valid_pb(True, "2020-01-01")
        assert not core.era_valid_pb(5, "not-a-date")
        assert not core.era_valid_pb(5, None)


class TestHotPowerball:
    def test_mode_of_era_valid_only(self):
        rows = _rows([(0, "1990-01-01")] * 100 + [(5, "2005-01-01")] * 3 + [(3, "2005-02-01")])
        assert core.hot_powerball_from_rows(rows) == 5

    def test_no_valid_history_returns_none(self):
        assert core.hot_powerball_from_rows([]) is None
        assert core.hot_powerball_from_rows(_rows([(0, "1990-01-01")] * 50)) is None
        assert core.hot_powerball_from_rows(_rows([(None, "2005-01-01")])) is None

    def test_tie_breaks_to_smallest_deterministically(self):
        rows_a = _rows([(7, "2005-01-01"), (3, "2005-01-08")])
        rows_b = _rows([(3, "2005-01-08"), (7, "2005-01-01")])
        assert core.hot_powerball_from_rows(rows_a) == 3
        assert core.hot_powerball_from_rows(rows_b) == 3

    def test_pre_launch_nonzero_also_excluded(self):
        # pb>0 before launch is not a legitimate observation either
        rows = _rows([(9, "1999-01-01")] * 10 + [(2, "2005-01-01")])
        assert core.hot_powerball_from_rows(rows) == 2


class TestParseAndDedupe:
    def test_parse_comma_and_space(self):
        assert core.parse_number_list("7, 14,21") == [7, 14, 21]
        assert core.parse_number_list("7 14 21") == [7, 14, 21]
        assert core.parse_number_list("") == []

    def test_parse_non_numeric_raises(self):
        with pytest.raises(ValueError, match="abc"):
            core.parse_number_list("7,abc")

    def test_dedupe_preserves_order(self):
        assert core.dedupe_numbers([7, 7, 3, 7, 3]) == [7, 3]

    def test_validate_range(self):
        core.validate_numbers([1, 40])
        with pytest.raises(ValueError, match="41"):
            core.validate_numbers([7, 41])
        with pytest.raises(ValueError):
            core.validate_numbers([0])


class TestColdHotRanking:
    def test_cold_ranks_least_frequent_first(self):
        freq = Counter({1: 50, 2: 50, 3: 5, 4: 1})
        assert core.rank_cold(freq, [1, 2, 3, 4, 5]) == [5, 4, 3, 1, 2]

    def test_hot_ranks_most_frequent_first(self):
        freq = Counter({1: 50, 2: 50, 3: 5, 4: 1})
        assert core.rank_hot(freq, [1, 2, 3, 4, 5]) == [1, 2, 3, 4, 5]

    def test_zero_frequency_numbers_are_coldest(self):
        freq = Counter({n: 10 for n in range(1, 39)})  # 39, 40 never drawn
        cold = core.rank_cold(freq, list(range(1, 41)))[:2]
        assert cold == [39, 40]


class TestGeneratePool:
    def test_cold_never_calls_random(self, monkeypatch):
        def _boom(*a, **k):
            raise AssertionError("cold strategy must not use random sampling")

        monkeypatch.setattr(random, "sample", _boom)
        freq = Counter({n: n for n in range(1, 41)})  # every number seen
        pool = core.generate_pool(10, "cold", [], [], freq=freq)
        assert pool == list(range(1, 11))  # genuinely least frequent

    def test_cold_full_history_not_random(self):
        freq = Counter({n: 5 for n in range(1, 41)})
        random.seed(123)
        cold = core.generate_pool(10, "cold", [], [], freq=freq)
        random.seed(123)
        rand = core.generate_pool(10, "random", [], [], freq=freq)
        assert cold == list(range(1, 11))
        assert cold != rand

    def test_cold_deterministic_without_freq(self):
        a = core.generate_pool(10, "cold", [], [])
        b = core.generate_pool(10, "cold", [], [])
        assert a == b == list(range(1, 11))

    def test_hot_uses_freq(self):
        freq = Counter({40: 100, 39: 90})
        pool = core.generate_pool(6, "hot", [], [], freq=freq)
        assert {39, 40} <= set(pool)

    def test_random_seeded_reproducible(self):
        random.seed(7)
        a = core.generate_pool(10, "random", [], [])
        random.seed(7)
        b = core.generate_pool(10, "random", [], [])
        assert a == b

    def test_balanced_deterministic(self):
        assert core.generate_pool(10, "balanced", [], []) == core.generate_pool(
            10, "balanced", [], []
        )

    def test_include_deduped_in_pool(self):
        pool = core.generate_pool(8, "random", [7, 7], [], freq=Counter())
        assert len(pool) == len(set(pool)) == 8
        assert pool.count(7) == 1

    def test_include_range_validated(self):
        with pytest.raises(ValueError, match="41"):
            core.generate_pool(8, "random", [41], [])
        with pytest.raises(ValueError):
            core.generate_pool(8, "random", [0], [])

    def test_include_count_validated(self):
        with pytest.raises(ValueError, match="force-include"):
            core.generate_pool(6, "random", [1, 2, 3, 4, 5, 6, 7], [])

    def test_exclude_wins_and_pool_still_fills(self):
        pool = core.generate_pool(8, "cold", [7], [7], freq=Counter())
        assert 7 not in pool and len(pool) == 8

    def test_too_many_exclusions_raises_not_random(self):
        with pytest.raises(ValueError, match="available"):
            core.generate_pool(10, "cold", [], list(range(1, 36)))

    def test_no_duplicate_mains_any_strategy(self):
        freq = Counter({n: 1 for n in range(1, 41)})
        for strategy in ("random", "hot", "cold", "balanced"):
            for seed in range(5):
                random.seed(seed)
                pool = core.generate_pool(12, strategy, [3, 3, 9], [20], freq=freq)
                assert len(pool) == len(set(pool)) == 12, (strategy, seed, pool)

    def test_bad_strategy_raises(self):
        with pytest.raises(ValueError, match="strategy"):
            core.generate_pool(10, "lucky", [], [])


class TestDBHelpers:
    def _db(self, tmp_path, rows):
        db = tmp_path / "t.db"
        conn = sqlite3.connect(db)
        conn.execute(
            "CREATE TABLE draws (draw_id INTEGER PRIMARY KEY, draw_date TEXT, "
            "numbers TEXT, bonus INTEGER, powerball INTEGER)"
        )
        conn.executemany(
            "INSERT INTO draws (draw_date, numbers, bonus, powerball) VALUES (?,?,?,?)", rows
        )
        conn.commit()
        conn.close()
        return db

    def test_hot_pb_from_db_excludes_zero(self, tmp_path):
        rows = [(f"1990-01-{i % 28 + 1:02d}", "1,2,3,4,5,6", 7, 0) for i in range(30)]
        rows += [("2005-01-01", "1,2,3,4,5,6", 7, 6), ("2005-01-08", "1,2,3,4,5,6", 7, 6)]
        db = self._db(tmp_path, rows)
        assert core.hot_powerball_from_db(str(db)) == 6

    def test_missing_db_no_random(self, tmp_path):
        assert core.hot_powerball_from_db(str(tmp_path / "nope.db")) is None
        assert core.main_frequencies_from_db(str(tmp_path / "nope.db")) == Counter()

    def test_corrupt_numbers_row_skipped(self, tmp_path):
        db = self._db(
            tmp_path,
            [
                ("2005-01-01", "1,2,3,4,5,6", 7, 5),
                ("2005-01-08", "garbage", 7, 5),
                ("2005-01-15", None, 7, 5),
            ],
        )
        freq = core.main_frequencies_from_db(str(db))
        assert freq[1] == 1
        assert core.hot_powerball_from_db(str(db)) == 5

    def test_read_only_open(self, tmp_path):
        """DB helpers must open read-only (C4b: never write the live DB)."""
        db = self._db(tmp_path, [("2005-01-01", "1,2,3,4,5,6", 7, 5)])
        before = db.read_bytes()
        core.hot_powerball_from_db(str(db))
        core.main_frequencies_from_db(str(db))
        assert db.read_bytes() == before
