"""Regression tests for current-era legacy pipeline feature dimensions."""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
import pytest

from pipeline import DataPipeline
from steps import markov, redundancy


def _history() -> list[dict[str, Any]]:
    return [
        {
            "numbers": [1, 2, 3, 4, 5, 6],
            "powerball": 1,
            "draw_date": "2026-09-16",
        },
        {
            "numbers": [7, 8, 9, 10, 11, 12],
            "powerball": 14,
            "draw_date": "2026-09-17",
        },
        {
            "numbers": [13, 14, 15, 16, 17, 18],
            "powerball": 1,
            "draw_date": "2026-09-19",
        },
    ]


def _markov_pipeline(redundancy_width: int) -> DataPipeline:
    pipeline = DataPipeline()
    pipeline.add_data("historical_data", _history())
    pipeline.add_data("number_to_cluster", np.zeros(markov.NUM_TOTAL, dtype=int))
    pipeline.add_data("redundancy", np.ones(redundancy_width) / redundancy_width)
    return pipeline


def test_sequential_features_produces_current_pipeline_width() -> None:
    pipeline = DataPipeline()
    pipeline.add_data("historical_data", _history())

    redundancy.sequential_features(pipeline)
    features = pipeline.get_data("redundancy")

    assert isinstance(features, np.ndarray)
    assert features.shape == (redundancy.NUM_TOTAL_NUMBERS,)
    assert features.shape == (54,)


def test_markov_valid_width_does_not_warn_or_use_uniform_fallback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pipeline = _markov_pipeline(markov.NUM_TOTAL)
    fallback_calls: list[tuple[Any, ...]] = []
    real_ones = markov.np.ones

    def track_ones(*args: Any, **kwargs: Any) -> Any:
        if args and args[0] == markov.NUM_TOTAL:
            fallback_calls.append(args)
        return real_ones(*args, **kwargs)

    monkeypatch.setattr(markov.np, "ones", track_ones)
    with caplog.at_level(logging.WARNING):
        markov.markov_features(pipeline)

    assert "Cluster/redundancy dimension mismatch." not in caplog.text
    assert fallback_calls == []
    assert pipeline.get_data("markov_features").shape == (markov.NUM_TOTAL,)


def test_markov_rejects_legacy_width_with_uniform_fallback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Supplying a valid 54-wide cluster map isolates the 50-wide redundancy guard.
    pipeline = _markov_pipeline(50)

    with caplog.at_level(logging.WARNING):
        markov.markov_features(pipeline)

    assert "Cluster/redundancy dimension mismatch." in caplog.text
    np.testing.assert_allclose(
        pipeline.get_data("markov_features"),
        np.ones(markov.NUM_TOTAL) / markov.NUM_TOTAL,
    )


def test_redundancy_and_markov_module_dimensions_match() -> None:
    """Align module-level dimensions across the legacy feature stages.

    generate_ticket derives expected_len locally and exposes no NUM_TOTAL
    module-level constant, so it is intentionally not part of this assertion.
    """
    assert redundancy.NUM_TOTAL_NUMBERS == markov.NUM_TOTAL
