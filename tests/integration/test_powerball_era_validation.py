"""Regression coverage for era-aware Powerball validation in B2 paths."""

from __future__ import annotations

import sys
from typing import Any

import pytest

import backtest
import data_pipeline
from powerball_rules import POWERBALL_MAX_NEW


def test_backtest_scoring_validates_powerball_per_draw_era(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert backtest._powerball_for_scoring(10, None, "2026-09-12") == 10
    assert backtest._powerball_for_scoring(1, 14, "2026-09-16") == 14

    with pytest.raises(ValueError, match="valid 1-10"):
        backtest._powerball_for_scoring(1, 11, "2026-09-12")
    with pytest.raises(ValueError, match="valid 1-14"):
        backtest._powerball_for_scoring(1, 15, "2026-09-16")

    import prize_calculator

    monkeypatch.setattr(
        backtest,
        "load_draws",
        lambda: [([1, 2, 3, 4, 5, 6], 1, 7, "2026-09-12")],
    )
    monkeypatch.setitem(
        backtest.GUARANTEES,
        "single1",
        ("", lambda _overlap: False, lambda _matches, _overlap: False),
    )
    monkeypatch.setattr(prize_calculator, "fetch_payouts", lambda: None)

    with pytest.raises(SystemExit) as exc_info:
        backtest.backtest("single1", 1, draw_pb_override=14)

    assert exc_info.value.code == 1
    assert (
        "Error: --draw-pb 14 is invalid for draw 2026-09-12 "
        "(pre_2026_09_16 era)"
    ) in capsys.readouterr().out


def test_backtest_cli_accepts_current_maximum(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def capture_backtest(
        wheel_name: str, num_draws: int | None, draw_pb_override: int | None = None
    ) -> None:
        captured.update(
            wheel_name=wheel_name,
            num_draws=num_draws,
            draw_pb_override=draw_pb_override,
        )

    monkeypatch.setattr(backtest, "backtest", capture_backtest)
    monkeypatch.setattr(
        sys,
        "argv",
        ["backtest.py", "--wheel", "single1", "--draw-pb", str(POWERBALL_MAX_NEW)],
    )

    backtest.main()

    assert captured == {
        "wheel_name": "single1",
        "num_draws": None,
        "draw_pb_override": POWERBALL_MAX_NEW,
    }


def test_backtest_cli_rejects_fifteen(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["backtest.py", "--wheel", "single1", "--draw-pb", "15"],
    )

    with pytest.raises(SystemExit) as exc_info:
        backtest.main()

    assert exc_info.value.code == 1
    assert f"must be between 1 and {POWERBALL_MAX_NEW}" in capsys.readouterr().out


# Batch A (M1): the previous _FakeConnection accepted raw SQL strings, which
# masked the SQLAlchemy 2.x ObjectNotExecutableError crash in validate_db.
# This test now uses a REAL temp SQLite engine, so reintroducing raw-string
# execute() fails here immediately.


def test_validate_db_uses_each_rows_powerball_era(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    import database_engine
    from sqlalchemy import text

    eng = database_engine.create_engine(f"sqlite:///{tmp_path / 'era_validate.db'}")
    monkeypatch.setattr(database_engine, "get_engine", lambda: eng)
    rows = [
        ("2026-09-12", "1,2,3,4,5,6", 7, 10),
        ("2026-09-13", "1,2,3,4,5,6", 7, 11),
        ("2026-09-16", "1,2,3,4,5,6", 7, 14),
        ("2026-09-17", "1,2,3,4,5,6", 7, 15),
    ]
    with eng.connect() as conn:
        conn.execute(
            text(
                "CREATE TABLE draws (draw_id INTEGER PRIMARY KEY, "
                "draw_date TEXT NOT NULL UNIQUE, numbers TEXT NOT NULL, "
                "bonus INTEGER, powerball INTEGER)"
            )
        )
        for i, (d, n, b, p) in enumerate(rows, 1):
            conn.execute(
                text(
                    "INSERT INTO draws (draw_id, draw_date, numbers, bonus, powerball) "
                    "VALUES (:i, :d, :n, :b, :p)"
                ),
                {"i": i, "d": d, "n": n, "b": b, "p": p},
            )
        conn.commit()

    try:
        issues = data_pipeline.validate_db()
    finally:
        eng.dispose()

    assert issues["bad_pb"] == [
        "2026-09-13: powerball 11",
        "2026-09-17: powerball 15",
    ]
    assert issues["bad_numbers"] == []
    assert issues["bad_bonus"] == []
