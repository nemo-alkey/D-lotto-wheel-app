"""Batch D — CLI/Makefile/UI minors that need subprocess or AppTest isolation.

main.py imports sklearn transitively; running it in-process would emit the
joblib import warning and change the 9-warning baseline, so CLI checks run
in subprocesses. Makefile targets are checked via `make -n` dry runs here
and executed for real in the verification step (live DB sha256 recorded).
"""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable


def _run(args, env_extra=None, cwd=ROOT):
    env = dict(os.environ)
    for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASS", "DEBUG"):
        env.pop(k, None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        args, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=180
    )


def _make_db(path: Path, rows) -> Path:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE draws (draw_id INTEGER PRIMARY KEY, draw_date TEXT NOT NULL UNIQUE, "
        "numbers TEXT NOT NULL, bonus INTEGER NOT NULL, powerball INTEGER NOT NULL)"
    )
    conn.executemany(
        "INSERT INTO draws (draw_id, draw_date, numbers, bonus, powerball) VALUES (?,?,?,?,?)",
        rows,
    )
    conn.commit()
    conn.close()
    return path


# ---------------------------------------------------------------------------
# m1 — Makefile targets reference the real test layout
# ---------------------------------------------------------------------------
class TestM1Makefile:
    def test_make_test_dry_run_uses_real_layout(self):
        r = _run(["make", "-n", "test", f"PYTHON={PY}"])
        assert r.returncode == 0, r.stderr
        assert "test_lotto.py" not in r.stdout, "nonexistent test_lotto.py referenced"
        assert "-m pytest tests" in r.stdout

    def test_make_test_legacy_dry_run(self):
        r = _run(["make", "-n", "test-legacy", f"PYTHON={PY}"])
        assert r.returncode == 0, r.stderr
        assert "tests/legacy" in r.stdout
        assert "test_lotto.py" not in r.stdout

    def test_make_check_validates_a_copy_not_live(self):
        r = _run(["make", "-n", "check", f"PYTHON={PY}"])
        assert r.returncode == 0, r.stderr
        assert "--db" in r.stdout, "check must validate a temp copy via --db"
        assert "cp" in r.stdout or "copy" in r.stdout


# ---------------------------------------------------------------------------
# m2 — no dead xgboost advertisement; optimize-wheel has no unused positional
# ---------------------------------------------------------------------------
@pytest.mark.slow
class TestM2CliCommands:
    def test_unknown_command_list_has_no_xgboost(self):
        r = _run([PY, "main.py", "definitely-not-a-command"])
        assert r.returncode == 0
        assert "Available:" in r.stdout
        assert "xgboost" not in r.stdout

    def test_optimize_wheel_help_no_positional_command(self):
        r = _run([PY, "main.py", "optimize-wheel", "--help"])
        assert r.returncode == 0, r.stderr
        # full help output: the unused positional appeared as "command" in
        # the (possibly wrapped) usage block and the positional help section
        assert "command" not in r.stdout, f"unused positional still required: {r.stdout}"


# ---------------------------------------------------------------------------
# m3 — verify_draw_order actually detects misordered draw_id vs dates
# ---------------------------------------------------------------------------
@pytest.mark.slow
class TestM3VerifyDrawOrder:
    def _check(self, db: Path):
        code = (
            "import main; ok = main.verify_draw_order(); "
            "raise SystemExit(0 if ok else 1)"
        )
        return _run([PY, "-c", code], env_extra={"DATABASE_URL": f"sqlite:///{db}"})

    def test_misordered_draw_id_detected(self, tmp_path):
        # draw_id order contradicts date order
        db = _make_db(
            tmp_path / "mis.db",
            [
                (1, "2020-01-08", "1,2,3,4,5,6", 7, 5),
                (2, "2020-01-01", "7,8,9,10,11,12", 13, 5),
            ],
        )
        r = self._check(db)
        assert r.returncode == 1, f"misorder not detected: {r.stdout}"
        assert "Failed" in r.stdout

    def test_ordered_draws_pass(self, tmp_path):
        db = _make_db(
            tmp_path / "ord.db",
            [
                (1, "2020-01-01", "1,2,3,4,5,6", 7, 5),
                (2, "2020-01-08", "7,8,9,10,11,12", 13, 5),
            ],
        )
        r = self._check(db)
        assert r.returncode == 0, f"ordered draws rejected: {r.stdout} {r.stderr}"
        assert "Passed" in r.stdout


# ---------------------------------------------------------------------------
# m16 — abbreviated wheel cost is PB-aware (AppTest, temp cwd DB)
# ---------------------------------------------------------------------------
@pytest.mark.slow
class TestM16AbbreviatedCost:
    @pytest.fixture
    def wheel_env(self, tmp_path, monkeypatch):
        (tmp_path / "data").mkdir()
        rows = []
        d = date(2015, 1, 3)
        for i in range(60):
            nums = sorted((i * 6 + j) % 40 + 1 for j in range(6))
            bonus = next(n for n in range(1, 41) if n not in nums)
            rows.append((d.isoformat(), ",".join(map(str, nums)), bonus, 5))
            d += timedelta(days=7)
        conn = sqlite3.connect(tmp_path / "data" / "lotto.db")
        conn.execute(
            "CREATE TABLE draws (draw_id INTEGER PRIMARY KEY, draw_date TEXT UNIQUE, "
            "numbers TEXT, bonus INTEGER, powerball INTEGER)"
        )
        conn.executemany(
            "INSERT INTO draws (draw_date, numbers, bonus, powerball) VALUES (?,?,?,?)", rows
        )
        conn.commit()
        conn.close()
        monkeypatch.chdir(tmp_path)
        return tmp_path

    def _generate(self, pb_option: str):
        at = AppTest.from_file(str(ROOT / "abbreviated_wheel.py"), default_timeout=60)
        at.run()
        assert not at.exception
        radio = next(r for r in at.radio if r.label == "Powerball")
        radio.set_value(pb_option)
        toggle = next(t for t in at.toggle if t.label == "Run Monte-Carlo verification")
        toggle.set_value(False)
        btn = next(b for b in at.button if b.label == "🚀 Generate Wheel")
        btn.click().run()
        assert not at.exception
        tickets = int(next(m for m in at.metric if m.label == "Tickets").value)
        cost_str = next(m for m in at.metric if m.label == "Cost per draw").value
        cost = float(cost_str.replace("$", ""))
        return tickets, cost

    def test_lotto_only_cost(self, wheel_env):
        from settings import settings

        n, cost = self._generate("None")
        assert cost == pytest.approx(n * settings.lotto_only_ticket_cost, abs=0.005)

    def test_powerball_surcharge_applied(self, wheel_env):
        from settings import settings

        n, cost = self._generate("Fixed number")
        assert cost == pytest.approx(n * settings.ticket_cost, abs=0.005)
        assert cost > n * settings.lotto_only_ticket_cost
