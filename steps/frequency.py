## Modified By: Callam
## Project: Lotto Generator
## Purpose of File: To Analyze and Normalize Lottery Number Frequencies (fixed)
## Description:
## Computes normalized frequency for main (1..40) and Powerball (era-aware:
## 1..10 before 2026-09-16, 1..14 after — powerball_rules is the source).
## Handles powerball values that may be stored as ints or lists.
## Stores "number_frequency" (40,), "powerball_frequency" (NUM_POWERBALL,),
## and "number_frequency_combined" (40+NUM_POWERBALL,) in the pipeline.

import logging  # Logging for warnings and progress messages
from numbers import Integral  # Accepts numpy ints too (D/m12)
from typing import Any  # Allows flexible typing for the pipeline object

import numpy as np  # Numerical library for fast counting and normalization

logging.basicConfig(  # Configure global logging behavior
    level=logging.INFO,  # Show INFO level and above
    format="%(asctime)s - %(levelname)s - %(message)s",  # Timestamped log format
)

from era_features import powerball_pool_size

NUM_MAIN = 40  # Total possible main lottery numbers (1–40)
NUM_POWERBALL = powerball_pool_size()  # era-aware: 10 pre-2026-09-16, 14 after
TOTAL_NUM = NUM_MAIN + NUM_POWERBALL  # Combined output width (50 pre / 54 post)


def analyze_number_frequency(pipeline: Any) -> None:
    """
    Computes correct global frequencies across *all* historical draws.

    Outputs:
        pipeline["number_frequency"]           -> shape (40,)
        pipeline["powerball_frequency"]        -> shape (NUM_POWERBALL,)
            era-aware: (10,) before 2026-09-16, (14,) after
        pipeline["number_frequency_combined"]  -> shape (40+NUM_POWERBALL,)
            (50,) pre-change, (54,) post-change
    """

    historical_data = pipeline.get_data("historical_data")  # Retrieve stored historical draws

    if not historical_data:  # If no data exists, cannot compute frequencies
        logging.warning("No historical data available for frequency analysis.")
        pipeline.add_data("number_frequency", np.ones(NUM_MAIN) / NUM_MAIN)  # Uniform fallback
        pipeline.add_data(
            "powerball_frequency", np.ones(NUM_POWERBALL) / NUM_POWERBALL
        )  # Uniform fallback
        pipeline.add_data(
            "number_frequency_combined", np.ones(TOTAL_NUM) / TOTAL_NUM
        )  # Combined uniform fallback
        return  # Exit early

    # ----------------------
    # MAIN NUMBERS
    # ----------------------
    all_main = []  # Collect every valid main number ever drawn

    for draw in historical_data:  # Loop through every historical draw
        nums = draw.get("numbers") or []  # Get main numbers list safely
        for n in nums:  # Check each number in the draw
            # D (m12): Integral accepts numpy ints (isinstance(n, int) rejected them)
            if isinstance(n, Integral) and not isinstance(n, bool) and 1 <= n <= NUM_MAIN:
                all_main.append(n)  # Store valid number

    if all_main:  # Only compute if at least one valid number exists
        counts_main = np.bincount(  # Count occurrences of each number
            np.array(all_main, dtype=int) - 1,  # Convert to 0-based indices
            minlength=NUM_MAIN,  # Ensure length is exactly 40
        )
        number_frequency = counts_main / counts_main.sum()  # Normalize to probabilities
    else:
        number_frequency = np.ones(NUM_MAIN) / NUM_MAIN  # Uniform fallback

    # ----------------------
    # POWERBALL (current era only — never mix 1-10 / 1-14 distributions;
    # main numbers above may still use all history)
    # ----------------------
    from era_features import current_rule_era, filter_draws_by_era

    era_draws = filter_draws_by_era(historical_data, current_rule_era())
    all_pbs = []  # Collect every valid Powerball of the current era

    for draw in era_draws:  # Loop through current-era draws only
        pb = draw.get("powerball")  # Powerball may be int or list

        if isinstance(pb, Integral) and not isinstance(pb, bool) and 1 <= pb <= NUM_POWERBALL:
            all_pbs.append(pb)

        elif isinstance(pb, list):  # Some data sources store PB as list
            for p in pb:
                if isinstance(p, Integral) and not isinstance(p, bool) and 1 <= p <= NUM_POWERBALL:
                    all_pbs.append(p)

    if all_pbs:  # Only compute if at least one valid PB exists
        counts_pb = np.bincount(  # Count PB occurrences
            np.array(all_pbs, dtype=int) - 1,  # Convert to 0-based index
            minlength=NUM_POWERBALL,  # Ensure era-correct length (10 or 14)
        )
        powerball_frequency = counts_pb / counts_pb.sum()  # Normalize to probabilities
    else:
        powerball_frequency = np.ones(NUM_POWERBALL) / NUM_POWERBALL  # Uniform fallback

    # ----------------------
    # INVALID ENTRY LOGGING
    # ----------------------
    invalid_main = [  # Detect invalid main numbers for logging
        n
        for draw in historical_data
        for n in (draw.get("numbers") or [])
        if not (isinstance(n, Integral) and not isinstance(n, bool) and 1 <= n <= NUM_MAIN)
    ]

    invalid_pb = []  # Detect invalid PB entries (current era only — pre-era
    # 1-10 values are not "invalid" for post-era width 14, just out of scope)

    for draw in era_draws:
        pb = draw.get("powerball")

        if pb is None:
            continue

        # D (m12): pb=0 is the legitimate pre-Powerball representation,
        # not an "invalid" value — never log it as such.
        if pb == 0:
            continue

        if isinstance(pb, Integral) and not isinstance(pb, bool):
            if not (1 <= pb <= NUM_POWERBALL):
                invalid_pb.append(pb)

        elif isinstance(pb, list):
            for p in pb:
                if p == 0:
                    continue
                if not (isinstance(p, Integral) and not isinstance(p, bool) and 1 <= p <= NUM_POWERBALL):
                    invalid_pb.append(p)
        else:
            invalid_pb.append(pb)

    if invalid_main:  # Log once if bad main numbers were found
        logging.warning("Invalid main numbers ignored: %s", sorted(set(invalid_main)))

    if invalid_pb:  # Log once if bad PB numbers were found
        logging.warning("Invalid powerball numbers ignored: %s", sorted(set(invalid_pb)))

    # ----------------------
    # SAVE
    # ----------------------
    pipeline.add_data("number_frequency", number_frequency)  # Store main probabilities (40,)
    pipeline.add_data("powerball_frequency", powerball_frequency)  # PB probabilities (era width,)
    pipeline.add_data(
        "number_frequency_combined",
        np.concatenate([number_frequency, powerball_frequency]),  # Combined (40+era width,)
    )

    logging.info("Number frequency analysis completed.")  # Confirm completion
