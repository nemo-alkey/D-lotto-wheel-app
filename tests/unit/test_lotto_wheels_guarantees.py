"""Exhaustive guarantee verification for the preset wheels in lotto_wheels.WHEELS.

Audit 2026-12-15, finding C1: the preset wheels were advertised with guarantees
they do not satisfy (single1/single2 claimed 4-if-4 but are 4-if-5 designs;
the old WHEEL_88 was not Bluskov System #88 and failed even single 4-if-4;
five-if-six claimed 5-if-6 but is a 4-if-6 design).

This module enumerates EVERY trigger combination of each wheel's pool (not
Monte Carlo) and asserts the claim registered in lotto_wheels.WHEEL_GUARANTEES
holds for all of them. It also pins the verified claims (snapshot), checks the
double wheel is the genuine library System #88 up to relabeling, and checks
that WheelValidator and backtest derive the same claims.

Run: pytest tests/unit/test_lotto_wheels_guarantees.py --noconftest
"""

from __future__ import annotations

import itertools

import pytest

from bluskov_wheel_library import DOUBLE_4IF4_10
from lotto_wheels import (
    WHEEL_88,
    WHEEL_88_NUMBERS,
    WHEEL_GUARANTEES,
    WHEELS,
    verify_wheel_guarantee,
)
from powerball_rules import POWERBALL_MAX_NEW
from wheel_validator import WheelValidator

# The exhaustively verified claims after the C1 fix:
# (trigger, win, min_tickets). If any ticket data or claim changes, these
# must be re-verified by exhaustive enumeration before updating the snapshot.
VERIFIED_CLAIMS: dict[str, tuple[int, int, int]] = {
    "single1": (5, 4, 1),  # 4-if-5 (in fact >= 2 winning tickets per trigger)
    "single2": (5, 4, 1),  # 4-if-5 (in fact >= 2 winning tickets per trigger)
    "double": (4, 4, 2),  # TWO 4-if-4 — genuine Bluskov System #88
    "five-if-six": (6, 4, 1),  # 4-if-6 (historical key name; NOT 5-if-6)
    "jackpot7": (6, 6, 1),  # full wheel C(7,6)
}


def uncovered_triggers(
    tickets: list[tuple[int, ...]],
    pool: list[int],
    trigger: int,
    win: int,
    min_tickets: int,
) -> list[tuple[tuple[int, ...], int]]:
    """Return every trigger combination with fewer than min_tickets winning tickets."""
    ticket_sets = [set(t) for t in tickets]
    bad: list[tuple[tuple[int, ...], int]] = []
    for combo in itertools.combinations(pool, trigger):
        cs = set(combo)
        n = sum(1 for ts in ticket_sets if len(ts & cs) >= win)
        if n < min_tickets:
            bad.append((combo, n))
    return bad


class TestPresetGuaranteesExhaustive:
    def test_metadata_covers_every_wheel(self) -> None:
        assert set(WHEEL_GUARANTEES) == set(WHEELS)

    @pytest.mark.parametrize("name", sorted(WHEELS))
    def test_claimed_guarantee_holds_for_every_trigger(self, name: str) -> None:
        """The core C1 regression: enumerate ALL triggers, require the claim."""
        tickets, _pb = WHEELS[name]
        trigger, win, min_tickets, description = WHEEL_GUARANTEES[name]
        pool = sorted({n for t in tickets for n in t})
        bad = uncovered_triggers(tickets, pool, trigger, win, min_tickets)
        assert not bad, (
            f"{name}: claimed {description!r} fails for {len(bad)} of "
            f"C({len(pool)},{trigger}) triggers; e.g. trigger {bad[0][0]} has "
            f"only {bad[0][1]} winning tickets (need {min_tickets})"
        )

    @pytest.mark.parametrize("name", sorted(WHEELS))
    def test_verified_claim_snapshot(self, name: str) -> None:
        """Pin the verified claims so data/claim changes force re-verification."""
        trigger, win, min_tickets, _desc = WHEEL_GUARANTEES[name]
        assert (trigger, win, min_tickets) == VERIFIED_CLAIMS[name]

    @pytest.mark.parametrize("name", sorted(WHEELS))
    def test_no_overstated_legacy_claim(self, name: str) -> None:
        """The false pre-fix claims must not reappear in the metadata."""
        trigger, win, min_tickets, description = WHEEL_GUARANTEES[name]
        if name in ("single1", "single2"):
            assert (trigger, win) != (4, 4), "single wheels are 4-if-5, not 4-if-4"
            assert "4-if-5" in description
        if name == "five-if-six":
            assert (trigger, win) != (6, 5), "five-if-six is a 4-if-6 wheel"
            assert "4-if-6" in description
            assert "does NOT guarantee 5-if-6" in description

    @pytest.mark.parametrize("name", sorted(WHEELS))
    def test_ticket_validity(self, name: str) -> None:
        tickets, pb = WHEELS[name]
        assert tickets, f"{name}: empty wheel"
        assert isinstance(pb, int) and 1 <= pb <= POWERBALL_MAX_NEW
        assert len(set(tickets)) == len(tickets), f"{name}: duplicate tickets"
        for t in tickets:
            assert len(t) == 6 and len(set(t)) == 6, f"{name}: invalid ticket {t}"
            assert all(1 <= n <= 40 for n in t), f"{name}: out-of-range ticket {t}"

    @pytest.mark.parametrize("name", sorted(WHEELS))
    def test_verify_wheel_guarantee_gate_passes(self, name: str) -> None:
        """The show-wheel/export gate must accept every preset post-fix."""
        result = verify_wheel_guarantee(name)
        assert result["passed"]
        assert result["failed_triggers"] == 0


class TestDoubleIsGenuineBluskov88:
    def test_wheel88_equals_library_up_to_relabeling(self) -> None:
        relabeled = {
            tuple(sorted(WHEEL_88_NUMBERS[i - 1] for i in ticket))
            for ticket in DOUBLE_4IF4_10
        }
        assert len(WHEEL_88) == 30
        assert set(WHEEL_88) == relabeled

    def test_double_pool_unchanged(self) -> None:
        pool = sorted({n for t in WHEELS["double"][0] for n in t})
        assert pool == sorted(WHEEL_88_NUMBERS)

    def test_library_88_two_4if4_exhaustive(self) -> None:
        """Independent check of the library source itself (generic 1..10)."""
        tickets = [tuple(t) for t in DOUBLE_4IF4_10]
        bad = uncovered_triggers(tickets, list(range(1, 11)), 4, 4, 2)
        assert not bad, f"DOUBLE_4IF4_10 fails TWO 4-if-4: {bad[:3]}"


class TestClaimConsumersAgree:
    @pytest.mark.parametrize("name", sorted(WHEELS))
    def test_wheel_validator_reads_metadata(self, name: str) -> None:
        validator = WheelValidator(name)
        trigger, win, min_tickets, description = WHEEL_GUARANTEES[name]
        assert validator._min_trigger == trigger
        assert validator._min_win == win
        assert validator._min_tickets == min_tickets
        assert validator.claim == description

    @pytest.mark.parametrize("name", sorted(WHEELS))
    def test_wheel_validator_exhaustive_passes(self, name: str) -> None:
        result = WheelValidator(name).validate_guarantee_exhaustive()
        assert result["passed"], result
        assert result["method"] == "exhaustive"
        assert result["triggers_checked"] > 0

    @pytest.mark.parametrize("name", sorted(WHEELS))
    def test_backtest_guarantees_match_metadata(self, name: str) -> None:
        import backtest

        backtest._register_guarantees()
        trigger, win, min_tickets, description = WHEEL_GUARANTEES[name]
        desc, cond, guar = backtest.GUARANTEES[name]
        assert desc == description
        # cond: trigger fires exactly when pool overlap >= trigger
        assert cond(trigger) and not cond(trigger - 1)
        # guar: min_tickets winning tickets satisfy it, one fewer does not
        matches = [win] * min_tickets + [win - 1] * (len(WHEELS[name][0]) - min_tickets)
        assert guar(matches, trigger)
        if min_tickets >= 1:
            fewer = [win] * (min_tickets - 1) + [win - 1] * (
                len(WHEELS[name][0]) - (min_tickets - 1)
            )
            assert not guar(fewer, trigger)
