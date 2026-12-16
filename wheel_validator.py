#!/usr/bin/env python3
"""
wheel_validator.py — Validate Bluskov wheel guarantees via Monte Carlo simulation.

For a given wheel (loaded from lotto_wheels.WHEELS), randomly draws sets of
6 numbers without replacement and checks whether the wheel's tickets satisfy
the claimed guarantee.  Also computes a pair-coverage matrix showing how
many tickets cover each pair of pool numbers.

Since the C1 fix (audit 2026-12-15), claims are read from the verified
lotto_wheels.WHEEL_GUARANTEES metadata, and validate_guarantee_exhaustive()
provides a deterministic check over ALL trigger combinations (used by the
unit tests and by the show-wheel/export gating in lotto_wheels).
"""

from __future__ import annotations

from typing import Any

import numpy as np


class WheelValidator:
    """Monte Carlo validator for Bluskov wheel guarantees.

    Parameters
    ----------
    wheel : str
        Wheel name key in lotto_wheels.WHEELS.
    """

    def __init__(self, wheel: str):
        from lotto_wheels import WHEELS

        if wheel not in WHEELS:
            raise ValueError(f"Unknown wheel: '{wheel}'")
        self.name = wheel
        self.tickets, self.pb = WHEELS[wheel]
        self.pool: set[int] = set()
        for t in self.tickets:
            self.pool.update(t)
        self.pool_size = len(self.pool)
        self.pool_list = sorted(self.pool)

        # Determine the guarantee
        self._resolve_guarantee()

    # ------------------------------------------------------------------
    def _resolve_guarantee(self) -> None:
        """Read the verified claim from lotto_wheels.WHEEL_GUARANTEES.

        C1 fix (audit 2026-12-15): claims were previously hardcoded here and
        overstated what the preset tickets actually cover (e.g. single1 was
        treated as 4-if-4 but is a 4-if-5 wheel; five-if-six is a 4-if-6
        wheel). The single source of truth is now WHEEL_GUARANTEES, which is
        exhaustively verified against the ticket data by
        tests/unit/test_lotto_wheels_guarantees.py.
        """
        from lotto_wheels import WHEEL_GUARANTEES

        if self.name not in WHEEL_GUARANTEES:
            raise ValueError(f"No verified guarantee registered for wheel '{self.name}'")
        trigger, win, min_tickets, description = WHEEL_GUARANTEES[self.name]
        self.claim = description
        self._min_trigger = trigger
        self._min_win = win
        self._min_tickets = min_tickets

    # ------------------------------------------------------------------
    def validate_guarantee(self, num_simulations: int = 10_000) -> dict[str, Any]:
        """Run Monte Carlo simulation to verify the wheel's guarantee.

        Randomly draws sets of 6 numbers from the pool, checks every ticket
        for matches, and verifies that the guarantee holds when the trigger
        condition is met.

        Parameters
        ----------
        num_simulations : int
            Number of random draws to simulate (default 10 000).

        Returns
        -------
        dict
            Keys: claimed_guarantee, passed, coverage_ratio,
            worst_case_match, simulations, trigger_count.
        """
        rng = np.random.default_rng()
        trigger_count = 0
        failures = 0
        worst_case = self._min_win  # worst-case best match seen

        for _ in range(num_simulations):
            # Draw trigger_match numbers from the pool
            draw = set(rng.choice(self.pool_list, size=self._min_trigger, replace=False))

            # Count tickets meeting the win threshold
            winning = 0
            best_matches = 0
            for ticket in self.tickets:
                matches = len(set(ticket) & draw)
                if matches >= self._min_win:
                    winning += 1
                if matches > best_matches:
                    best_matches = matches

            if winning < self._min_tickets:
                failures += 1
            if best_matches < worst_case:
                worst_case = best_matches
            trigger_count += 1  # every draw with trigger_match numbers counts

        coverage = (trigger_count - failures) / trigger_count if trigger_count > 0 else 0.0

        return {
            "claimed_guarantee": self.claim,
            "passed": failures == 0,
            "coverage_ratio": round(coverage, 4),
            "worst_case_match": worst_case,
            "simulations": num_simulations,
            "trigger_count": trigger_count,
        }

    # ------------------------------------------------------------------
    def validate_guarantee_exhaustive(self) -> dict[str, Any]:
        """Verify the claimed guarantee by enumerating EVERY trigger combination.

        Deterministic counterpart of validate_guarantee's Monte Carlo check:
        for each of the C(pool_size, trigger) subsets of the pool, count the
        tickets with >= win matches and require at least min_tickets of them.
        Pools are small (<= 11 numbers), so full enumeration is cheap.

        Returns
        -------
        dict
            Keys: claimed_guarantee, passed, coverage_ratio, worst_case_match,
            triggers_checked, failed_triggers, min_winning_tickets,
            uncovered_examples (up to 5), method.
        """
        from itertools import combinations

        ticket_sets = [set(t) for t in self.tickets]
        triggers_checked = 0
        failures = 0
        min_winning: int | None = None
        worst_case = self._min_win
        uncovered_examples: list[dict[str, Any]] = []

        for combo in combinations(self.pool_list, self._min_trigger):
            cs = set(combo)
            winning = 0
            best_matches = 0
            for ts in ticket_sets:
                matches = len(ts & cs)
                if matches >= self._min_win:
                    winning += 1
                if matches > best_matches:
                    best_matches = matches

            triggers_checked += 1
            if winning < self._min_tickets:
                failures += 1
                if len(uncovered_examples) < 5:
                    uncovered_examples.append(
                        {"trigger": list(combo), "winning_tickets": winning}
                    )
            if min_winning is None or winning < min_winning:
                min_winning = winning
            if best_matches < worst_case:
                worst_case = best_matches

        coverage = (
            (triggers_checked - failures) / triggers_checked if triggers_checked > 0 else 0.0
        )
        return {
            "claimed_guarantee": self.claim,
            "passed": failures == 0,
            "coverage_ratio": round(coverage, 4),
            "worst_case_match": worst_case,
            "triggers_checked": triggers_checked,
            "failed_triggers": failures,
            "min_winning_tickets": min_winning if min_winning is not None else 0,
            "uncovered_examples": uncovered_examples,
            "method": "exhaustive",
        }

    # ------------------------------------------------------------------
    def coverage_matrix(self) -> np.ndarray:
        """Return a pair-coverage matrix for the wheel's pool.

        Cell [i][j] = number of tickets that include both pool numbers i and j.

        Returns
        -------
        np.ndarray
            (pool_size × pool_size) integer matrix, upper-triangular
            (diagonal = number of tickets containing that number).
        """
        n = self.pool_size
        matrix = np.zeros((n, n), dtype=int)

        for ticket in self.tickets:
            indices = [self.pool_list.index(num) for num in ticket if num in self.pool_list]
            for i in range(len(indices)):
                # Diagonal: ticket count per number
                matrix[indices[i], indices[i]] += 1
                for j in range(i + 1, len(indices)):
                    matrix[indices[i], indices[j]] += 1
                    matrix[indices[j], indices[i]] += 1

        return matrix
