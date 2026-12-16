"""C2b regression tests: alert.py must score with the official division rules.

Audit 2026-12-15, C2/C2b: alert.py scored wheels with the deprecated private
DIVISIONS table — an exact 6-match with a PB miss produced no Div 1 (jackpot
alerted as $0 for that ticket), 5+PB was mislabelled Div 2, and the bonus ball
and rule era were ignored entirely.

Expected totals use the deterministic offline fallback prizes
(prize_calculator.fetch_payouts -> None): FALLBACK_LOTTO {1: 1e6, 2: 30000,
3: 1000, 5: 60, 7: 20}, PB parimutuel 1-6 = 0, PB Div 7 post = 20, Div 8 = 12.
"""

from __future__ import annotations

import sys

import pytest

import alert
import prize_calculator

JACKPOT_DRAW = [9, 11, 12, 14, 38, 39]
DIV8_DRAW = [9, 11, 20, 21, 22, 23]  # 2 single1 pool numbers (9, 11)


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prize_calculator, "fetch_payouts", lambda *a, **k: None)


class TestAlertOfficialScoring:
    def test_jackpot_pb_miss_alerts_division_1(
        self, offline: None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Exact jackpot7 ticket, PB miss -> Div 1 $1,000,000 + 6x Div 3.

        Pre-fix bug: the 6-match scored nothing; jackpot7 alerted $6,000.
        """
        results = alert.check_draw(JACKPOT_DRAW, 5, "2026-10-01")
        body = alert.build_message(results, JACKPOT_DRAW, 5, "2026-10-01")
        assert "Div 1 (6)" in body, body
        assert "1,006,000" in body, body

    def test_jackpot_pb_hit_uses_official_labels(self, offline: None) -> None:
        """PB hit -> Div 1 (6)+PB and Div 3 (5)+PB (not legacy 'Div 2 (5+PB)')."""
        results = alert.check_draw(JACKPOT_DRAW, 3, "2026-10-01")
        body = alert.build_message(results, JACKPOT_DRAW, 3, "2026-10-01")
        assert "Div 1 (6)+PB" in body, body
        assert "Div 3 (5)+PB" in body, body
        assert "Div 2 (5+PB)" not in body
        assert "1,006,000" in body, body

    def test_bonus_upgrades_are_scored(self, offline: None) -> None:
        """Bonus 40 upgrades the six 5-match jackpot7 tickets to Div 2."""
        results = alert.check_draw(JACKPOT_DRAW, 5, "2026-10-01", draw_bonus=40)
        body = alert.build_message(results, JACKPOT_DRAW, 5, "2026-10-01")
        assert "Div 2 (5+bonus)*" in body, body
        assert "1,180,000" in body, body

    @pytest.mark.parametrize(
        "draw_date,expect_div8", [("2026-09-12", False), ("2026-09-16", True)]
    )
    def test_division_8_era_rule(
        self, offline: None, draw_date: str, expect_div8: bool
    ) -> None:
        """2 main + bonus + PB alerts Div 8 ($12 x3) only post-2026-09-16."""
        results = alert.check_draw(DIV8_DRAW, 3, draw_date, draw_bonus=12)
        body = alert.build_message(results, DIV8_DRAW, 3, draw_date)
        if expect_div8:
            assert "Div 8 (2+bonus+PB)" in body, body
            assert "36" in body
        else:
            assert "Div 8" not in body
            assert "No winning wheels for this draw." in body

    def test_no_wins_message_unchanged(self, offline: None) -> None:
        # 4, 6, 20-23 appear in no preset pool -> zero overlap everywhere.
        nums = [4, 6, 20, 21, 22, 23]
        results = alert.check_draw(nums, 5, "2026-10-01")
        body = alert.build_message(results, nums, 5, "2026-10-01")
        assert "No winning wheels for this draw." in body

    def test_main_dry_run_custom_draw_reports_div1(
        self, offline: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(
            sys,
            "argv",
            ["alert.py", "--dry-run", "--draw", "9,11,12,14,38,39", "--pb", "5"],
        )
        alert.main()
        out = capsys.readouterr().out
        assert "|  PB 5" in out
        assert "Div 1 (6)" in out, out
        assert "1,006,000" in out, out
