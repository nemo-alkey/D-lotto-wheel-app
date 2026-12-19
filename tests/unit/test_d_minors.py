"""Batch D — Minors regression (audit 2026-12-15, m1-m18).

Lightweight-import tests only: modules that pull sklearn (main.py) are
exercised via subprocess in test_d_cli_ui.py so the baseline warning count
is unchanged. All DB work uses temp databases / read-only connections.
"""

from __future__ import annotations

import io
import json
import random
import sqlite3
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest

import abbreviated_wheel_core as core
import albert_analysis
import compare_guarantees
import data_io
import data_pipeline
import ga_optimizer
import lotto_wheels
import predictions
import steps.frequency as freq_step
import wheel_generator
from backtest import _bootstrap_ci, simulate_bonus_ev, simulate_strike_ev
from pipeline import DataPipeline
from settings import settings as app_settings

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _make_draws_db(path: Path, rows) -> Path:
    """rows: (draw_id, draw_date, numbers_str, bonus, pb)."""
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE draws (draw_id INTEGER PRIMARY KEY, draw_date TEXT NOT NULL UNIQUE, "
        "numbers TEXT NOT NULL, bonus INTEGER NOT NULL, powerball INTEGER NOT NULL, "
        "draw_number INTEGER, rule_era TEXT)"
    )
    conn.executemany(
        "INSERT INTO draws (draw_id, draw_date, numbers, bonus, powerball) VALUES (?,?,?,?,?)",
        rows,
    )
    conn.commit()
    conn.close()
    return path


def _nums_str(nums) -> str:
    return ",".join(str(n) for n in sorted(nums))


def _bonus_for(nums) -> int:
    return next(n for n in range(1, 41) if n not in nums)


@pytest.fixture
def temp_engine(tmp_path, monkeypatch):
    """Point database_engine at a temp DB (settings singleton included)."""
    import database_engine

    db = tmp_path / "engine.db"
    url = f"sqlite:///{db}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr("settings.settings.database_url", url, raising=False)
    database_engine.reset_engine()
    yield db
    database_engine.reset_engine()


def _history(n=40, pb=5):
    draws = []
    d = date(2015, 1, 3)
    for i in range(n):
        nums = sorted((i * 6 + j) % 40 + 1 for j in range(6))
        draws.append((nums, pb, _bonus_for(nums), d.isoformat()))
        d += timedelta(days=7)
    return draws


# ---------------------------------------------------------------------------
# m4 — bonus gaps must use chronological (date) rank, not draw_id
# ---------------------------------------------------------------------------
class TestM4BonusGapOrdering:
    def test_gap_uses_date_rank_not_draw_id(self, tmp_path):
        # draw_id order is the REVERSE of date order (import surrogate).
        rows = []
        d = date(2020, 1, 4)
        for i in range(6):
            nums = [1, 2, 3, 4, 5, 6]
            bonus = 10 + i  # bonus 10 oldest ... 15 newest
            rows.append((6 - i, d.isoformat(), _nums_str(nums), bonus, 5))
            d += timedelta(days=7)
        db = _make_draws_db(tmp_path / "gaps.db", rows)
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        stats = {s["number"]: s for s in lotto_wheels.get_bonus_stats(conn)}
        conn.close()
        # Newest draw (bonus 15) gap 0; oldest (bonus 10) gap 5.
        assert stats[15]["gap"] == 0
        assert stats[10]["gap"] == 5
        assert stats[11]["gap"] == 4
        # Never-drawn bonus -> gap "N/A" (existing convention)
        assert stats[20]["gap"] == "N/A"


# ---------------------------------------------------------------------------
# m5 — dead uniform "Markov" placeholder removed; real markov docstring era-aware
# ---------------------------------------------------------------------------
class TestM5MarkovPlaceholder:
    def test_uniform_placeholder_removed(self):
        assert not hasattr(lotto_wheels, "markov_probs"), (
            "uniform placeholder masquerading as Markov must be removed"
        )

    def test_predictions_markov_docstring_era_aware(self):
        doc = predictions.markov.__doc__ or ""
        assert "10×10" not in doc and "10x10" not in doc


# ---------------------------------------------------------------------------
# m6 — check_all_wheels default must not silently disable bonus upgrades
# ---------------------------------------------------------------------------
class TestM6CheckAllWheelsBonus:
    @pytest.fixture(autouse=True)
    def _offline_payouts(self, monkeypatch):
        import prize_calculator

        monkeypatch.setattr(prize_calculator, "fetch_payouts", lambda *a, **k: {})

    def test_default_matches_actual_per_ticket_bonus(self):
        tickets, wheel_pb = lotto_wheels.WHEELS["single1"]
        draw_nums = sorted(tickets[0])
        # bonus present in some OTHER ticket but not in the draw (legal draw)
        draw_set = set(draw_nums)
        bonus = next(
            n for t in tickets[1:] for n in t if n not in draw_set
        )
        pb = wheel_pb  # PB hit for the wheel
        default = lotto_wheels.check_all_wheels(draw_nums, pb, bonus, "2024-06-01")
        forced_off = lotto_wheels.check_all_wheels(
            draw_nums, pb, bonus, "2024-06-01", bonus_matched=False
        )
        forced_on = lotto_wheels.check_all_wheels(
            draw_nums, pb, bonus, "2024-06-01", bonus_matched=True
        )
        d = next(r for r in default if r["Wheel"] == "single1")
        off = next(r for r in forced_off if r["Wheel"] == "single1")
        on = next(r for r in forced_on if r["Wheel"] == "single1")
        # Default must reflect REAL per-ticket bonus matches: not the silent
        # all-off behaviour, and not the blanket all-on override either.
        assert d["Total Prize"] != off["Total Prize"] or d["Division Breakdown"] != off["Division Breakdown"]
        assert d["Total Prize"] <= on["Total Prize"]


# ---------------------------------------------------------------------------
# m7 — avg_prize denominator consistent across modes (fixed in C3; regression)
# ---------------------------------------------------------------------------
class TestM7AvgPrizeDenominator:
    @pytest.fixture(autouse=True)
    def _offline_payouts(self, monkeypatch):
        import prize_calculator

        monkeypatch.setattr(prize_calculator, "fetch_payouts", lambda *a, **k: {})

    @pytest.mark.parametrize("pool_mode", [True, False])
    def test_avg_prize_per_sim_both_modes(self, pool_mode):
        tickets = lotto_wheels.WHEELS["single1"][0]
        r = simulate_bonus_ev(
            tickets, num_sims=3000, seed=11, use_pool_allocation=pool_mode
        )
        assert abs(r["avg_prize_with"] - r["ev_with_bonus"]) <= 0.011
        assert abs(r["avg_prize_without"] - r["ev_without_bonus"]) <= 0.011


# ---------------------------------------------------------------------------
# m8 — corrupt rows must be logged, not silently dropped
# ---------------------------------------------------------------------------
class TestM8CorruptRowLogging:
    def test_load_draws_logs_corrupt_row(self, temp_engine, caplog):
        import database_engine

        rows = [
            (1, "2015-01-03", "1,2,3,4,5,6", 7, 5),
            (2, "2015-01-10", "garbage", 7, 5),
        ]
        _make_draws_db(temp_engine, rows)
        with caplog.at_level("WARNING"):
            draws = lotto_wheels.load_draws()
        assert len(draws) == 1
        assert any("2015-01-10" in r.message for r in caplog.records), (
            "dropped corrupt row must be logged"
        )

    def test_fetch_all_draws_logs_corrupt_row(self, temp_engine, caplog):
        import database

        rows = [
            (1, "2015-01-03", "1,2,3,4,5,6", 7, 5),
            (2, "2015-01-10", "bad,row", 7, 5),
        ]
        _make_draws_db(temp_engine, rows)
        with caplog.at_level("WARNING"):
            draws = database.fetch_all_draws()
        assert len(draws) == 1
        assert any("2015-01-10" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# m9 — save_current_ticket validates and writes atomically
# ---------------------------------------------------------------------------
class TestM9SaveCurrentTicket:
    @pytest.fixture(autouse=True)
    def _tmp_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(data_io, "CURRENT_TICKET_FILE", str(tmp_path / "ticket.json"))

    def test_valid_ticket_saved(self):
        ticket = [{"line": [1, 2, 3, 4, 5, 6], "powerball": 7}]
        data_io.save_current_ticket(ticket)
        data = json.loads(Path(data_io.CURRENT_TICKET_FILE).read_text())
        assert data["current_ticket"] == ticket

    @pytest.mark.parametrize(
        "bad",
        [
            {"line": [1, 2, 3, 4, 5], "powerball": 7},  # too few
            {"line": [1, 2, 3, 4, 5, 6, 7], "powerball": 7},  # too many
            {"line": [1, 1, 3, 4, 5, 6], "powerball": 7},  # duplicate
            {"line": [0, 2, 3, 4, 5, 6], "powerball": 7},  # out of range
            {"line": [1, 2, 3, 4, 5, 41], "powerball": 7},  # out of range
            {"line": [1, 2, 3, 4, 5, 6], "powerball": 0},  # PB 0
            {"line": [1, 2, 3, 4, 5, 6], "powerball": 15},  # PB > 14
        ],
    )
    def test_invalid_ticket_rejected(self, bad):
        with pytest.raises(ValueError):
            data_io.save_current_ticket([bad])

    def test_atomic_write_keeps_old_file_on_failure(self, monkeypatch):
        ticket = [{"line": [1, 2, 3, 4, 5, 6], "powerball": 7}]
        data_io.save_current_ticket(ticket)
        old = Path(data_io.CURRENT_TICKET_FILE).read_text()

        def _boom(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(data_io.json, "dump", _boom)
        with pytest.raises(OSError):
            data_io.save_current_ticket([{"line": [7, 8, 9, 10, 11, 12], "powerball": 3}])
        assert Path(data_io.CURRENT_TICKET_FILE).read_text() == old


# ---------------------------------------------------------------------------
# m10 — fetch_latest era-validates and returns a distinguishable result
# ---------------------------------------------------------------------------
class TestM10FetchLatest:
    @pytest.fixture(autouse=True)
    def _no_notify(self, monkeypatch):
        monkeypatch.setattr(data_pipeline.DataFetcher, "_notify_new_draw", lambda *a: None)

    def _fetcher(self, monkeypatch, draw):
        f = data_pipeline.DataFetcher()
        monkeypatch.setattr(f, "fetch", lambda *a, **k: draw)
        return f

    def test_insert_returns_draw_with_id(self, temp_engine, monkeypatch):
        _make_draws_db(temp_engine, [])
        draw = {
            "draw_date": "2026-10-14",
            "numbers": [1, 2, 3, 4, 5, 6],
            "bonus": 7,
            "powerball": 9,
        }
        f = self._fetcher(monkeypatch, draw)
        result = f.fetch_latest()
        assert result is not None, "success must be distinguishable from failure"
        assert result["draw_date"] == "2026-10-14"
        assert result["draw_id"] is not None
        assert result["status"] == "inserted"

    def test_existing_draw_reported(self, temp_engine, monkeypatch):
        _make_draws_db(
            temp_engine, [(1, "2026-10-14", "1,2,3,4,5,6", 7, 9)]
        )
        draw = {
            "draw_date": "2026-10-14",
            "numbers": [1, 2, 3, 4, 5, 6],
            "bonus": 7,
            "powerball": 9,
        }
        f = self._fetcher(monkeypatch, draw)
        result = f.fetch_latest()
        assert result is not None
        assert result["status"] == "exists"

    def test_era_invalid_pb_rejected(self, temp_engine, monkeypatch):
        _make_draws_db(temp_engine, [])
        draw = {
            "draw_date": "2020-01-01",  # pre-change era: PB max 10
            "numbers": [1, 2, 3, 4, 5, 6],
            "bonus": 7,
            "powerball": 14,
        }
        f = self._fetcher(monkeypatch, draw)
        assert f.fetch_latest() is None
        conn = sqlite3.connect(f"file:{temp_engine}?mode=ro", uri=True)
        assert conn.execute("SELECT COUNT(*) FROM draws").fetchone()[0] == 0
        conn.close()

    def test_fetch_failure_returns_none(self, temp_engine, monkeypatch):
        _make_draws_db(temp_engine, [])
        f = self._fetcher(monkeypatch, None)
        assert f.fetch_latest() is None


# ---------------------------------------------------------------------------
# m11 — guarantee parser rejects extra parts
# ---------------------------------------------------------------------------
class TestM11GuaranteeParse:
    @pytest.mark.parametrize("bad", ["4 if 4 if 4", "3 if 3 if 3 if 3"])
    def test_extra_parts_rejected(self, bad):
        with pytest.raises(ValueError):
            wheel_generator._parse_guarantee(bad)
        with pytest.raises(ValueError):
            wheel_generator.generate_abbreviated_wheel(list(range(1, 11)), bad)

    def test_valid_still_parses(self):
        assert wheel_generator._parse_guarantee("4 if 5") == (4, 5)


# ---------------------------------------------------------------------------
# m12 — frequency step accepts numpy ints; pb=0 pre-launch not "invalid"
# ---------------------------------------------------------------------------
class TestM12FrequencyStep:
    def test_numpy_ints_counted(self):
        p = DataPipeline()
        draws = [
            {
                "numbers": [np.int64(n) for n in (1, 2, 3, 4, 5, 6)],
                "powerball": np.int64(5),
                "draw_date": "2026-10-01",
            }
            for _ in range(10)
        ]
        p.add_data("historical_data", draws)
        freq_step.analyze_number_frequency(p)
        nf = p.get_data("number_frequency")
        assert nf[0] > 1 / 40, "numpy-int main numbers must be counted"
        pf = p.get_data("powerball_frequency")
        assert pf[4] > 1 / len(pf), "numpy-int powerball must be counted"

    def test_pre_launch_pb_zero_not_logged_invalid(self, caplog):
        p = DataPipeline()
        draws = [
            {
                "numbers": [1, 2, 3, 4, 5, 6],
                "powerball": 0,
                "draw_date": "1990-01-06",
            }
            for _ in range(5)
        ]
        p.add_data("historical_data", draws)
        with caplog.at_level("WARNING"):
            freq_step.analyze_number_frequency(p)
        assert not any("Invalid powerball" in r.message for r in caplog.records)

    def test_docstring_shapes_era_aware(self):
        doc = freq_step.analyze_number_frequency.__doc__ or ""
        assert "shape (10,)" not in doc
        assert "shape (50,)" not in doc


# ---------------------------------------------------------------------------
# m13 — seed propagation across ALL RNG paths
# ---------------------------------------------------------------------------
class TestM13SeedPropagation:
    def test_weighted_random_seeded_reproducible(self):
        h = _history()
        random.seed(9)
        r1 = predictions.weighted_random(h)
        random.seed(9)
        r2 = predictions.weighted_random(h)
        assert r1 == r2

    def test_pattern_seeded_reproducible(self):
        h = _history()
        random.seed(9)
        r1 = predictions.pattern(h)
        random.seed(9)
        r2 = predictions.pattern(h)
        assert r1 == r2

    def test_heuristic_wheel_seeded_reproducible(self):
        pool = list(range(1, 23))
        random.seed(3)
        t1, _ = wheel_generator.generate_abbreviated_wheel(pool, "4 if 4", max_tickets=10)
        random.seed(3)
        t2, _ = wheel_generator.generate_abbreviated_wheel(pool, "4 if 4", max_tickets=10)
        assert t1 == t2

    def test_ga_local_rng_seeded(self, tmp_path):
        db = _make_draws_db(tmp_path / "ga.db", [])
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        a = ga_optimizer.WheelOptimizerGA(conn, seed=5)
        b = ga_optimizer.WheelOptimizerGA(conn, seed=5)
        assert [a._random_individual() for _ in range(6)] == [
            b._random_individual() for _ in range(6)
        ]
        conn.close()

    def test_ga_evolution_seeded_reproducible(self, tmp_path, monkeypatch):
        db = _make_draws_db(tmp_path / "ga.db", [])
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        # Deterministic fitness so the test exercises the RNG-driven evolution
        # (selection/crossover/mutation) without expensive wheel builds.
        monkeypatch.setattr(
            ga_optimizer.WheelOptimizerGA,
            "_fitness",
            lambda self, ind: float(ind["pool_size"]) + ind["positive_ratio"],
        )
        results = []
        for _ in range(2):
            ga = ga_optimizer.WheelOptimizerGA(
                conn, population_size=6, generations=3, quick=True, seed=17
            )
            results.append(ga.evolve())
        conn.close()
        assert results[0]["best_individual"] == results[1]["best_individual"]
        assert results[0]["history"] == results[1]["history"]

    def test_ga_zero_population_clear_error(self, tmp_path):
        db = _make_draws_db(tmp_path / "ga.db", [])
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        with pytest.raises(ValueError, match="population"):
            ga_optimizer.WheelOptimizerGA(conn, population_size=0)
        conn.close()

    def test_main_optimize_wheel_passes_seed(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        assert "seed=args.seed" in source, "main.py must pass --seed to the GA"

    def test_strike_sim_seeded(self):
        r1 = simulate_strike_ev([1, 2, 3, 4], num_sims=500, seed=4)
        r2 = simulate_strike_ev([1, 2, 3, 4], num_sims=500, seed=4)
        assert r1 == r2

    def test_bootstrap_ci_seeded(self):
        data = [float(i % 7) for i in range(30)]
        assert _bootstrap_ci(data, n_resamples=200, seed=4) == _bootstrap_ci(
            data, n_resamples=200, seed=4
        )


# ---------------------------------------------------------------------------
# m14 — pos/neg threshold unified between lotto_wheels and albert_analysis
# ---------------------------------------------------------------------------
class TestM14ThresholdConsistency:
    def test_boundary_count_classified_same(self, tmp_path):
        # max_freq=2 -> threshold=1; numbers 7..12 have count==1 (boundary).
        draws = [
            ([1, 2, 3, 4, 5, 6], 5, 7, "2024-01-06"),
            ([1, 2, 3, 4, 5, 6], 5, 7, "2024-01-13"),
            ([7, 8, 9, 10, 11, 12], 5, 13, "2024-01-20"),
        ]
        pos, neg, _ = lotto_wheels.positive_negative_split(draws, last_n=30)
        db = _make_draws_db(
            tmp_path / "pn.db",
            [
                (i + 1, d, _nums_str(nums), b, pb)
                for i, (nums, pb, b, d) in enumerate(draws)
            ],
        )
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        albert = albert_analysis.classify_numbers(conn, window_draws=30)
        conn.close()
        for n in range(7, 13):
            assert (n in pos) == (n in albert["positive"]), (
                f"boundary number {n} classified differently: "
                f"lotto_wheels pos={n in pos}, albert pos={n in albert['positive']}"
            )


# ---------------------------------------------------------------------------
# m15 — conftest fixture must represent pre-era pb=0 draws
# ---------------------------------------------------------------------------
class TestM15FixtureEra:
    def test_fixture_accepts_pre_launch_pb_zero(self, db_connection):
        db_connection.execute(
            "INSERT INTO draws (draw_number, draw_date, numbers, bonus, powerball, rule_era) "
            "VALUES (1, '1990-01-06', '1,2,3,4,5,6', 7, 0, 'pre_2026_09_16')"
        )
        row = db_connection.execute(
            "SELECT powerball FROM draws WHERE draw_date='1990-01-06'"
        ).fetchone()
        assert row[0] == 0


# ---------------------------------------------------------------------------
# m16 — single source of truth for line cost; PB surcharge honored
# ---------------------------------------------------------------------------
class TestM16CostUnification:
    def test_settings_canonical_costs(self):
        assert app_settings.ticket_cost == 1.50
        assert app_settings.lotto_only_ticket_cost == 0.70
        assert app_settings.ticket_cost > app_settings.lotto_only_ticket_cost

    def test_lotto_wheels_uses_settings_cost(self):
        source = (ROOT / "lotto_wheels.py").read_text(encoding="utf-8")
        assert "x $1.50" not in source, "hardcoded cost must come from settings"

    def test_compare_guarantees_pb_surcharge(self, tmp_path, monkeypatch, capsys):
        rows = []
        d = date(2015, 1, 3)
        for i in range(60):
            nums = [(i * 6 + j) % 40 + 1 for j in range(6)]
            rows.append((i + 1, d.isoformat(), _nums_str(nums), _bonus_for(nums), 5))
            d += timedelta(days=7)
        db = _make_draws_db(tmp_path / "cg.db", rows)
        monkeypatch.setattr(compare_guarantees, "DB_PATH", db)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(
            "sys.argv",
            ["compare_guarantees.py", "--numbers", "1,2,3,4,5,6,7,8",
             "--guarantees", "3 if 3", "--powerball", "5", "--output-dir", str(tmp_path)],
        )
        compare_guarantees.main()
        capsys.readouterr()
        # cost must use the full Lotto+Powerball line price when a PB is played
        import re

        wheel_file = next(tmp_path.glob("wheel_abbrev_3if3_pool8.txt"))
        text = wheel_file.read_text()
        n_tickets = int(re.search(r"Tickets: (\d+)", text).group(1))
        expected = n_tickets * app_settings.ticket_cost
        assert f"Cost per draw: ${expected:.2f}" in text


# ---------------------------------------------------------------------------
# m17 — bonus_hotzone_coverage rejects non-positive lookback
# ---------------------------------------------------------------------------
class TestM17LookbackValidation:
    @pytest.mark.parametrize("lookback", [0, -1, -50])
    def test_non_positive_lookback_raises(self, tmp_path, lookback):
        db = _make_draws_db(
            tmp_path / "hz.db", [(1, "2024-01-06", "1,2,3,4,5,6", 7, 5)]
        )
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        with pytest.raises(ValueError):
            wheel_generator.bonus_hotzone_coverage([(1, 2, 3, 4, 5, 6)], conn, lookback=lookback)
        conn.close()

    def test_valid_lookback_still_works(self, tmp_path):
        db = _make_draws_db(
            tmp_path / "hz.db", [(1, "2024-01-06", "1,2,3,4,5,6", 7, 5)]
        )
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        pct, hot, hits = wheel_generator.bonus_hotzone_coverage(
            [(1, 2, 3, 4, 5, 7)], conn, lookback=10
        )
        conn.close()
        assert hot == [7] and hits == [7]
        assert pct == pytest.approx(16.7)  # 1 of 6 pool numbers in the hot zone


# ---------------------------------------------------------------------------
# m18 — lucky_dip docstring matches the actual attempt budget
# ---------------------------------------------------------------------------
class TestM18LuckyDipDocstring:
    def test_docstring_matches_5000_attempts(self):
        doc = lotto_wheels.lucky_dip.__doc__ or ""
        assert "5000" in doc
        assert "1000 attempts" not in doc


# ---------------------------------------------------------------------------
# CLI strategy anchor — compare_guarantees honors hot/cold/balanced (no
# silent degeneration to uniform random), reusing the Batch C core.
# ---------------------------------------------------------------------------
class TestCliStrategyHonored:
    @pytest.fixture
    def skew_db(self, tmp_path, monkeypatch):
        rows = []
        d = date(2010, 1, 2)
        for i in range(8):
            nums = [33 + i, 1, 2, 3, 4, 5]
            rows.append((i + 1, d.isoformat(), _nums_str(nums), _bonus_for(nums), 5))
            d += timedelta(days=7)
        for i in range(60):
            nums = [(i * 6 + j) % 27 + 6 for j in range(6)]
            rows.append((9 + i, d.isoformat(), _nums_str(nums), _bonus_for(nums), 5))
            d += timedelta(days=7)
        db = _make_draws_db(tmp_path / "skew.db", rows)
        monkeypatch.setattr(compare_guarantees, "DB_PATH", db)
        return rows

    def _pool_for(self, strategy, seed, monkeypatch, capsys, tmp_path):
        monkeypatch.setattr(
            "sys.argv",
            ["compare_guarantees.py", "--pool-size", "10", "--strategy", strategy,
             "--seed", str(seed), "--guarantees", "3 if 3", "--output-dir", str(tmp_path)],
        )
        compare_guarantees.main()
        out = capsys.readouterr().out
        import ast
        import re

        m = re.search(r"COMPARING GUARANTEES FOR POOL: (\[[^\]]*\])", out)
        assert m, out
        return ast.literal_eval(m.group(1))

    def test_cold_not_random_under_seed(self, skew_db, monkeypatch, capsys, tmp_path):
        cold = self._pool_for("cold", 123, monkeypatch, capsys, tmp_path)
        rand = self._pool_for("random", 123, monkeypatch, capsys, tmp_path)
        assert cold != rand, "cold degenerated to random"

    def test_cold_least_frequent(self, skew_db, monkeypatch, capsys, tmp_path):
        from collections import Counter

        freq = Counter()
        for _id, _d, nums_str, _b, _pb in skew_db:
            freq.update(int(x) for x in nums_str.split(","))
        expected = sorted(sorted(range(1, 41), key=lambda n: (freq.get(n, 0), n))[:10])
        cold = self._pool_for("cold", 123, monkeypatch, capsys, tmp_path)
        assert cold == expected

    def test_hot_most_frequent(self, skew_db, monkeypatch, capsys, tmp_path):
        from collections import Counter

        freq = Counter()
        for _id, _d, nums_str, _b, _pb in skew_db:
            freq.update(int(x) for x in nums_str.split(","))
        expected = sorted(sorted(range(1, 41), key=lambda n: (-freq.get(n, 0), n))[:10])
        hot = self._pool_for("hot", 123, monkeypatch, capsys, tmp_path)
        assert hot == expected

    def test_invalid_include_graceful_error(self, skew_db, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "sys.argv",
            ["compare_guarantees.py", "--pool-size", "8", "--include", "7,41",
             "--guarantees", "3 if 3", "--output-dir", str(tmp_path)],
        )
        with pytest.raises(SystemExit) as exc:
            compare_guarantees.main()
        assert exc.value.code == 1
