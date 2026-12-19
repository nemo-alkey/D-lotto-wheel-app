"""C2 regression tests: check_wheel must score with the official division rules.

Audit 2026-12-15, finding C2: the private DIVISIONS table in lotto_wheels.py
has no "6 main matches without Powerball" tier, so an exact 6-match ticket
whose Powerball missed was scored as $0. Official rules (prize_calculator.
resolve_divisions): 6 main = Lotto Division 1 regardless of PB; a PB hit adds
the corresponding Powerball division; era rules apply (PB Div 7 $15 pre /
$20 post 2026-09-16, Div 8 post only).

Phase A (pre-fix): assertions target check_wheel's printed output, the only
observable surface before the fix. Expected totals use the deterministic
offline fallback prizes (prize_calculator.fetch_payouts -> None):
FALLBACK_LOTTO = {1: 1e6, 3: 1000, 5: 60, 7: 20, ...}, PB parimutuel 1-6 = 0,
PB Div 7 post = 20.
"""

from __future__ import annotations

import pytest

import lotto_wheels
import prize_calculator

# Post-change era draw dates so PB Div 7 fallback = $20.
JACKPOT_DRAW = [9, 11, 12, 14, 38, 39]
SINGLE1_DRAW = [9, 11, 12, 14, 20, 21]  # 4 single1 pool numbers: 9, 11, 12, 14


@pytest.fixture
def offline_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """No network, no live DB: stub draw lookup and payout fetch."""
    draws = [
        (JACKPOT_DRAW, 5, 20, "2026-10-01"),
        (JACKPOT_DRAW, 3, 20, "2026-10-01"),
        (SINGLE1_DRAW, 5, 30, "2026-10-01"),
        (SINGLE1_DRAW, 3, 30, "2026-10-01"),
    ]
    monkeypatch.setattr(lotto_wheels, "load_draws", lambda *a, **k: draws)
    monkeypatch.setattr(prize_calculator, "fetch_payouts", lambda *a, **k: None)


def _total_prize(out: str) -> float:
    line = next(l for l in out.splitlines() if "Total prize:" in l)
    return float(line.split("$")[1].strip().replace(",", ""))


class TestC2SixMatchScoring:
    def test_exact_ticket_pb_miss_is_division_1(
        self, offline_env: None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """jackpot7 exact ticket, PB miss -> Div 1 (6), NOT $0.

        Official: 1x Div 1 ($1,000,000) + 6x Div 3 (5) ($1,000) = $1,006,000.
        Pre-fix bug: the 6-match scored nothing -> total $6,000.
        """
        lotto_wheels.check_wheel("jackpot7", "9,11,12,14,38,39", 5)
        out = capsys.readouterr().out
        assert "Div 1 (6)" in out, out
        assert "Div 1 (6)+PB" not in out  # PB missed: no Powerball division
        assert _total_prize(out) == pytest.approx(1_006_000.0)

    def test_exact_ticket_pb_hit_is_division_1_plus_pb(
        self, offline_env: None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Same draw, PB hit -> Div 1 (6)+PB and Div 3 (5)+PB.

        PB parimutuel prizes are unknown offline (0.0), so the total equals
        the PB-miss total; the division labels must carry +PB.
        Pre-fix bug: labels were 'Div 1 (6+PB)'/'Div 2 (5+PB)' and the
        5-match tickets were mis-scored as Div 2 ($30,000 each).
        """
        lotto_wheels.check_wheel("jackpot7", "9,11,12,14,38,39", 3)
        out = capsys.readouterr().out
        assert "Div 1 (6)+PB" in out, out
        assert "Div 3 (5)+PB" in out, out
        assert "Div 2 (5+PB)" not in out  # 5 without bonus is Div 3, not Div 2
        assert _total_prize(out) == pytest.approx(1_006_000.0)


class TestC2LowerTierRegression:
    def test_4_and_3_matches_pb_miss_unchanged(
        self, offline_env: None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """single1 vs draw with 4 pool numbers, PB miss.

        1 ticket matches 4 -> Div 5 (4) $60; 8 tickets match 3 -> Div 7 (3)
        $20 each. Total $220. These tiers were already correct pre-fix and
        must stay correct.
        """
        lotto_wheels.check_wheel("single1", "9,11,12,14,20,21", 5)
        out = capsys.readouterr().out
        assert "Div 5 (4)" in out, out
        assert "Div 7 (3)" in out, out
        assert _total_prize(out) == pytest.approx(220.0)

    def test_4_and_3_matches_pb_hit_post_era(
        self, offline_env: None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Same draw, PB hit (post-2026-09-16 era).

        Official: 4-match -> Div 5 (4)+PB ($60 + PB Div 5 parimutuel, 0
        offline); 3-match -> Div 7 (3)+PB ($20 + PB Div 7 fixed $20 = $40).
        Total 60 + 8*40 = $380.
        Pre-fix bug: 4-match+PB scored 'Div 4 (4+PB)' $100 -> total $420.
        """
        lotto_wheels.check_wheel("single1", "9,11,12,14,20,21", 3)
        out = capsys.readouterr().out
        assert "Div 5 (4)+PB" in out, out
        assert "Div 7 (3)+PB" in out, out
        assert "Div 4 (4+PB)" not in out
        assert _total_prize(out) == pytest.approx(380.0)


# ---------------------------------------------------------------------------
# Phase B: structured score_wheel tests (official resolver as oracle)
# ---------------------------------------------------------------------------

from lotto_wheels import WHEELS, score_wheel  # noqa: E402
from prize_calculator import resolve_divisions  # noqa: E402


def _oracle_divisions(name, nums, pb, bonus, draw_date):
    """Aggregate expected (label-independent) division counts via the oracle."""
    tickets, wheel_pb = WHEELS[name]
    draw_set = set(nums)
    counts: dict[tuple[int | None, int | None], int] = {}
    for ticket in tickets:
        m = len(set(ticket) & draw_set)
        bm = bonus is not None and bonus in set(ticket)
        ld, pd = resolve_divisions(m, bm, wheel_pb == pb, draw_date=draw_date)
        if ld is None and pd is None:
            continue
        counts[(ld, pd)] = counts.get((ld, pd), 0) + 1
    return counts


class TestScoreWheelOfficialRules:
    def test_pb_hit_adds_powerball_prize_component(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With known payouts, 6+PB pays Div 1 + PB Div 1; 5+PB pays Div 3 + PB Div 3."""
        payouts = {
            "lotto": {1: 1_000_000.0, 3: 1_000.0},
            "powerball": {1: 500_000.0, 3: 5_000.0},
            "draw_date": "2026-10-01",
            "draw_number": 1,
        }
        monkeypatch.setattr(prize_calculator, "fetch_payouts", lambda *a, **k: payouts)
        result = score_wheel("jackpot7", JACKPOT_DRAW, 3, draw_date="2026-10-01")
        by_label = {d["division"]: d for d in result["divisions"]}
        assert by_label["Div 1 (6)+PB"]["winners"] == 1
        assert by_label["Div 1 (6)+PB"]["prize_per_ticket"] == pytest.approx(1_500_000.0)
        assert by_label["Div 3 (5)+PB"]["winners"] == 6
        assert by_label["Div 3 (5)+PB"]["prize_per_ticket"] == pytest.approx(6_000.0)
        assert result["total_prize"] == pytest.approx(1_536_000.0)
        assert result["winning_tickets"] == 7
        assert result["is_estimated"] is False

    @pytest.mark.parametrize("draw_date", ["2026-09-12", "2026-09-16"])
    def test_division_8_era_rule(
        self, monkeypatch: pytest.MonkeyPatch, draw_date: str
    ) -> None:
        """2 main + bonus + PB wins Div 8 ($12) only on/after 2026-09-16."""
        nums = [9, 11, 20, 21, 22, 23]
        monkeypatch.setattr(
            lotto_wheels, "load_draws", lambda *a, **k: [(nums, 3, 12, draw_date)]
        )
        monkeypatch.setattr(prize_calculator, "fetch_payouts", lambda *a, **k: None)
        # single1 tickets 1, 2 and 3 all contain 9, 11 and the bonus 12.
        result = score_wheel("single1", nums, 3, draw_bonus=12, draw_date=draw_date)
        by_label = {d["division"]: d for d in result["divisions"]}
        if draw_date >= "2026-09-16":
            assert by_label["Div 8 (2+bonus+PB)"]["winners"] == 3
            assert by_label["Div 8 (2+bonus+PB)"]["prize_per_ticket"] == pytest.approx(12.0)
            assert result["total_prize"] == pytest.approx(36.0)
        else:
            assert "Div 8 (2+bonus+PB)" not in by_label
            assert result["total_prize"] == pytest.approx(0.0)
            assert result["winning_tickets"] == 0

    @pytest.mark.parametrize(
        "name,nums,pb,bonus",
        [
            ("jackpot7", JACKPOT_DRAW, 5, None),
            ("jackpot7", JACKPOT_DRAW, 3, None),
            ("jackpot7", JACKPOT_DRAW, 3, 40),
            ("single1", SINGLE1_DRAW, 5, None),
            ("single1", SINGLE1_DRAW, 3, None),
            ("single1", SINGLE1_DRAW, 3, 17),  # bonus upgrades some 3-match tickets
            ("single1", SINGLE1_DRAW, 5, 17),
            ("double", [9, 11, 12, 14, 20, 21], 3, 17),
            ("five-if-six", [1, 9, 11, 12, 20, 21], 6, 14),
        ],
    )
    def test_aggregation_matches_official_oracle(
        self, offline_env: None, name, nums, pb, bonus
    ) -> None:
        """Division counts/totals must equal an independent resolve_divisions aggregation."""
        draw_date = "2026-10-01"
        result = score_wheel(name, nums, pb, draw_bonus=bonus, draw_date=draw_date)
        oracle = _oracle_divisions(name, nums, pb, bonus, draw_date)
        assert result["winning_tickets"] == sum(oracle.values())
        # Map result labels back to (lotto_div, pb_div) and compare counts.
        got: dict[tuple[int | None, int | None], int] = {}
        for d in result["divisions"]:
            label = d["division"]
            if label.startswith("Div 8"):
                key = (None, 8)
            else:
                lotto_div = int(label.split()[1])
                pb_div = lotto_div if "+PB" in label else None
                key = (lotto_div, pb_div)
            got[key] = got.get(key, 0) + d["winners"]
        assert got == oracle
        # Total prize equals per-ticket official prizes summed.
        expected_total = 0.0
        tickets, wheel_pb = WHEELS[name]
        for ticket in tickets:
            m = len(set(ticket) & set(nums))
            bm = bonus is not None and bonus in set(ticket)
            info = prize_calculator.get_prize_for_matches(
                m, bm, wheel_pb == pb, draw_date=draw_date
            )
            expected_total += info["total_prize"]
        assert result["total_prize"] == pytest.approx(expected_total)

    def test_bonus_upgrades_5_match_to_div2(self, offline_env: None) -> None:
        """jackpot7 5-match tickets with the bonus in-ticket upgrade Div 3 -> Div 2."""
        # Bonus 40 is in the six 5-match tickets (each omits one pool number;
        # the ticket omitting 40 matches 6). Draw omits 40 from mains.
        result = score_wheel("jackpot7", JACKPOT_DRAW, 5, draw_bonus=40, draw_date="2026-10-01")
        by_label = {d["division"]: d for d in result["divisions"]}
        assert by_label["Div 1 (6)"]["winners"] == 1
        assert by_label["Div 2 (5+bonus)*"]["winners"] == 6
        assert result["total_prize"] == pytest.approx(1_000_000.0 + 6 * 30_000.0)

    def test_unknown_wheel_raises(self) -> None:
        with pytest.raises(ValueError, match="Unknown wheel"):
            score_wheel("ghost", [1, 2, 3, 4, 5, 6], 3)


class TestCheckWheelBonusValidation:
    def test_bonus_in_main_numbers_rejected(
        self, offline_env: None, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as exc:
            lotto_wheels.check_wheel("jackpot7", "9,11,12,14,38,39", 5, bonus=9)
        assert exc.value.code == 1
        assert "bonus" in capsys.readouterr().out.lower()

    @pytest.mark.parametrize("bad_bonus", [0, 41])
    def test_bonus_out_of_range_rejected(
        self, offline_env: None, bad_bonus: int
    ) -> None:
        with pytest.raises(SystemExit) as exc:
            lotto_wheels.check_wheel("jackpot7", "9,11,12,14,38,39", 5, bonus=bad_bonus)
        assert exc.value.code == 1

    def test_cli_check_accepts_optional_bonus(
        self, offline_env: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(
            "sys.argv", ["lotto_wheels.py", "check", "jackpot7", "9,11,12,14,38,39", "5", "40"]
        )
        lotto_wheels.main()
        out = capsys.readouterr().out
        assert "Bonus:        40" in out
        assert "Div 2 (5+bonus)*" in out
