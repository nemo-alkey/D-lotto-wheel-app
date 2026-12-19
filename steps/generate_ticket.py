## Modified By: Callam
## Project: Lotto Generator
## Purpose: Predictive ticket generation using deep_learning_predictions with:
##   - soft repetition penalty (usage-based, NOT probabilistic decay)
##   - anti-overlap rejection sampling (hard diversity constraint)
##
## This module is responsible ONLY for:
##   - selecting 12 distinct high-likelihood outcomes
##   - preventing excessive repetition across the ticket
##   - enforcing hard overlap constraints
##
## Adaptation notes:
##   - For other lotteries: change NUM_MAIN_NUMBERS, NUM_POWERBALLS,
##     NUM_PER_LINE, NUM_LINES, and overlap rules.


import os
import sys
from collections.abc import Iterable  # Abstract iterable type for overlap utility
from typing import Any, cast  # Type hints for pipeline-derived data

import numpy as np  # Import NumPy for numerical operations and probabilistic sampling
import numpy.typing as npt  # NumPy type aliases for annotations

from data_io import (
    save_current_ticket,
)

# Import helper to persist the generated ticket to storage
from pipeline import DataPipeline  # Pipeline type for step signatures

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from block_analysis import validate_positional_ranges

# =========================
# Ticket configuration
# =========================
from era_features import powerball_pool_size
from powerball_rules import POWERBALL_MAX_OLD

NUM_MAIN_NUMBERS = 40  # Total count of possible main numbers (1..40)
NUM_POWERBALLS = powerball_pool_size()  # era-aware: 10 pre-2026-09-16, 14 after
NUM_PER_LINE = 6  # Number of main numbers selected per ticket line
NUM_LINES = 12  # Total number of ticket lines to generate


# =========================
# Numeric safety
# =========================

MIN_PROBABILITY = 1e-12  # Minimum probability floor to prevent zero-probability sampling failures


# =========================
# Diversity control (USAGE penalty, NOT entropy/decay)
# =========================
# These penalties reduce selection likelihood based on how often a number
# has already appeared across the ticket.
# They do NOT modify the learned probability distribution itself.

MAIN_USAGE_PENALTY = 0.65  # Multiplicative penalty per prior usage of a main number
PB_USAGE_PENALTY = 0.60  # Multiplicative penalty per prior usage of a Powerball


# =========================
# Anti-overlap constraints
# =========================

MAX_OVERLAP_MAIN = 2  # Maximum allowed shared main numbers with any previous line
MAX_SAME_POWERBALL = 2  # Maximum number of times a Powerball value may appear
MAX_RESAMPLE_TRIES = 300  # Maximum attempts to find a valid line before fallback
FALLBACK_RESAMPLE_TRIES = 1000  # B1 (M5): the fallback gets its own bounded budget


# =========================
# Probability utilities
# =========================


def safe_norm(x: npt.ArrayLike) -> npt.NDArray[np.float64]:
    """
    Safely normalise a probability vector.

    - Clips values to MIN_PROBABILITY to avoid zeros
    - Returns a uniform distribution if total mass becomes invalid

    This function performs NUMERICAL SAFETY ONLY.
    It does NOT compute entropy or apply decay.
    """

    arr = np.asarray(x, dtype=np.float64)  # Ensure input is a NumPy float array
    arr = np.clip(arr, MIN_PROBABILITY, None)  # Enforce minimum probability floor
    s = arr.sum()  # Compute total probability mass

    if s <= 0.0:  # Guard against degenerate vectors
        return np.full_like(arr, 1.0 / len(arr))  # Fallback to uniform distribution

    return cast(npt.NDArray[np.float64], arr / s)  # Return properly normalised probabilities


def _overlap_count(a: Iterable[int], b: Iterable[int]) -> int:
    """
    Count the number of overlapping values between two lists.
    Used to enforce diversity constraints between ticket lines.
    """
    return len(set(a) & set(b))  # Compute intersection cardinality


# =========================
# Main ticket generator
# =========================


def generate_ticket(
    pipeline: DataPipeline,
    block_ranges: dict[str, Any] | None = None,
    dynamic_sum_range_tuple: tuple[float, float] | None = None,
) -> list[dict[str, Any]]:
    """
    Generate NUM_LINES lottery lines using:
      - deep_learning_predictions as the FINAL probability surface
      - usage-based repetition penalties (diversity control only)
      - anti-overlap rejection sampling
      - positional block analysis filtering (when block_ranges is provided)
      - dynamic sum-range validation (when dynamic_sum_range_tuple is provided)

    Parameters
    ----------
    pipeline : Pipeline
        The pipeline object providing deep_learning_predictions.
    block_ranges : dict or None
        Output from block_analysis.compute_block_ranges().  When provided,
        candidate lines are filtered to match at least 4 positional buckets.
    dynamic_sum_range_tuple : tuple[float, float] or None
        (min_sum, max_sum) from sum_analysis.dynamic_sum_range().  When
        provided, candidate lines must have a sum within this range.

    No entropy computation occurs here.
    No probabilistic decay is applied here.
    """

    # ---------------------------------------------
    # Fetch deep learning probability predictions
    # ---------------------------------------------

    predictions = pipeline.get_data(
        "deep_learning_predictions"
    )  # Retrieve model output from pipeline
    expected_len = NUM_MAIN_NUMBERS + NUM_POWERBALLS  # era-aware: 40 + 10 pre-2026-09-16, 40 + 14 after

    # ---------------------------------------------
    # Safety fallback if predictions missing/invalid
    # ---------------------------------------------

    if (
        predictions is not None
        and len(predictions) == NUM_MAIN_NUMBERS + POWERBALL_MAX_OLD
        and NUM_POWERBALLS > POWERBALL_MAX_OLD
    ):
        # B2 (M7): a width-50 vector is a PRE-ERA model (40 mains + 10 PB).
        # Retain and explicitly map it instead of silently discarding to
        # uniform: keep the 40 main probabilities and the 1-10 PB masses,
        # and give the four new balls (11-14) the mean pre-era PB mass
        # (no information exists for them). safe_norm renormalises below.
        print(
            "Width-50 (pre-era) model output detected: explicitly mapping "
            "10 Powerball bins onto the current 14-ball pool (new balls get "
            "the mean pre-era mass)."
        )
        predictions = np.asarray(predictions, dtype=float)
        pb_old = predictions[NUM_MAIN_NUMBERS:]
        pb_new = np.concatenate([pb_old, np.full(NUM_POWERBALLS - POWERBALL_MAX_OLD, pb_old.mean())])
        predictions = np.concatenate([predictions[:NUM_MAIN_NUMBERS], pb_new])
        base_main_prob = safe_norm(predictions[:NUM_MAIN_NUMBERS])
        base_pb_prob = safe_norm(predictions[NUM_MAIN_NUMBERS:])
    elif predictions is None or len(predictions) != expected_len:  # Validate prediction vector
        print("Missing or invalid predictions. Using uniform fallback.")

        base_main_prob = (
            np.ones(NUM_MAIN_NUMBERS) / NUM_MAIN_NUMBERS
        )  # Uniform main-number distribution
        base_pb_prob = np.ones(NUM_POWERBALLS) / NUM_POWERBALLS  # Uniform Powerball distribution

    else:
        predictions = np.asarray(predictions, dtype=float)  # Ensure numeric array

        base_main_prob = safe_norm(
            predictions[:NUM_MAIN_NUMBERS]
        )  # Extract + normalise main-number probabilities
        base_pb_prob = safe_norm(
            predictions[NUM_MAIN_NUMBERS:]
        )  # Extract + normalise Powerball probabilities

    # ---------------------------------------------
    # Usage tracking (diversity control only)
    # ---------------------------------------------

    main_usage = np.zeros(NUM_MAIN_NUMBERS, dtype=int)  # Track how often each main number is used
    pb_usage = np.zeros(NUM_POWERBALLS, dtype=int)  # Track how often each Powerball is used

    ticket: list[dict[str, Any]] = []  # Store accepted ticket lines

    # ---------------------------------------------
    # Generate each ticket line
    # ---------------------------------------------

    for _ in range(NUM_LINES):  # Loop once per ticket line
        chosen_main = None  # Placeholder for accepted main numbers
        chosen_pb = None  # Placeholder for accepted Powerball

        for _ in range(MAX_RESAMPLE_TRIES):  # Rejection-sampling loop
            # -------------------------------------
            # Apply usage-based penalties
            # -------------------------------------

            main_penalty = np.power(
                MAIN_USAGE_PENALTY, main_usage
            )  # Compute per-number main penalties
            pb_penalty = np.power(PB_USAGE_PENALTY, pb_usage)  # Compute per-number PB penalties

            effective_main_prob = safe_norm(
                base_main_prob * main_penalty
            )  # Combine prediction + usage penalty
            effective_pb_prob = safe_norm(
                base_pb_prob * pb_penalty
            )  # Combine prediction + usage penalty

            # -------------------------------------
            # Sample candidate line
            # -------------------------------------

            cand_main = sorted(  # Sort for consistency/readability
                np.random.choice(
                    np.arange(1, NUM_MAIN_NUMBERS + 1),  # Main number domain
                    size=NUM_PER_LINE,  # Select 6 numbers
                    replace=False,  # No duplicates within a line
                    p=effective_main_prob,  # Probability-weighted sampling
                )
            )

            cand_pb = int(  # Sample Powerball
                np.random.choice(
                    np.arange(1, NUM_POWERBALLS + 1),  # Powerball domain
                    p=effective_pb_prob,  # Probability-weighted sampling
                )
            )

            # -------------------------------------
            # Constraint checks
            # -------------------------------------

            if pb_usage[cand_pb - 1] >= MAX_SAME_POWERBALL:  # Enforce PB repetition cap
                continue  # Reject candidate

            if any(  # Enforce overlap constraint
                _overlap_count(cand_main, prev["line"]) > MAX_OVERLAP_MAIN for prev in ticket
            ):
                continue  # Reject candidate

            # Positional block constraint (from Albert's Block Analysis)
            if block_ranges is not None and not validate_positional_ranges(
                cand_main, block_ranges, min_positions=4
            ):
                continue

            # Dynamic sum-range constraint
            if dynamic_sum_range_tuple is not None:
                min_sum, max_sum = dynamic_sum_range_tuple
                cand_sum = sum(cand_main)
                if cand_sum < min_sum or cand_sum > max_sum:
                    continue

            chosen_main = cand_main  # Accept main numbers
            chosen_pb = cand_pb  # Accept Powerball
            break  # Exit resampling loop

        # -----------------------------------------
        # Absolute fallback (extremely rare) — B1 (M5) fix: the fallback must
        # obey the SAME hard constraints as the normal path (overlap/PB caps,
        # block ranges, sum range). It rejection-samples from the base
        # distribution with its own bounded budget and NEVER emits a
        # violating ticket; if the constraints are unsatisfiable it raises
        # explicitly instead.
        # -----------------------------------------

        if chosen_main is None or chosen_pb is None:  # If no valid candidate found
            for _ in range(FALLBACK_RESAMPLE_TRIES):
                cand_main = sorted(
                    np.random.choice(
                        np.arange(1, NUM_MAIN_NUMBERS + 1),
                        size=NUM_PER_LINE,
                        replace=False,
                        p=base_main_prob,
                    )
                )
                cand_pb = int(
                    np.random.choice(
                        np.arange(1, NUM_POWERBALLS + 1),
                        p=base_pb_prob,
                    )
                )

                if pb_usage[cand_pb - 1] >= MAX_SAME_POWERBALL:
                    continue
                if any(
                    _overlap_count(cand_main, prev["line"]) > MAX_OVERLAP_MAIN
                    for prev in ticket
                ):
                    continue
                if block_ranges is not None and not validate_positional_ranges(
                    cand_main, block_ranges, min_positions=4
                ):
                    continue
                if dynamic_sum_range_tuple is not None:
                    min_sum, max_sum = dynamic_sum_range_tuple
                    if not (min_sum <= sum(cand_main) <= max_sum):
                        continue

                chosen_main = cand_main
                chosen_pb = cand_pb
                break

            if chosen_main is None or chosen_pb is None:
                raise RuntimeError(
                    "generate_ticket: no line satisfies the hard constraints "
                    f"(overlap<={MAX_OVERLAP_MAIN}, PB cap<={MAX_SAME_POWERBALL}, "
                    "block/sum ranges) after "
                    f"{MAX_RESAMPLE_TRIES}+{FALLBACK_RESAMPLE_TRIES} attempts. "
                    "Relax the constraints; a violating ticket is never emitted."
                )

        # -----------------------------------------
        # Commit accepted line
        # -----------------------------------------

        ticket.append(
            {  # Append final line to ticket
                "line": chosen_main,
                "powerball": chosen_pb,
            }
        )

        for n in chosen_main:  # Update main-number usage counts
            main_usage[n - 1] += 1

        pb_usage[chosen_pb - 1] += 1  # Update Powerball usage count

    # ---------------------------------------------
    # Persist and return final ticket
    # ---------------------------------------------

    save_current_ticket(ticket)  # Persist ticket to storage
    return ticket  # Return ticket to caller


def generate_ticket_safe(pipeline: DataPipeline) -> list[dict[str, Any]] | None:
    """Generate a ticket, surfacing hard-constraint failure as a clear error.

    Batch C (B1 carry-forward): generate_ticket raises RuntimeError when no
    line satisfies the hard constraints (it never emits a violating ticket).
    Callers (the CLI ticket path in main.py) must show a friendly message —
    not a traceback — and skip the ticket display. Returns None on failure.
    """
    try:
        return generate_ticket(pipeline)
    except RuntimeError as e:
        print(f"\n[ERROR] Ticket generation failed: {e}")
        print("No ticket was emitted. Relax the sum/block constraints and try again.")
        return None
