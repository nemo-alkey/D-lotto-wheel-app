"""C2b regression tests: API POST /check must use the official division rules.

Audit 2026-12-15, C2/C2b: api.py's /check endpoint duplicated the deprecated
private DIVISIONS scoring — a 6-match with a PB miss returned $0 for that
ticket, 5+PB was mislabelled Div 2, and bonus/era were ignored.

Calls the endpoint function directly (no TestClient/lifespan, no DB).
Expected totals use offline fallback prizes (fetch_payouts -> None).
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

import api
import prize_calculator

JACKPOT_DRAW = [9, 11, 12, 14, 38, 39]
SINGLE1_DRAW = [9, 11, 12, 14, 20, 21]  # 4 pool numbers; 1x4-match, 8x3-match
DIV8_DRAW = [9, 11, 20, 21, 22, 23]


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prize_calculator, "fetch_payouts", lambda *a, **k: None)


def _check(wheel: str, draw: list[int], pb: int, **extra) -> dict:
    return api.check_wheel(api.CheckRequest(wheel=wheel, draw=draw, powerball=pb, **extra))


def _by_label(resp: dict) -> dict[str, dict]:
    return {d["division"]: d for d in resp["divisions"]}


class TestApiCheckOfficialScoring:
    def test_six_match_pb_miss_returns_division_1(self, offline: None) -> None:
        resp = _check("jackpot7", JACKPOT_DRAW, 5)
        divs = _by_label(resp)
        assert "Div 1 (6)" in divs, resp
        assert divs["Div 1 (6)"]["winners"] == 1
        assert divs["Div 3 (5)"]["winners"] == 6
        assert resp["total_prize"] == pytest.approx(1_006_000.0)

    def test_six_match_pb_hit_returns_div1_plus_pb(self, offline: None) -> None:
        resp = _check("jackpot7", JACKPOT_DRAW, 3)
        divs = _by_label(resp)
        assert "Div 1 (6)+PB" in divs, resp
        assert "Div 3 (5)+PB" in divs, resp
        assert "Div 2 (5+PB)" not in divs  # 5 without bonus is Div 3
        assert resp["total_prize"] == pytest.approx(1_006_000.0)

    def test_five_match_with_bonus_upgrades_to_div2(self, offline: None) -> None:
        resp = _check("jackpot7", JACKPOT_DRAW, 5, bonus=40)
        divs = _by_label(resp)
        assert divs["Div 1 (6)"]["winners"] == 1
        assert divs["Div 2 (5+bonus)*"]["winners"] == 6
        assert resp["total_prize"] == pytest.approx(1_180_000.0)

    def test_four_and_three_match_pb_miss_regression(self, offline: None) -> None:
        resp = _check("single1", SINGLE1_DRAW, 5)
        divs = _by_label(resp)
        assert divs["Div 5 (4)"]["winners"] == 1
        assert divs["Div 7 (3)"]["winners"] == 8
        assert resp["total_prize"] == pytest.approx(220.0)

    def test_four_and_three_match_pb_hit_post_era(self, offline: None) -> None:
        resp = _check("single1", SINGLE1_DRAW, 3)
        divs = _by_label(resp)
        assert "Div 5 (4)+PB" in divs, resp
        assert divs["Div 7 (3)+PB"]["winners"] == 8
        assert "Div 4 (4+PB)" not in divs
        # 60 + 8 * (20 lotto + 20 PB Div 7 post-change)
        assert resp["total_prize"] == pytest.approx(380.0)

    def test_three_match_with_bonus_upgrades_to_div6(self, offline: None) -> None:
        resp = _check("single1", SINGLE1_DRAW, 5, bonus=17)
        divs = _by_label(resp)
        assert divs["Div 5 (4)"]["winners"] == 1
        assert divs["Div 6 (3+bonus)*"]["winners"] == 6
        assert divs["Div 7 (3)"]["winners"] == 2
        assert resp["total_prize"] == pytest.approx(60 + 6 * 40 + 2 * 20)

    @pytest.mark.parametrize(
        "draw_date,expect_div8", [("2026-09-12", False), ("2026-09-16", True)]
    )
    def test_division_8_era_rule(
        self, offline: None, draw_date: str, expect_div8: bool
    ) -> None:
        resp = _check("single1", DIV8_DRAW, 3, bonus=12, draw_date=draw_date)
        divs = _by_label(resp)
        if expect_div8:
            assert divs["Div 8 (2+bonus+PB)"]["winners"] == 3
            assert resp["total_prize"] == pytest.approx(36.0)
        else:
            assert "Div 8 (2+bonus+PB)" not in divs
            assert resp["total_prize"] == pytest.approx(0.0)

    def test_response_contract_preserved(self, offline: None) -> None:
        resp = _check("jackpot7", JACKPOT_DRAW, 5)
        for key in (
            "wheel",
            "draw",
            "powerball",
            "wheel_powerball",
            "pool_overlap",
            "ticket_count",
            "cost",
            "divisions",
            "total_prize",
            "net",
            "roi_pct",
        ):
            assert key in resp, key
        assert resp["wheel"] == "jackpot7"
        assert resp["draw"] == sorted(JACKPOT_DRAW)
        assert resp["ticket_count"] == 7
        assert resp["cost"] == pytest.approx(10.5)


class TestApiCheckValidationUnchanged:
    def test_unknown_wheel_404(self, offline: None) -> None:
        with pytest.raises(HTTPException) as exc:
            _check("ghost", JACKPOT_DRAW, 5)
        assert exc.value.status_code == 404

    def test_duplicate_draw_400(self, offline: None) -> None:
        with pytest.raises(HTTPException) as exc:
            _check("jackpot7", [9, 9, 12, 14, 38, 39], 5)
        assert exc.value.status_code == 400

    def test_out_of_range_400(self, offline: None) -> None:
        with pytest.raises(HTTPException) as exc:
            _check("jackpot7", [9, 11, 12, 14, 38, 41], 5)
        assert exc.value.status_code == 400
