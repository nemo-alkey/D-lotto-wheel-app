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


class _FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def __iter__(self):
        return iter(self._rows)


class _FakeConnection:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows
        self.closed = False

    def execute(self, query: str) -> _FakeResult:
        if "GROUP BY" in query:
            return _FakeResult([])
        if "ORDER BY draw_date" in query:
            return _FakeResult([(row[0],) for row in self._rows])
        if "SELECT draw_date, numbers, bonus, powerball FROM draws" in query:
            return _FakeResult(self._rows)
        raise AssertionError(f"Unexpected query: {query}")

    def close(self) -> None:
        self.closed = True


class _FakeEngine:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.connection = _FakeConnection(rows)

    def connect(self) -> _FakeConnection:
        return self.connection


def test_validate_db_uses_each_rows_powerball_era(monkeypatch: pytest.MonkeyPatch) -> None:
    import database_engine

    rows = [
        ("2026-09-12", "1,2,3,4,5,6", 7, 10),
        ("2026-09-13", "1,2,3,4,5,6", 7, 11),
        ("2026-09-16", "1,2,3,4,5,6", 7, 14),
        ("2026-09-17", "1,2,3,4,5,6", 7, 15),
    ]
    engine = _FakeEngine(rows)
    monkeypatch.setattr(database_engine, "get_engine", lambda: engine)

    issues = data_pipeline.validate_db()

    assert issues["bad_pb"] == [
        "2026-09-13: powerball 11",
        "2026-09-17: powerball 15",
    ]
    assert issues["bad_numbers"] == []
    assert issues["bad_bonus"] == []
    assert engine.connection.closed
