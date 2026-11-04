"""Regression tests for ML Powerball feature construction."""

from __future__ import annotations

import pytest

from powerball_rules import POWERBALL_MAX_NEW
from predict_ml import MIN_HISTORY, build_features_for_draw


def test_powerball_feature_block_supports_fourteen_numbers() -> None:
    """The 1-14 pool is detected as Powerball history, not main numbers."""
    draws = [
        (
            [((index + offset) % 40) + 1 for offset in range(6)],
            (index % POWERBALL_MAX_NEW) + 1,
            (index % 40) + 1,
            f"2026-09-{index + 1:02d}",
        )
        for index in range(MIN_HISTORY)
    ]

    rows = build_features_for_draw(draws, len(draws), range(1, POWERBALL_MAX_NEW + 1))

    assert len(rows) == POWERBALL_MAX_NEW
    assert [row["num"] for row in rows] == list(range(1, POWERBALL_MAX_NEW + 1))
    assert all(row["is_powerball"] for row in rows)


@pytest.mark.parametrize("powerball", [10, 11, 12, 13, 14])
def test_powerball_history_drives_upper_range_features(powerball: int) -> None:
    """PB 10-14 frequencies come from Powerball history, not main numbers."""
    draws = [
        ([1, 2, 3, 4, 5, 6], 1, 0, f"2026-09-{index + 1:02d}")
        for index in range(MIN_HISTORY - 1)
    ]
    draws.append(([1, 2, 3, 4, 5, 6], powerball, 0, "2026-09-30"))

    rows = build_features_for_draw(draws, len(draws), range(1, POWERBALL_MAX_NEW + 1))
    by_number = {row["num"]: row for row in rows}

    for number in (10, 11, 12, 13, 14):
        expected = 1.0 if number == powerball else 0.0
        assert by_number[number]["features"][1] == expected
