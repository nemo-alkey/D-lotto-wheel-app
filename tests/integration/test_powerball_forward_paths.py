"""Regression coverage for current-rule Powerball input and generation paths."""

from __future__ import annotations

import io
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image as PILImage

from powerball_rules import POWERBALL_MAX_NEW

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_abbreviated_wheel_uses_current_powerball_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import abbreviated_wheel

    monkeypatch.setattr(abbreviated_wheel, "DB_PATH", tmp_path / "missing.db")

    # Batch C (M10/C1) update — this test previously encoded the OLD wrong
    # behavior: with no DB it asserted get_hot_powerball() == 14 via a silent
    # random.randint fallback (monkeypatched to return the upper bound).
    # The fix removes that fallback: no era-valid PB history -> None
    # (the UI renders "no data"), never 0 and never a random substitute.
    # random.randint now raises to prove it is never consulted.
    def _no_random(low: int, high: int) -> int:
        raise AssertionError("hot Powerball must not fall back to random sampling")

    monkeypatch.setattr(abbreviated_wheel.random, "randint", _no_random)

    assert abbreviated_wheel.PB_MAX == POWERBALL_MAX_NEW
    assert abbreviated_wheel.get_hot_powerball() is None
    source = (PROJECT_ROOT / "abbreviated_wheel.py").read_text(encoding="utf-8")
    assert 'st.number_input("Fixed Powerball", min_value=1, max_value=PB_MAX, value=7)' in source


def test_alert_custom_draw_accepts_current_maximum(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import alert

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "alert.py",
            "--dry-run",
            "--draw",
            "1,2,3,4,5,6",
            "--pb",
            str(POWERBALL_MAX_NEW),
        ],
    )
    alert.main()
    assert f"|  PB {POWERBALL_MAX_NEW}" in capsys.readouterr().out


def test_alert_custom_draw_rejects_fifteen(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import alert

    monkeypatch.setattr(
        sys,
        "argv",
        ["alert.py", "--dry-run", "--draw", "1,2,3,4,5,6", "--pb", "15"],
    )
    with pytest.raises(SystemExit):
        alert.main()
    assert f"must be 1–{POWERBALL_MAX_NEW}" in capsys.readouterr().out


def test_key_number_wheel_accepts_current_maximum(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import key_number_wheel

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "key_number_wheel.py",
            "--pool",
            "1,2,3,4,5,6",
            "--key",
            "1",
            "--powerball",
            str(POWERBALL_MAX_NEW),
        ],
    )
    assert key_number_wheel.main() == 0
    output = tmp_path / f"key_wheel_pb{POWERBALL_MAX_NEW}.txt"
    assert f"PB:{POWERBALL_MAX_NEW}" in output.read_text(encoding="utf-8")


def test_key_number_wheel_rejects_fifteen(monkeypatch: pytest.MonkeyPatch) -> None:
    import key_number_wheel

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "key_number_wheel.py",
            "--pool",
            "1,2,3,4,5,6",
            "--key",
            "1",
            "--powerball",
            "15",
        ],
    )
    assert key_number_wheel.main() == 1


@pytest.mark.parametrize("powerball", [POWERBALL_MAX_NEW, POWERBALL_MAX_NEW + 1])
def test_ocr_powerball_bound_is_current_maximum(
    monkeypatch: pytest.MonkeyPatch, powerball: int
) -> None:
    # Optional monitor imports may load .env; do not leak it into later tests.
    with patch.dict(os.environ):
        import live_draw_monitor

    image = io.BytesIO()
    PILImage.new("RGB", (1, 1), color="white").save(image, format="PNG")
    monkeypatch.setattr(live_draw_monitor, "OCR_ENGINE", "pytesseract")
    monkeypatch.setattr(
        live_draw_monitor,
        "pytesseract",
        SimpleNamespace(
            image_to_string=lambda *_args, **_kwargs: f"1 2 3 4 5 6 7 {powerball}"
        ),
    )

    _main, _bonus, extracted_pb = live_draw_monitor.extract_numbers_ocr(image.getvalue())
    assert extracted_pb == (powerball if powerball <= POWERBALL_MAX_NEW else None)


def test_check_wheel_accepts_current_maximum(monkeypatch: pytest.MonkeyPatch) -> None:
    import lotto_wheels
    import prize_calculator

    monkeypatch.setattr(lotto_wheels, "load_draws", lambda: [])
    # C2b: the stub must return the official division fields, because
    # check_wheel now scores via score_wheel -> resolve_divisions.
    def _stub_prize(m, b, p, draw_date=None):
        ld, pd = prize_calculator.resolve_divisions(m, b, p, draw_date=draw_date)
        return {"total_prize": 0.0, "is_estimated": True, "main_division": ld, "pb_division": pd}

    monkeypatch.setattr(prize_calculator, "get_prize_for_matches", _stub_prize)
    lotto_wheels.check_wheel("single1", "1,2,3,4,5,6", POWERBALL_MAX_NEW)


def test_check_wheel_rejects_fifteen() -> None:
    import lotto_wheels

    with pytest.raises(SystemExit):
        lotto_wheels.check_wheel("single1", "1,2,3,4,5,6", POWERBALL_MAX_NEW + 1)


def test_lucky_dip_empty_history_fallback_uses_current_maximum(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import lotto_wheels

    calls: list[tuple[int, int]] = []

    def upper_bound(low: int, high: int) -> int:
        calls.append((low, high))
        return high

    monkeypatch.setattr(lotto_wheels.random, "randint", upper_bound)
    lotto_wheels.lucky_dip([])

    assert calls == [(1, POWERBALL_MAX_NEW)]
    assert f"PB {POWERBALL_MAX_NEW}" in capsys.readouterr().out
