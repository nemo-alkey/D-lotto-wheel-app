"""C3 regression tests: EV simulation must draw LEGAL draws with era-correct PB.

Audit 2026-12-15, finding C3: backtest.simulate_bonus_ev sampled the bonus
ball independently of the 6 mains (P(bonus in mains) ~ 0.15, illegal in NZ
Lotto) and always used Powerball 1-10 even in the 1-14 era (post 2026-09-16),
inflating bonus premium / GA fitness. Simulations were also unseeded.

Phase A (pre-fix) demonstrated the failures with a recording RNG wrapper
around simulate_bonus_ev's internal sampling (bonus-in-mains ~15%, PB
always 1-10) plus seed-support TypeErrors. Phase B (post-fix) asserts
exact legality on the public simulate_draws(), keeps the wrapper-based
end-to-end PB-range checks on simulate_bonus_ev, and pins the premium /
upgrade-rate regression guards measured before and after the fix.

MOCK_PAYOUTS matches tests/unit/test_bonus_impact.py so premium numbers are
comparable across suites.
"""

from __future__ import annotations

from unittest.mock import patch

import numpy as np
import pytest

import backtest
import bonus_impact
import prize_calculator

MOCK_PAYOUTS = {
    "lotto": {1: 1_000_000.0, 2: 30_000.0, 3: 1_000.0, 4: 500.0, 5: 100.0, 6: 50.0, 7: 20.0},
    "powerball": {1: 5_000_000.0, 2: 50_000.0, 3: 5_000.0, 4: 800.0, 5: 200.0, 6: 100.0, 7: 15.0},
    "draw_date": "2024-01-01",
    "draw_number": 2200,
}

# Pre-fix measurement (2026-12-16, unseeded, MOCK_PAYOUTS, single1, 50k sims,
# 3 runs): bonus_premium_percent = 53.43, 26.78, 53.49 -> mean 44.57%.
PRE_FIX_MEAN_PREMIUM_PCT = 44.57


@pytest.fixture
def mock_payouts() -> None:
    with patch("prize_calculator.fetch_payouts", return_value=dict(MOCK_PAYOUTS)):
        yield


class RecordingRng:
    """Wraps a real numpy Generator, recording draw-sampling calls."""

    def __init__(self, real: np.random.Generator):
        self._r = real
        self.mains: list[np.ndarray] = []
        self.bonus: np.ndarray | None = None
        self.pb_calls: list[tuple[int, int, np.ndarray]] = []

    def choice(self, *a, **k):
        out = self._r.choice(*a, **k)
        if a and a[0] == 40 and k.get("size") == 6:
            self.mains.append(np.asarray(out) + 1)
        return out

    def integers(self, low, high=None, **k):
        out = self._r.integers(low, high, **k)
        if low == 1 and high == 41:
            self.bonus = np.asarray(out)
        if low == 1 and high in (11, 15):
            self.pb_calls.append((low, high, np.asarray(out)))
        return out

    def __getattr__(self, name):
        return getattr(self._r, name)


def _capture_ev_draws(num_sims: int, draw_date: str | None = None) -> RecordingRng:
    rec = RecordingRng(np.random.default_rng(123))
    kwargs = {} if draw_date is None else {"draw_date": draw_date}
    with patch.object(backtest.np.random, "default_rng", lambda *a, **k: rec):
        backtest.simulate_bonus_ev("single1", num_sims=num_sims, **kwargs)
    return rec


class TestSimulateDraws:
    """Exact assertions on the public legal-draw sampler (C3 fix)."""

    def test_bonus_never_in_mains_exactly(self) -> None:
        """N=20000: P(bonus in mains) == 0 EXACTLY (pre-fix ~0.15)."""
        d = backtest.simulate_draws(20_000, seed=123)
        collisions = sum(int(b) in set(m) for b, m in zip(d["bonus"], d["mains"]))
        assert collisions == 0, f"{collisions}/20000 illegal bonus-in-mains draws"

    def test_mains_and_bonus_valid(self) -> None:
        d = backtest.simulate_draws(5_000, seed=9)
        for row in d["mains"]:
            assert len(set(row)) == 6
            assert all(1 <= n <= 40 for n in row)
        assert all(1 <= b <= 40 for b in d["bonus"])

    @pytest.mark.parametrize(
        "draw_date,expected_max",
        [
            ("2026-09-12", 10),  # pre-era
            ("2026-09-15", 10),  # last pre-era draw
            ("2026-09-16", 14),  # first post-era draw
            ("2026-12-16", 14),  # post-era
            (None, 14),          # current rules
        ],
    )
    def test_pb_range_era_switch(self, draw_date: str | None, expected_max: int) -> None:
        d = backtest.simulate_draws(20_000, seed=123, draw_date=draw_date)
        assert d["pb_max"] == expected_max
        assert int(d["powerball"].max()) <= expected_max
        assert int(d["powerball"].min()) >= 1
        if expected_max == 14:
            # With 20k draws, never seeing 11-14 is astronomically unlikely.
            assert int(d["powerball"].max()) > 10

    def test_determinism_same_seed(self) -> None:
        d1 = backtest.simulate_draws(3_000, seed=42)
        d2 = backtest.simulate_draws(3_000, seed=42)
        assert np.array_equal(d1["mains"], d2["mains"])
        assert np.array_equal(d1["bonus"], d2["bonus"])
        assert np.array_equal(d1["powerball"], d2["powerball"])
        d3 = backtest.simulate_draws(3_000, seed=43)
        assert not np.array_equal(d1["bonus"], d3["bonus"])

    def test_bonus_uniform_over_complement(self) -> None:
        """Aggregate bonus frequencies ~ Uniform(1..40): E=500 per number
        at N=20000, sd~22; allow a generous +/-5sd band (seeded, stable)."""
        d = backtest.simulate_draws(20_000, seed=123)
        counts = np.bincount(d["bonus"], minlength=41)[1:]
        assert counts.sum() == 20_000
        assert all(390 <= c <= 610 for c in counts), counts


class TestEvSimPbRange:
    """End-to-end: simulate_bonus_ev itself samples the era-correct PB range."""

    def test_pb_range_defaults_to_current_era(self, mock_payouts: None) -> None:
        """No draw_date -> current rules (post 2026-09-16) -> PB 1..14.

        Pre-fix: always integers(1, 11) -> PB 1..10.
        """
        rec = _capture_ev_draws(2_000)
        assert rec.pb_calls, "PB sampler not observed"
        assert all(high == 15 for _, high, _ in rec.pb_calls), rec.pb_calls[:1]
        assert max(int(a.max()) for _, _, a in rec.pb_calls) > 10

    def test_pb_range_pre_era(self, mock_payouts: None) -> None:
        """draw_date before 2026-09-16 -> PB 1..10 (regression: stays 1..10)."""
        rec = _capture_ev_draws(2_000, draw_date="2026-09-12")
        assert rec.pb_calls, "PB sampler not observed"
        assert all(high == 11 for _, high, _ in rec.pb_calls)
        assert max(int(a.max()) for _, _, a in rec.pb_calls) <= 10


class TestPremiumRegressionGuard:
    """Bonus premium must drop vs the illegal-sampling baseline.

    Pre-fix (unseeded, MOCK_PAYOUTS, single1, 50k, 3 runs):
        premium 53.43 / 26.78 / 53.49 -> mean 44.57%, upgrade rate ~0.103.
    Post-fix (seed=42, N=100k): premium 18.09%, upgrade rate 0.0567.
    The drop comes from (a) PB hit 1/14 instead of 1/10 and (b) removal of
    illegal bonus-in-mains "upgrades".
    """

    def test_seeded_premium_below_prefix_baseline(self, mock_payouts: None) -> None:
        r = backtest.simulate_bonus_ev("single1", num_sims=100_000, seed=42)
        assert r["ev_with_bonus"] >= r["ev_without_bonus"]
        assert r["bonus_premium_percent"] < PRE_FIX_MEAN_PREMIUM_PCT
        assert r["bonus_premium_percent"] < 30.0  # post-fix band 12-19%

    def test_upgrade_rate_reflects_post_era_pb(self, mock_payouts: None) -> None:
        r = backtest.simulate_bonus_ev("single1", num_sims=100_000, seed=42)
        # Upgrades require pb_hit: rate ~ (1/14)*c post vs (1/10)*c' pre.
        assert r["upgrade_count"] / 100_000 < 0.08  # pre-fix ~0.103


class TestSeedSupport:
    def test_simulate_bonus_ev_seed_deterministic(self, mock_payouts: None) -> None:
        """Same seed -> identical result dict (pre-fix: no seed parameter)."""
        r1 = backtest.simulate_bonus_ev("single1", num_sims=3_000, seed=42)
        r2 = backtest.simulate_bonus_ev("single1", num_sims=3_000, seed=42)
        assert r1 == r2
        r3 = backtest.simulate_bonus_ev("single1", num_sims=3_000, seed=43)
        assert r3 != r1

    def test_ga_accepts_seed_and_propagates_to_fitness(self, mock_payouts: None) -> None:
        from ga_optimizer import WheelOptimizerGA

        ga = WheelOptimizerGA(conn=None, seed=42)
        captured: dict = {}

        def fake_sim(tickets, num_sims, seed=None, **kw):
            captured["seed"] = seed
            return {"ev_with_bonus": 1.0}

        with patch.object(ga, "_build_wheel", return_value=[(1, 2, 3, 4, 5, 6)]), patch(
            "backtest.simulate_bonus_ev", fake_sim
        ):
            ga._fitness({"pool_size": 10})
        assert captured["seed"] == 42

    def test_ga_local_rng_does_not_touch_global_random(self) -> None:
        import random as global_random

        from ga_optimizer import WheelOptimizerGA

        state_before = global_random.getstate()
        ga1 = WheelOptimizerGA(conn=None, seed=7)
        ga2 = WheelOptimizerGA(conn=None, seed=7)
        inds1 = [ga1._random_individual() for _ in range(5)]
        inds2 = [ga2._random_individual() for _ in range(5)]
        assert inds1 == inds2
        assert global_random.getstate() == state_before


class TestMetricSemantics:
    def test_avg_prize_with_is_per_sim(self, mock_payouts: None) -> None:
        """C3 audit: avg_prize_with must use num_sims in both modes.

        Pre-fix wheel mode divided by upgrade_count (0 when no upgrades,
        even though total prize > 0).
        """
        r = backtest.simulate_bonus_ev("single1", num_sims=2_000, seed=5)
        assert r["avg_prize_with"] == pytest.approx(r["ev_with_bonus"], abs=0.01)


class TestBonusImpactResolverEquivalence:
    """C3b: bonus_impact's division scoring must equal the official oracle.

    bonus_impact scores REAL draws (no sampling); its Lotto-only division
    model must agree with resolve_divisions' lotto component (and
    get_prize_for_matches' tier + label) for EVERY (matches, bonus) pair in
    BOTH eras, so fallback prize maps never silently override the official
    division path. Pre-C3b divergence: check_division(6, True) returned
    None — a 6-main ticket containing the bonus scored as a no-win.
    """

    @pytest.mark.parametrize("m", range(7))
    @pytest.mark.parametrize("bm", [False, True])
    def test_check_division_matches_official_lotto_component(self, m: int, bm: bool) -> None:
        assert bonus_impact.check_division(m, bm) == prize_calculator.resolve_divisions(m, bm, False)[0]

    def test_six_matches_bonus_irrelevant(self) -> None:
        # Official: 6 main = Div 1 regardless of bonus.
        assert prize_calculator.resolve_divisions(6, True, False)[0] == 1
        assert bonus_impact.check_division(6, False) == 1

    def test_six_matches_with_bonus_is_division_1(self) -> None:
        """C3b fix: the bonus never demotes a 6-match (was None/no-win)."""
        assert bonus_impact.check_division(6, True) == 1

    @pytest.mark.parametrize("m", range(7))
    def test_without_bonus_mapping_matches_official(self, m: int) -> None:
        assert (
            bonus_impact.check_division_without_bonus(m)
            == prize_calculator.resolve_divisions(m, False, False)[0]
        )

    @pytest.mark.parametrize("era", ["2026-09-12", "2026-09-16"])
    def test_full_oracle_equivalence_tier_and_label(
        self, era: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """matches 0..6 x bonus T/F x era: tier AND label agree with the oracle."""
        monkeypatch.setattr(prize_calculator, "fetch_payouts", lambda *a, **k: None)
        for m in range(7):
            for bm in (False, True):
                ld, _pd = prize_calculator.resolve_divisions(m, bm, False, draw_date=era)
                info = prize_calculator.get_prize_for_matches(m, bm, False, draw_date=era)
                got = bonus_impact.check_division(m, bm)
                assert got == ld == info["main_division"], (m, bm, era, got, ld)
                if ld is None:
                    assert info["main_label"] == "No win"
                else:
                    assert info["main_label"].startswith(f"Div {ld}")
                assert bonus_impact.check_division_without_bonus(m) == prize_calculator.resolve_divisions(
                    m, False, False, draw_date=era
                )[0]

    def test_evaluate_ticket_six_match_pays_div1(self) -> None:
        """Baseline path: an exact 6-match ticket -> Div 1 prize.

        Note: with a LEGAL draw a 6-match ticket can never contain the bonus
        (bonus is not a main number), so evaluate_ticket hits (6, False);
        the (6, True) cell is reachable via force_bonus_match / corrupt draws
        and is covered by the check_division and what-if tests below.
        """
        prizes = {1: 1_000_000.0, 3: 1_000.0}
        r = bonus_impact.evaluate_ticket([1, 2, 3, 4, 5, 6], [1, 2, 3, 4, 5, 6], 40, prizes)
        assert r.division == 1
        assert r.prize == pytest.approx(1_000_000.0)
        assert not r.upgraded_by_bonus  # bonus is irrelevant at 6 matches

    def test_what_if_forced_bonus_six_match_is_div1(self) -> None:
        """force_bonus_match=True on a 6-match -> Div 1 (the (6, True) cell).

        Pre-C3b this returned None and needed an ad-hoc patch downstream.
        """
        prizes = {1: 1_000_000.0}
        r = bonus_impact.what_if_bonus_override(
            [1, 2, 3, 4, 5, 6], [1, 2, 3, 4, 5, 6], 40, True, prizes
        )
        assert r.division == 1
        assert r.prize == pytest.approx(1_000_000.0)

    def test_force_bonus_match_six_match_without_adhoc_patch(self) -> None:
        """force_bonus_match path: 6-match wins Div 1 via the resolver itself.

        Guards removal of the old ad-hoc `if main_matches == 6 and division
        is None` patch in run_bonus_impact_backtest.
        """
        report = bonus_impact.run_bonus_impact_backtest(
            [[[1, 2, 3, 4, 5, 6]]],
            [[1, 2, 3, 4, 5, 6]],
            [40],
            {1: 1_000_000.0},
            force_bonus_match=True,
        )
        assert report.total_wins == 1
        assert report.division_distribution.get(1) == 1
        assert report.total_prize_with_bonus == pytest.approx(1_000_000.0)
