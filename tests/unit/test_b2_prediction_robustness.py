"""B2 regression tests — prediction/stat robustness (audit M7, M8, M9-remaining).

M7: width-50 (pre-era) model output is explicitly mapped, never silently
    discarded as "uniform fallback".
M8: frequency([])/ensemble([]) (and every method) return typed empty results;
    markov excludes pb=0 / pre-launch rows from PB transition modeling (never
    indexes -1); ensemble tolerates missing/invalid PB keys; PB counting
    everywhere ignores invalid pb values.
M9: numerical_attraction uses len(recent) (no zero-division, no silently wrong
    scores); lucky_dip emits era-valid PB (>=1) and survives short/concentrated
    history.

Pure unit tests — no DB access. Valid-input behavior is asserted unchanged.
"""

from __future__ import annotations

import io
import random
import re
import warnings
from contextlib import redirect_stdout

import numpy as np
import pytest

import lotto_wheels
import predictions
import steps.generate_ticket as gt
from pipeline import DataPipeline
from steps import markov as markov_step


def _mkdraw(nums, pb=5, bonus=7, date="2026-01-03"):
    return (nums, pb, bonus, date)


def _history(n=30, pb=5):
    return [_mkdraw([(i + j) % 40 + 1 for j in range(6)], pb=pb) for i in range(n)]


EMPTY = {"numbers": [], "powerball": None}


class TestM8EmptyInputs:
    @pytest.mark.parametrize(
        "method",
        [
            predictions.frequency,
            predictions.bayesian,
            predictions.markov,
            predictions.weighted_random,
            predictions.due_numbers,
            predictions.pattern,
            predictions.ensemble,
        ],
    )
    def test_empty_history_returns_typed_empty(self, method) -> None:
        assert method([]) == EMPTY

    def test_frequency_single_draw_still_works(self) -> None:
        r = predictions.frequency([_mkdraw([1, 2, 3, 4, 5, 6], pb=7)])
        assert r["numbers"] == [1, 2, 3, 4, 5, 6]
        assert r["powerball"] == 7

    def test_ensemble_valid_history_unchanged_shape(self) -> None:
        random.seed(42)
        r = predictions.ensemble(_history())
        assert len(r["numbers"]) == 6 and len(set(r["numbers"])) == 6
        assert all(1 <= n <= 40 for n in r["numbers"])
        assert 1 <= r["powerball"] <= 14


class TestM8MarkovPbZero:
    def test_all_pb_zero_history_no_minus_one_alias(self) -> None:
        """Probe spec: 3 draws with pb=0 must NOT yield PB 14 via row -1."""
        d0 = [
            _mkdraw([1, 2, 3, 4, 5, 6], pb=0),
            _mkdraw([7, 8, 9, 10, 11, 12], pb=0),
            _mkdraw([13, 14, 15, 16, 17, 18], pb=0),
        ]
        r = predictions.markov(d0)
        assert r["powerball"] != 14  # pre-fix: 14 via pb_trans[-1][-1]
        assert r["powerball"] is None  # no era-valid PB info -> typed None
        assert len(r["numbers"]) == 6  # main-number modeling still works

    def test_pre_launch_rows_excluded_from_pb_modeling(self) -> None:
        base = [
            _mkdraw([1, 2, 3, 4, 5, 6], pb=3, date="2026-01-03"),
            _mkdraw([7, 8, 9, 10, 11, 12], pb=5, date="2026-01-07"),
            _mkdraw([13, 14, 15, 16, 17, 18], pb=3, date="2026-01-10"),
        ]
        pre_launch = [_mkdraw([19, 20, 21, 22, 23, 24], pb=0, date="1999-12-25")]
        assert predictions.markov(pre_launch + base)["powerball"] == predictions.markov(base)["powerball"]

    def test_corrupt_post_launch_pb_zero_excluded(self) -> None:
        base = [
            _mkdraw([1, 2, 3, 4, 5, 6], pb=3),
            _mkdraw([7, 8, 9, 10, 11, 12], pb=5),
            _mkdraw([13, 14, 15, 16, 17, 18], pb=3),
        ]
        corrupt = [_mkdraw([19, 20, 21, 22, 23, 24], pb=0)]  # post-launch date, pb=0
        assert predictions.markov(corrupt + base)["powerball"] == predictions.markov(base)["powerball"]

    def test_valid_history_markov_unchanged(self) -> None:
        h = _history()
        r = predictions.markov(h)
        assert len(r["numbers"]) == 6
        assert 1 <= r["powerball"] <= 14


class TestM8PbCountingFilters:
    def test_frequency_never_emits_pb_zero(self) -> None:
        h = [_mkdraw([1, 2, 3, 4, 5, 6], pb=0, date="2000-01-01") for _ in range(30)]
        r = predictions.frequency(h)
        assert r["powerball"] is None or 1 <= r["powerball"] <= 14
        assert r["numbers"] == [1, 2, 3, 4, 5, 6]

    def test_pattern_never_emits_pb_zero(self) -> None:
        h = [_mkdraw([1, 2, 3, 4, 5, 6], pb=0, date="2000-01-01") for _ in range(30)]
        random.seed(1)
        r = predictions.pattern(h)
        assert r["powerball"] is None or 1 <= r["powerball"] <= 14

    def test_ensemble_pb_zero_history_no_keyerror(self) -> None:
        """Probe spec: 30 pb=0 draws must not raise KeyError: 0."""
        h = [_mkdraw([1, 2, 3, 4, 5, 6], pb=0, date="2000-01-01") for _ in range(30)]
        random.seed(1)
        r = predictions.ensemble(h)  # pre-fix: KeyError: 0
        assert r["powerball"] is None or 1 <= r["powerball"] <= 14


class TestM8EnsembleRobustness:
    def test_method_returning_pb_zero_is_tolerated(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            predictions, "frequency", lambda draws: {"numbers": [1, 2, 3, 4, 5, 6], "powerball": 0}
        )
        random.seed(1)
        r = predictions.ensemble(_history())
        assert 1 <= r["powerball"] <= 14  # invalid vote ignored, others decide

    def test_method_missing_powerball_key_is_tolerated(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(predictions, "frequency", lambda draws: {"numbers": [1, 2, 3, 4, 5, 6]})
        random.seed(1)
        r = predictions.ensemble(_history())
        assert 1 <= r["powerball"] <= 14

    def test_all_methods_empty_returns_typed_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in ("frequency", "bayesian", "markov", "weighted_random", "due_numbers", "pattern"):
            monkeypatch.setattr(predictions, name, lambda draws: dict(EMPTY))
        assert predictions.ensemble(_history()) == EMPTY


class TestM9Attraction:
    def test_empty_history_zero(self) -> None:
        assert lotto_wheels.numerical_attraction([]) == 0.0

    def test_all_adjacent_five_draws_is_one(self) -> None:
        """Probe spec: 5/5 adjacent draws -> 1.0, not 5/30."""
        h = [_mkdraw([1, 3, 5, 7, 9, 11]) for _ in range(5)]
        assert lotto_wheels.numerical_attraction(h) == pytest.approx(1.0)

    def test_denominator_is_recent_len(self) -> None:
        h = [_mkdraw([1, 3, 5, 7, 9, 11]) for _ in range(3)] + [
            _mkdraw([1, 10, 20, 30, 35, 40]) for _ in range(2)
        ]
        assert lotto_wheels.numerical_attraction(h, last_n=30) == pytest.approx(3 / 5)

    def test_unsorted_numbers_handled(self) -> None:
        h = [_mkdraw([11, 1, 9, 3, 7, 5])]
        assert lotto_wheels.numerical_attraction(h) == pytest.approx(1.0)

    def test_none_adjacent_zero(self) -> None:
        h = [_mkdraw([1, 10, 20, 30, 35, 40]) for _ in range(4)]
        assert lotto_wheels.numerical_attraction(h) == 0.0


class TestM9LuckyDip:
    def _dip_pb(self, draws) -> int:
        buf = io.StringIO()
        with redirect_stdout(buf):
            lotto_wheels.lucky_dip(draws)
        m = re.search(r"PB (\d+)", buf.getvalue())
        assert m, buf.getvalue()
        return int(m.group(1))

    def test_pb_zero_history_emits_valid_pb(self) -> None:
        """Probe spec: pre-launch pb=0 history must not emit PB 0."""
        random.seed(3)
        h = [
            _mkdraw(random.sample(range(1, 41), 6), pb=0, date=f"2000-01-{i + 1:02d}")
            for i in range(30)
        ]
        assert self._dip_pb(h) >= 1

    def test_concentrated_history_no_crash(self) -> None:
        """Probe spec: pos_pool < 4 must not crash randrange."""
        random.seed(1)
        h = [_mkdraw([1] + random.sample(range(2, 41), 5)) for _ in range(30)]
        buf = io.StringIO()
        with redirect_stdout(buf):
            lotto_wheels.lucky_dip(h)
        m = re.search(r"Numbers:\s+([\d, ]+)", buf.getvalue())
        assert m
        nums = [int(x) for x in m.group(1).split(",")]
        assert len(nums) == 6 and len(set(nums)) == 6
        assert all(1 <= n <= 40 for n in nums)

    def test_empty_history_valid_ticket(self) -> None:
        random.seed(5)
        assert 1 <= self._dip_pb([]) <= 14

    def test_seeded_reproducibility(self) -> None:
        h = _history()
        random.seed(11)
        buf1 = io.StringIO()
        with redirect_stdout(buf1):
            lotto_wheels.lucky_dip(h)
        random.seed(11)
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            lotto_wheels.lucky_dip(h)
        assert buf1.getvalue() == buf2.getvalue()


class TestM7Width50:
    def _pipeline(self, width):
        p = DataPipeline()
        p.add_data("deep_learning_predictions", np.ones(width) / width)
        return p

    @pytest.fixture(autouse=True)
    def _no_ticket_file(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(gt, "save_current_ticket", lambda ticket: None)

    def test_width50_explicitly_mapped_not_discarded(self) -> None:
        """Probe spec: 50-wide vector must NOT hit the uniform-fallback path."""
        np.random.seed(2)
        buf = io.StringIO()
        with redirect_stdout(buf):
            ticket = gt.generate_ticket(self._pipeline(50))
        out = buf.getvalue()
        assert "uniform fallback" not in out.lower(), out
        assert len(ticket) == gt.NUM_LINES
        for line in ticket:
            assert len(line["line"]) == 6
            assert 1 <= line["powerball"] <= gt.NUM_POWERBALLS

    def test_width54_normal_path_unchanged(self) -> None:
        np.random.seed(2)
        buf = io.StringIO()
        with redirect_stdout(buf):
            ticket = gt.generate_ticket(self._pipeline(gt.NUM_MAIN_NUMBERS + gt.NUM_POWERBALLS))
        assert "uniform fallback" not in buf.getvalue().lower()
        assert len(ticket) == gt.NUM_LINES

    def test_width50_native_in_pre_era_no_mapping(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Across the era boundary: in the pre-era (10 PB balls) width 50 IS
        the native expected width — used directly, no mapping, no fallback."""
        monkeypatch.setattr(gt, "NUM_POWERBALLS", 10)
        np.random.seed(2)
        buf = io.StringIO()
        with redirect_stdout(buf):
            ticket = gt.generate_ticket(self._pipeline(50))
        out = buf.getvalue().lower()
        assert "uniform fallback" not in out
        assert "mapping" not in out  # no era-mapping notice needed pre-era
        assert len(ticket) == gt.NUM_LINES
        assert all(1 <= line["powerball"] <= 10 for line in ticket)

    def test_missing_predictions_still_uniform_fallback(self) -> None:
        np.random.seed(2)
        p = DataPipeline()  # no predictions at all
        buf = io.StringIO()
        with redirect_stdout(buf):
            ticket = gt.generate_ticket(p)
        assert "uniform fallback" in buf.getvalue().lower()
        assert len(ticket) == gt.NUM_LINES

    def test_invalid_width_still_uniform_fallback(self) -> None:
        np.random.seed(2)
        buf = io.StringIO()
        with redirect_stdout(buf):
            gt.generate_ticket(self._pipeline(37))
        assert "uniform fallback" in buf.getvalue().lower()


class TestMarkovStepWarning:
    def test_zero_rows_no_uninitialized_memory_warning(self) -> None:
        """The baseline numpy warning must disappear; zero rows stay zero."""
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            mat = markov_step.generate_markov_matrix([0, 0, 0], 3)
        assert not any("uninitialized" in str(w.message) for w in caught), caught
        # 0->0 transitions normalize row 0; the zero-sum rows stay zero.
        np.testing.assert_array_equal(mat, [[1.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]])

    def test_normal_transitions_normalized(self) -> None:
        mat = markov_step.generate_markov_matrix([0, 1, 0, 1], 2)
        np.testing.assert_allclose(mat, [[0.0, 1.0], [1.0, 0.0]])
