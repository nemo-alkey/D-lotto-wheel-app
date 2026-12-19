"""Batch C regression — Streamlit abbreviated-wheel UI (audit M10).

C1: "Hot Powerball" must be era-valid (pre-launch pb=0 rows excluded);
    no valid PB history -> "no data", never 0 and never a silent random PB.
C2: "cold" strategy must pick genuinely least-frequent numbers,
    deterministic, and must NOT degenerate to random under a seed.
C3: force-include input is deduped and validated; tickets never contain
    duplicate mains; invalid input shows a clear st.error and stops.

All scenarios run against a TEMP database via monkeypatch.chdir (the app
resolves DB_PATH = Path.cwd()/"data"/"lotto.db"); the live DB is never opened.
"""

from __future__ import annotations

import ast
import random
import re
import sqlite3
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

pytestmark = pytest.mark.slow

APP_PATH = str(Path(__file__).resolve().parents[2] / "abbreviated_wheel.py")


# ---------------------------------------------------------------------------
# Temp-DB fixtures (read/write only inside tmp_path)
# ---------------------------------------------------------------------------
def _make_db(tmp_path: Path, rows: list[tuple[str, str, int, int]]) -> Path:
    (tmp_path / "data").mkdir(exist_ok=True)
    db = tmp_path / "data" / "lotto.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE draws (draw_id INTEGER PRIMARY KEY, "
        "draw_date TEXT NOT NULL UNIQUE, numbers TEXT NOT NULL, "
        "bonus INTEGER NOT NULL, powerball INTEGER NOT NULL)"
    )
    conn.executemany(
        "INSERT INTO draws (draw_date, numbers, bonus, powerball) VALUES (?,?,?,?)", rows
    )
    conn.commit()
    conn.close()
    return db


def _nums_str(nums: list[int]) -> str:
    return ",".join(str(n) for n in sorted(nums))


def _bonus_for(nums: list[int]) -> int:
    return next(n for n in range(1, 41) if n not in nums)


def _pre_launch_rows(count: int) -> list[tuple[str, str, int, int]]:
    """pb=0 rows before POWERBALL_LAUNCH_DATE (2001-02-17), like the live DB."""
    rows = []
    d = date(1987, 8, 1)
    for i in range(count):
        nums = [(i * 6 + j) % 40 + 1 for j in range(6)]
        rows.append((d.isoformat(), _nums_str(nums), _bonus_for(nums), 0))
        d += timedelta(days=7)
    return rows


@pytest.fixture
def hot_db(tmp_path, monkeypatch):
    """710 pre-launch pb=0 rows + era-valid rows where PB 5 is the mode."""
    rows = _pre_launch_rows(710)
    last_pre = date.fromisoformat(rows[-1][0])
    d = max(date(2001, 2, 17), last_pre + timedelta(days=7))
    for i in range(40):
        nums = [(i * 6 + j) % 40 + 1 for j in range(6)]
        pb = 5 if i < 30 else 3
        rows.append((d.isoformat(), _nums_str(nums), _bonus_for(nums), pb))
        d += timedelta(days=7)
    _make_db(tmp_path, rows)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def all_zero_db(tmp_path, monkeypatch):
    """Only pre-launch pb=0 rows: no era-valid Powerball history at all."""
    _make_db(tmp_path, _pre_launch_rows(60))
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def skew_db(tmp_path, monkeypatch):
    """Skewed main frequencies: 33-40 appear once, 1-5 eight times, rest ~13."""
    rows = []
    d = date(2010, 1, 2)
    for i in range(8):
        nums = [33 + i, 1, 2, 3, 4, 5]
        rows.append((d.isoformat(), _nums_str(nums), _bonus_for(nums), (i % 10) + 1))
        d += timedelta(days=7)
    for i in range(60):
        nums = [(i * 6 + j) % 27 + 6 for j in range(6)]
        rows.append((d.isoformat(), _nums_str(nums), _bonus_for(nums), (i % 10) + 1))
        d += timedelta(days=7)
    _make_db(tmp_path, rows)
    monkeypatch.chdir(tmp_path)
    return rows


@pytest.fixture
def simple_db(tmp_path, monkeypatch):
    """Plain valid history covering all 40 numbers."""
    rows = []
    d = date(2015, 1, 3)
    for i in range(80):
        nums = [(i * 6 + j) % 40 + 1 for j in range(6)]
        rows.append((d.isoformat(), _nums_str(nums), _bonus_for(nums), (i % 10) + 1))
        d += timedelta(days=7)
    _make_db(tmp_path, rows)
    monkeypatch.chdir(tmp_path)
    return tmp_path


# ---------------------------------------------------------------------------
# AppTest helpers
# ---------------------------------------------------------------------------
def _by_label(elements, label: str):
    for el in elements:
        if el.label == label:
            return el
    raise AssertionError(f"widget with label {label!r} not found")


def _boot() -> AppTest:
    at = AppTest.from_file(APP_PATH, default_timeout=60)
    at.run()
    assert not at.exception, [str(e.value) for e in at.exception]
    return at


def _generate(
    at: AppTest,
    *,
    strategy: str | None = None,
    include: str | None = None,
    pool_size: int | None = None,
    guarantee: str | None = None,
    seed: int | None = None,
) -> AppTest:
    if pool_size is not None:
        _by_label(at.slider, "Pool size").set_value(pool_size)
    if strategy is not None:
        _by_label(at.selectbox, "Pool strategy").set_value(strategy)
    if include is not None:
        _by_label(at.text_input, "Force-include numbers (comma-separated)").set_value(include)
    if guarantee is not None:
        _by_label(at.selectbox, "Guarantee level").set_value(guarantee)
    _by_label(at.toggle, "Run Monte-Carlo verification").set_value(False)
    if seed is not None:
        random.seed(seed)
    _by_label(at.button, "🚀 Generate Wheel").click().run()
    assert not at.exception, [str(e.value) for e in at.exception]
    return at


def _pool(at: AppTest) -> list[int] | None:
    for info in at.info:
        m = re.search(r"Pool: (\[[^\]]*\])", info.value)
        if m:
            return ast.literal_eval(m.group(1))
    return None


def _tickets(at: AppTest) -> list[list[int]] | None:
    for df_el in at.dataframe:
        df = df_el.value
        if "Numbers" in getattr(df, "columns", []):
            return [[int(x) for x in s.split()] for s in df["Numbers"]]
    return None


def _hot_caption(at: AppTest) -> str | None:
    for c in at.caption:
        if c.value.startswith("Hot Powerball:"):
            return c.value
    return None


# ---------------------------------------------------------------------------
# C1 — Hot Powerball era validity
# ---------------------------------------------------------------------------
class TestHotPowerball:
    def test_hot_pb_excludes_pre_launch_zero(self, hot_db):
        at = _boot()
        _by_label(at.radio, "Powerball").set_value("Hot number").run()
        cap = _hot_caption(at)
        assert cap is not None, "Hot Powerball caption missing"
        assert "**0**" not in cap, f"pre-launch pb=0 leaked into Hot Powerball: {cap}"
        assert "**5**" in cap, f"expected era-valid mode PB 5, got: {cap}"

    def test_hot_pb_no_valid_history_shows_no_data(self, all_zero_db):
        at = _boot()
        _by_label(at.radio, "Powerball").set_value("Hot number").run()
        cap = _hot_caption(at)
        assert cap is not None
        assert "no data" in cap.lower(), f"expected 'no data', got: {cap}"
        assert "**0**" not in cap

    def test_hot_pb_missing_db_shows_no_data_not_random(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)  # no data/lotto.db at all
        at = _boot()
        _by_label(at.radio, "Powerball").set_value("Hot number").run()
        cap = _hot_caption(at)
        assert cap is not None
        assert "no data" in cap.lower(), f"missing DB must show 'no data', got: {cap}"

    def test_hot_pb_none_renders_dash_in_tickets(self, all_zero_db):
        at = _boot()
        _by_label(at.radio, "Powerball").set_value("Hot number")
        at = _generate(at, strategy="random", pool_size=8, guarantee="3 if 3", seed=1)
        tickets = _tickets(at)
        assert tickets, "tickets should still render with no PB data"
        for df_el in at.dataframe:
            df = df_el.value
            if "PB" in getattr(df, "columns", []):
                assert all(v == "—" for v in df["PB"]), "None PB must render '—', never 0/None"


# ---------------------------------------------------------------------------
# C2 — Cold strategy must not degenerate to random
# ---------------------------------------------------------------------------
class TestColdStrategy:
    def test_cold_differs_from_random_under_same_seed(self, skew_db):
        cold = _generate(
            _boot(), strategy="cold", pool_size=10, guarantee="3 if 3", seed=123
        )
        rand = _generate(
            _boot(), strategy="random", pool_size=10, guarantee="3 if 3", seed=123
        )
        cold_pool, rand_pool = _pool(cold), _pool(rand)
        assert cold_pool is not None and rand_pool is not None
        assert cold_pool != rand_pool, (
            f"cold degenerated to random under seed 123: {cold_pool}"
        )

    def test_cold_picks_least_frequent_era_valid_numbers(self, skew_db):
        rows = skew_db
        freq: Counter[int] = Counter()
        for _d, nums_str, _b, _pb in rows:
            freq.update(int(x) for x in nums_str.split(","))
        expected = sorted(sorted(range(1, 41), key=lambda n: (freq.get(n, 0), n))[:10])
        at = _generate(_boot(), strategy="cold", pool_size=10, guarantee="3 if 3", seed=123)
        assert _pool(at) == expected

    def test_cold_deterministic_across_seeds(self, skew_db):
        a = _generate(_boot(), strategy="cold", pool_size=10, guarantee="3 if 3", seed=1)
        b = _generate(_boot(), strategy="cold", pool_size=10, guarantee="3 if 3", seed=999)
        assert _pool(a) == _pool(b)

    def test_cold_full_history_all_numbers_seen(self, simple_db):
        """Every number appeared >=1 time: cold must STILL pick least-frequent,
        not fall back to random (the original root cause)."""
        at = _generate(_boot(), strategy="cold", pool_size=10, guarantee="3 if 3", seed=7)
        pool = _pool(at)
        assert pool is not None and len(pool) == 10
        rand = _generate(_boot(), strategy="random", pool_size=10, guarantee="3 if 3", seed=7)
        assert pool != _pool(rand)


# ---------------------------------------------------------------------------
# C3 — Force-include dedupe + validation
# ---------------------------------------------------------------------------
class TestForceInclude:
    def test_duplicate_include_deduped_no_duplicate_mains(self, simple_db):
        at = _generate(
            _boot(), include="7,7", pool_size=8, strategy="random", guarantee="3 if 3", seed=7
        )
        pool = _pool(at)
        assert pool is not None, "generation should proceed with deduped input"
        assert len(pool) == len(set(pool)) == 8, f"duplicate leaked into pool: {pool}"
        assert pool.count(7) == 1
        tickets = _tickets(at)
        assert tickets
        for t in tickets:
            assert len(t) == 6 and len(set(t)) == 6, f"duplicate mains in ticket: {t}"
            assert all(1 <= n <= 40 for n in t)

    def test_out_of_range_include_errors_and_stops(self, simple_db):
        at = _boot()
        _by_label(at.text_input, "Force-include numbers (comma-separated)").set_value("7,41")
        _by_label(at.toggle, "Run Monte-Carlo verification").set_value(False)
        _by_label(at.button, "🚀 Generate Wheel").click().run()
        assert any("41" in e.value for e in at.error), "expected clear range error"
        assert _pool(at) is None, "generation must not proceed on invalid input"

    def test_non_numeric_include_errors_and_stops(self, simple_db):
        at = _boot()
        _by_label(at.text_input, "Force-include numbers (comma-separated)").set_value("7,abc")
        _by_label(at.toggle, "Run Monte-Carlo verification").set_value(False)
        _by_label(at.button, "🚀 Generate Wheel").click().run()
        assert at.error, "non-numeric input must show a clear st.error"
        assert _pool(at) is None

    def test_too_many_includes_errors(self, simple_db):
        at = _generate(
            _boot(), include="1,2,3,4,5,6,7", pool_size=6, guarantee="3 if 3", seed=3
        )
        assert any("force-include" in e.value.lower() for e in at.error)
        assert _pool(at) is None

    def test_exclude_still_wins_over_include(self, simple_db):
        at = _boot()
        _by_label(at.text_input, "Force-include numbers (comma-separated)").set_value("7")
        _by_label(at.text_input, "Exclude numbers (comma-separated)").set_value("7")
        at = _generate(at, pool_size=8, strategy="random", guarantee="3 if 3", seed=5)
        pool = _pool(at)
        assert pool is not None and 7 not in pool


# ---------------------------------------------------------------------------
# Valid UI path unchanged
# ---------------------------------------------------------------------------
class TestValidPath:
    def test_default_generation_still_works(self, simple_db):
        at = _generate(_boot(), seed=42)  # defaults: pool 10, random, 4 if 4, PB None
        assert not at.error
        pool = _pool(at)
        assert pool is not None and len(pool) == len(set(pool)) == 10
        tickets = _tickets(at)
        assert tickets
        for t in tickets:
            assert len(t) == 6 and len(set(t)) == 6
            assert all(1 <= n <= 40 for n in t)
            assert set(t) <= set(pool)

    def test_hot_strategy_generation_still_works(self, simple_db):
        at = _generate(_boot(), strategy="hot", pool_size=10, guarantee="3 if 3", seed=42)
        assert not at.error
        pool = _pool(at)
        assert pool is not None and len(pool) == 10
