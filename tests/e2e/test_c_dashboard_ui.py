"""Batch C — dashboard-level UI regression (AppTest, headless).

C4 (B1 carry-forward): the Custom Wheel Builder must surface the wheel's
partial-coverage WARNING via st.warning (machine-readable metadata), and a
heuristic wheel (>20 numbers) must never be labelled "guaranteed".
C5 (B2 carry-forward): the Ensemble predictions page must render "no data"
when there is no era-valid Powerball history, and empty predictions must not
crash the UI.

DB isolation: every scenario runs against a TEMP copy / temp synthetic DB
(DATABASE_URL + config.settings.DB_PATH patched, engine reset). The live
data/lotto.db is only read to make the copy; it is never opened for writing.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest

pytestmark = pytest.mark.slow

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD_PATH = str(ROOT / "dashboard.py")
LIVE_DB = ROOT / "data" / "lotto.db"


def _stub_requests():
    def _make_response(url: str):
        is_health = "/health" in url
        return type(
            "FakeResponse",
            (),
            {
                "status_code": 200,
                "ok": True,
                "raise_for_status": lambda self: None,
                "json": (lambda self: {"status": "ok"}) if is_health else (lambda self: {}),
                "text": "ok" if is_health else "",
            },
        )()

    def fake_request(url, *args, **kwargs):
        return _make_response(str(url))

    return fake_request


def _patch_db(mp, db_path: Path):
    import database_engine

    url = f"sqlite:///{db_path}"
    mp.setenv("DATABASE_URL", url)
    mp.setattr("config.settings.DB_PATH", str(db_path))
    mp.setattr("lotto_wheels.WORKING_DB", str(db_path))
    mp.setattr("ticket_wizard.DB_PATH", str(db_path))
    # database_engine._build_url prefers the root settings singleton, whose
    # URL is frozen at import time — patch it too so consecutive AppTest
    # boots never reuse a previous scenario's temp DB.
    mp.setattr("settings.settings.database_url", url, raising=False)
    database_engine.reset_engine()


def _boot(db_path: Path, mp):
    from streamlit.testing.v1 import AppTest

    _patch_db(mp, db_path)
    fake = _stub_requests()
    mp.setattr("requests.get", fake)
    mp.setattr("requests.post", fake)
    at = AppTest.from_file(DASHBOARD_PATH, default_timeout=180)
    at.run(timeout=180)
    assert not at.exception, [str(e.value) for e in at.exception]
    return at


def _by_label(elements, label: str):
    for el in elements:
        if el.label == label:
            return el
    raise AssertionError(f"widget {label!r} not found")


def _goto_custom_builder(at):
    _by_label(at.radio, "🎡 Wheels section").set_value("Custom Wheel Builder").run()
    assert not at.exception, [str(e.value) for e in at.exception]
    return at


def _generate(at, numbers: str, max_tix: int):
    ta = next(t for t in at.text_area if t.label.startswith("Your numbers"))
    ta.set_value(numbers)
    _by_label(at.number_input, "Max tickets").set_value(max_tix)
    _by_label(at.button, "Generate Wheel").click().run()
    assert not at.exception, [str(e.value) for e in at.exception]
    return at


@pytest.fixture(scope="module")
def builder_app(tmp_path_factory):
    """Dashboard booted against a temp COPY of the live DB (read-only source)."""
    tmp = tmp_path_factory.mktemp("c_dashboard")
    db = tmp / "lotto.db"
    shutil.copyfile(LIVE_DB, db)
    with pytest.MonkeyPatch.context() as mp:
        at = _boot(db, mp)
        yield at


class TestCustomWheelBuilderGuaranteeHonesty:
    def test_partial_coverage_warning_visible(self, builder_app):
        at = _goto_custom_builder(builder_app)
        at = _generate(at, ",".join(str(n) for n in range(1, 13)), 10)
        warnings = [w.value for w in at.warning]
        assert any("partial coverage" in w for w in warnings), (
            f"partial-coverage WARNING not surfaced via st.warning: {warnings}"
        )
        metric = _by_label(at.metric, "Guarantee")
        assert "partial" in metric.value.lower(), (
            f"Guarantee metric must flag partial coverage, got {metric.value!r}"
        )

    def test_heuristic_not_labelled_guaranteed(self, builder_app):
        at = _goto_custom_builder(builder_app)
        at = _generate(at, ",".join(str(n) for n in range(1, 23)), 10)
        desc_els = [i.value for i in at.info] + [w.value for w in at.warning]
        heuristic = [t for t in desc_els if "Heuristic wheel" in t]
        assert heuristic, "heuristic description not rendered"
        assert all("guaranteed" not in t.lower() for t in heuristic)
        assert any("No covering guarantee" in t for t in heuristic)
        metric = _by_label(at.metric, "Guarantee")
        assert "heuristic" in metric.value.lower(), (
            f"heuristic wheel must not display a guarantee, got {metric.value!r}"
        )


def _make_zero_pb_db(path: Path, count: int = 120):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE draws (draw_id INTEGER PRIMARY KEY, draw_date TEXT NOT NULL UNIQUE, "
        "numbers TEXT NOT NULL, bonus INTEGER NOT NULL, powerball INTEGER NOT NULL, "
        "draw_number INTEGER, rule_era TEXT)"
    )
    d = date(1990, 1, 6)
    for i in range(count):
        nums = sorted((i * 6 + j) % 40 + 1 for j in range(6))
        bonus = next(n for n in range(1, 41) if n not in nums)
        conn.execute(
            "INSERT INTO draws (draw_date, numbers, bonus, powerball) VALUES (?,?,?,?)",
            (d.isoformat(), ",".join(map(str, nums)), bonus, 0),
        )
        d += timedelta(days=7)
    conn.commit()
    conn.close()


@pytest.fixture(scope="module")
def zero_pb_app(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("c_zero_pb")
    db = tmp / "lotto.db"
    _make_zero_pb_db(db)
    with pytest.MonkeyPatch.context() as mp:
        at = _boot(db, mp)
        yield at


class TestEnsembleNonePowerball:
    def test_no_valid_pb_history_shows_no_data(self, zero_pb_app):
        at = zero_pb_app
        _by_label(at.radio, "🎯 Predictions section").set_value("Predictions").run()
        _by_label(at.selectbox, "Predict Bonus").set_value("Ensemble")
        _by_label(at.button, "Run Prediction").click().run()
        assert not at.exception, [str(e.value) for e in at.exception]
        infos = [i.value for i in at.info]
        assert any("no powerball data" in t.lower() for t in infos), (
            f"expected 'no data' Powerball message, got info: {infos}"
        )
        rendered = " ".join(m.value for m in at.markdown)
        assert "PB None" not in rendered


@pytest.fixture(scope="module")
def empty_app(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("c_empty")
    db = tmp / "lotto.db"
    _make_zero_pb_db(db, count=0)  # schema only, zero draws
    with pytest.MonkeyPatch.context() as mp:
        at = _boot(db, mp)
        yield at


class TestEmptyHistory:
    def test_empty_predictions_do_not_crash(self, empty_app):
        at = empty_app
        _by_label(at.radio, "🎯 Predictions section").set_value("Predictions").run()
        _by_label(at.selectbox, "Predict Bonus").set_value("Ensemble")
        _by_label(at.button, "Run Prediction").click().run()
        assert not at.exception, [str(e.value) for e in at.exception]
        assert any("No draw data loaded" in w.value for w in at.warning)
