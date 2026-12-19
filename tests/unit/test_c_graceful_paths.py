"""Batch C (B1/B2 carry-forward) — graceful failure + None Powerball.

- generate_ticket's B1 hard-constraint RuntimeError must be surfaced as a
  clear, friendly error (no traceback) on the CLI ticket path. There is no
  Streamlit caller of steps.generate_ticket (the wizard uses wheel_generator,
  whose ValueError is handled in test_c_guarantee_metadata.py).
- Prediction.powerball may be None (B2): rendering must show "—"/"no data",
  never 0 and never the literal string "None".
- Empty history must not crash the ensemble data path used by the UI.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest

# NOTE: tests import steps.generate_ticket / lotto_wheels INSIDE the test
# functions and never import `main`: main's import chain eagerly pulls
# sklearn/joblib, whose import-time UserWarning would add a 10th warning to
# the 9-warning baseline. The CLI wiring is checked via source inspection.


def _pb0_draws(count: int = 40):
    """Pre-launch history: every row pb=0 (legitimate before 2001-02-17)."""
    draws = []
    d = date(1990, 1, 6)
    for i in range(count):
        nums = sorted((i * 6 + j) % 40 + 1 for j in range(6))
        bonus = next(n for n in range(1, 41) if n not in nums)
        draws.append((nums, 0, bonus, d.isoformat()))
        d += timedelta(days=7)
    return draws


def _valid_draws(count: int = 40):
    draws = []
    d = date(2010, 1, 2)
    for i in range(count):
        nums = sorted((i * 6 + j) % 40 + 1 for j in range(6))
        bonus = next(n for n in range(1, 41) if n not in nums)
        draws.append((nums, (i % 10) + 1, bonus, d.isoformat()))
        d += timedelta(days=7)
    return draws


class TestGenerateTicketGraceful:
    def test_runtime_error_friendly_no_traceback(self, monkeypatch, capsys):
        import steps.generate_ticket as gt

        def _raise(_pipeline):
            raise RuntimeError(
                "generate_ticket: no line satisfies the hard constraints "
                "(overlap<=2, PB cap<=2, block/sum ranges) after 300+200 attempts. "
                "Relax the constraints; a violating ticket is never emitted."
            )

        monkeypatch.setattr(gt, "generate_ticket", _raise)
        result = gt.generate_ticket_safe(object())
        assert result is None
        out = capsys.readouterr().out
        assert "[ERROR]" in out
        assert "hard constraints" in out
        assert "Traceback" not in out

    def test_success_path_returns_ticket(self, monkeypatch):
        import steps.generate_ticket as gt

        ticket = [{"line": [1, 2, 3, 4, 5, 6], "powerball": 7}]
        monkeypatch.setattr(gt, "generate_ticket", lambda _p: ticket)
        assert gt.generate_ticket_safe(object()) == ticket

    def test_cli_ticket_path_uses_safe_wrapper(self):
        """main.py's ticket path calls the wrapper (no raw traceback path)."""
        source = (Path(__file__).resolve().parents[2] / "main.py").read_text(
            encoding="utf-8"
        )
        assert "from steps.generate_ticket import generate_ticket, generate_ticket_safe" in source
        assert "new_ticket = generate_ticket_safe(pipeline)" in source
        assert "if new_ticket is None:" in source


class TestNonePowerballRendering:
    def test_predict_cmd_renders_dash_not_none(self, capsys):
        from lotto_wheels import predict_cmd

        predict_cmd(_pb0_draws())
        out = capsys.readouterr().out
        assert "PB None" not in out, "None Powerball must not render as 'None'"
        assert "PB 0" not in out, "None Powerball must not render as 0"
        assert "PB —" in out

    def test_predict_cmd_valid_pb_unchanged(self, capsys):
        from lotto_wheels import predict_cmd

        predict_cmd(_valid_draws())
        out = capsys.readouterr().out
        assert "PB None" not in out
        import re

        assert re.search(r"PB \d+", out), "valid Powerball still renders as a number"


class TestEmptyHistoryEnsemble:
    def test_predict_all_empty_history_no_crash(self):
        from ensemble import EnsemblePredictor

        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE draws (draw_id INTEGER PRIMARY KEY, draw_date TEXT, "
            "numbers TEXT, bonus INTEGER, powerball INTEGER)"
        )
        ep = EnsemblePredictor(conn)
        ep.fit_weights(validation_draws=10)
        preds = ep.predict_all(main_top=20, bonus_top=5, pb_top=3)
        conn.close()
        assert set(preds) >= {"main", "bonus", "powerball", "ensemble_weights"}
        assert preds["bonus"] == []
        # No era-valid PB observations -> zero probability mass (UI shows "no data")
        assert all(prob == 0 for _n, prob in preds["powerball"])
