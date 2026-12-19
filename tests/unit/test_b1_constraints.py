"""B1 regression tests — generation/constraint path (audit M4, M5, M9-partial, M11).

M4: wheel_generator pool validation; guarantees never silently dropped under
    sum_range / max_bonus_coverage / ticket cap (explicit partial-coverage
    warning); heuristic wheels never labelled "guaranteed"; prefer_numbers
    never silently drops user numbers.
M5: generate_ticket's fallback obeys the SAME hard overlap/PB/block/sum caps
    as the normal path, across multiple seeds; unsatisfiable constraints raise
    explicitly instead of emitting a violating ticket.
M9 (partial): sum_range no longer crashes on empty/short history — explicit
    full-range default; trim uses len(recent).
M11: substitute_numbers rejects out-of-range / duplicate / non-int user
    numbers (covered in tests/unit/test_bluskov_wheels.py::TestSubstituteNumbers).

Pure unit tests — no DB access (save_current_ticket stubbed).
"""

from __future__ import annotations

import itertools
from collections import Counter

import numpy as np
import pytest

import lotto_wheels
import steps.generate_ticket as gt
from pipeline import DataPipeline
from wheel_generator import generate_abbreviated_wheel


def _mkdraw(nums, pb=5, bonus=7, date="2026-01-03"):
    return (nums, pb, bonus, date)


def _uncovered(tickets, pool, trigger):
    ts = [set(t) for t in tickets]
    return [c for c in itertools.combinations(pool, trigger) if not any(set(c) <= s for s in ts)]


class TestM4PoolValidation:
    @pytest.mark.parametrize(
        "pool",
        [
            [0, 41, 42, 43, 44, 45, 46],
            [-1, 2, 3, 4, 5, 6],
            [1, 2, 3, 4, 5, 99],
            [1, 2, 3, 4, 5, "7"],
            [1, 2, 3, 4, 5, 7.5],
            [1, 2, 3, 4, 5, True],
            [1, 2, 3, 4, 5, None],
        ],
    )
    def test_invalid_pool_raises_value_error(self, pool) -> None:
        with pytest.raises(ValueError):
            generate_abbreviated_wheel(pool, "4 if 4")

    def test_dedup_and_small_pool_behavior_unchanged(self) -> None:
        tickets, desc = generate_abbreviated_wheel([8, 3, 5, 3, 1, 8, 2, 4, 6, 7, 5], "4 if 4")
        assert tickets and "8" in desc
        tickets, desc = generate_abbreviated_wheel([1, 2, 3], "4 if 4")
        assert tickets == [] and desc


class TestM4GuaranteeHonesty:
    def test_sum_range_partial_coverage_is_explicit(self) -> None:
        """Probe case: pool 1-10, sum_range (30,36) leaves triggers uncovered."""
        pool = list(range(1, 11))
        tickets, desc = generate_abbreviated_wheel(pool, "4 if 4", sum_range=(30, 36))
        unc = _uncovered(tickets, pool, 4)
        if unc:
            assert "uncovered" in desc.lower(), f"silent guarantee drop: {desc}"
            assert "WARNING" in desc
        else:
            assert "WARNING" not in desc

    def test_max_bonus_coverage_no_silent_early_stop(self) -> None:
        """Probe case: sum_range (30,40), max_tickets 50, bonus mode."""
        pool = list(range(1, 11))
        tickets, desc = generate_abbreviated_wheel(
            pool, "4 if 4", max_bonus_coverage=True, sum_range=(30, 40), max_tickets=50
        )
        unc = _uncovered(tickets, pool, 4)
        if unc:
            assert "uncovered" in desc.lower(), f"silent early-stop: {desc}"

    def test_ticket_cap_partial_coverage_is_explicit(self) -> None:
        pool = list(range(1, 13))
        tickets, desc = generate_abbreviated_wheel(pool, "4 if 4", max_tickets=3)
        assert len(tickets) <= 3
        unc = _uncovered(tickets, pool, 4)
        if unc:
            assert "uncovered" in desc.lower()

    def test_bonus_mode_full_cover_when_possible(self) -> None:
        pool = list(range(1, 11))
        tickets, desc = generate_abbreviated_wheel(pool, "4 if 4", max_bonus_coverage=True)
        assert _uncovered(tickets, pool, 4) == []
        assert "WARNING" not in desc

    def test_heuristic_not_labelled_guaranteed(self) -> None:
        tickets, desc = generate_abbreviated_wheel(list(range(1, 23)), "4 if 4", max_tickets=30)
        assert tickets
        assert "guaranteed" not in desc.lower(), desc
        assert "heuristic" in desc.lower()

    def test_prefer_numbers_never_silently_dropped(self) -> None:
        """Probe case: pool 1-20 + prefs 35-40. Old code silently trimmed 15-20."""
        tickets, desc = generate_abbreviated_wheel(
            list(range(1, 21)), "4 if 4", prefer_numbers=[35, 36, 37, 38, 39, 40]
        )
        used = {n for t in tickets for n in t}
        assert (set(range(1, 21)) | {35, 36, 37, 38, 39, 40}) <= used
        # Extended pool > 20 routes to the honest heuristic path.
        assert "guaranteed" not in desc.lower()

    def test_prefer_within_pool_all_kept_and_cover_intact(self) -> None:
        tickets, desc = generate_abbreviated_wheel(
            list(range(1, 11)), "4 if 4", prefer_numbers=[9, 10]
        )
        used = {n for t in tickets for n in t}
        assert {9, 10} <= used
        assert _uncovered(tickets, list(range(1, 11)), 4) == []
        assert "WARNING" not in desc

    def test_normal_wheel_guarantee_intact(self) -> None:
        tickets, desc = generate_abbreviated_wheel(list(range(1, 11)), "4 if 4")
        assert _uncovered(tickets, list(range(1, 11)), 4) == []
        assert "WARNING" not in desc
        assert "guaranteed" in desc.lower()


class TestM5FallbackCaps:
    def _uniform_pipeline(self) -> DataPipeline:
        p = DataPipeline()
        n = gt.NUM_MAIN_NUMBERS + gt.NUM_POWERBALLS
        p.add_data("deep_learning_predictions", np.ones(n) / n)
        return p

    @pytest.fixture(autouse=True)
    def _no_ticket_file(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(gt, "save_current_ticket", lambda ticket: None)

    def _assert_caps(self, ticket) -> None:
        assert len(ticket) == gt.NUM_LINES
        for i in range(len(ticket)):
            assert len(ticket[i]["line"]) == 6
            assert len(set(ticket[i]["line"])) == 6
            for j in range(i):
                assert (
                    len(set(ticket[i]["line"]) & set(ticket[j]["line"])) <= gt.MAX_OVERLAP_MAIN
                ), f"overlap violation lines {i},{j}"
        pbc = Counter(t["powerball"] for t in ticket)
        assert all(v <= gt.MAX_SAME_POWERBALL for v in pbc.values()), f"PB cap violation: {pbc}"

    def test_fallback_obeys_caps_across_20_seeds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Probe spec: MAX_RESAMPLE_TRIES=0 forces the fallback; 20 seeds."""
        monkeypatch.setattr(gt, "MAX_RESAMPLE_TRIES", 0)
        for seed in range(20):
            np.random.seed(seed)
            ticket = gt.generate_ticket(self._uniform_pipeline())
            self._assert_caps(ticket)

    def test_fallback_respects_sum_range(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(gt, "MAX_RESAMPLE_TRIES", 0)
        np.random.seed(1)
        ticket = gt.generate_ticket(self._uniform_pipeline(), dynamic_sum_range_tuple=(100, 140))
        self._assert_caps(ticket)
        assert all(100 <= sum(t["line"]) <= 140 for t in ticket)

    def test_unsatisfiable_constraints_raise_not_violate(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(gt, "MAX_RESAMPLE_TRIES", 0)
        np.random.seed(1)
        with pytest.raises(RuntimeError, match="hard constraints"):
            gt.generate_ticket(self._uniform_pipeline(), dynamic_sum_range_tuple=(1000, 1001))

    def test_normal_path_unchanged(self) -> None:
        np.random.seed(7)
        ticket = gt.generate_ticket(self._uniform_pipeline())
        self._assert_caps(ticket)


class TestM9SumRangeCrashPaths:
    def test_empty_history_returns_explicit_full_range(self) -> None:
        assert lotto_wheels.sum_range([]) == (21, 225)

    def test_six_draws_no_crash(self) -> None:
        draws = [_mkdraw([1, 2, 3, 4, 5, 6]) for _ in range(6)]
        lo, hi = lotto_wheels.sum_range(draws)
        assert isinstance(lo, int) and isinstance(hi, int) and lo <= hi

    def test_history_below_trim_threshold_returns_full_range(self) -> None:
        draws = [_mkdraw([1, 2, 3, 4, 5, 6]) for _ in range(2)]
        assert lotto_wheels.sum_range(draws) == (21, 225)

    def test_last_n_larger_than_history_uses_recent_len(self) -> None:
        draws = [_mkdraw([1, 2, 3, 4, 5, 6]) for _ in range(6)]
        lo, hi = lotto_wheels.sum_range(draws, last_n=30)  # pre-fix: trim from 30 -> crash
        assert (lo, hi) == (21, 21)

    def test_normal_history_trim_unchanged(self) -> None:
        draws = [_mkdraw([(i + j) % 40 + 1 for j in range(6)]) for i in range(30)]
        sums = sorted(sum(d[0]) for d in draws)
        trim = max(1, int(len(draws) * 0.1))
        assert lotto_wheels.sum_range(draws) == (sums[trim], sums[-trim - 1])
