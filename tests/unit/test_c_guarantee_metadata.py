"""Batch C (B1 carry-forward) — guarantee honesty.

wheel_generator must expose MACHINE-READABLE wheel metadata (the partial-
coverage WARNING may no longer be only a printed string), and the Streamlit
wiring (ticket wizard review step) must surface it via st.warning. Heuristic
wheels must never be labelled "guaranteed".

The 2-tuple (tickets, desc) contract from B1 is unchanged; metadata is an
optional out-parameter.
"""

from __future__ import annotations

import pytest
from streamlit.testing.v1 import AppTest

from wheel_generator import generate_abbreviated_wheel


class TestWheelMetadata:
    def test_full_cover_is_guaranteed(self):
        meta: dict = {}
        tickets, desc = generate_abbreviated_wheel(
            list(range(1, 11)), "4 if 4", metadata=meta
        )
        assert tickets
        assert meta["partial_coverage"] is False
        assert meta["guaranteed"] is True
        assert meta["heuristic"] is False
        assert meta["covered"] == meta["total_triggers"]
        assert meta["uncovered"] == 0
        assert "WARNING" not in desc

    def test_sum_range_partial_coverage_machine_readable(self):
        meta: dict = {}
        tickets, desc = generate_abbreviated_wheel(
            list(range(1, 11)), "4 if 4", sum_range=(30, 36), metadata=meta
        )
        assert tickets
        assert meta["partial_coverage"] is True
        assert meta["guaranteed"] is False
        assert meta["uncovered"] > 0
        assert meta["covered"] + meta["uncovered"] == meta["total_triggers"]
        assert "WARNING: partial coverage" in desc

    def test_ticket_cap_partial_coverage_machine_readable(self):
        meta: dict = {}
        tickets, desc = generate_abbreviated_wheel(
            list(range(1, 13)), "4 if 4", max_tickets=10, metadata=meta
        )
        assert len(tickets) == 10
        assert meta["partial_coverage"] is True
        assert meta["guaranteed"] is False
        assert "cap" in meta["reason"]
        assert "WARNING" in desc

    def test_heuristic_not_guaranteed(self):
        meta: dict = {}
        tickets, desc = generate_abbreviated_wheel(
            list(range(1, 23)), "4 if 4", max_tickets=10, metadata=meta
        )
        assert tickets
        assert meta["heuristic"] is True
        assert meta["guaranteed"] is False
        assert meta["partial_coverage"] is True
        assert "guaranteed" not in desc.lower()
        assert "No covering guarantee" in desc

    def test_full_wheel_shortcut_guaranteed(self):
        meta: dict = {}
        tickets, desc = generate_abbreviated_wheel(
            list(range(1, 9)), "6 if 6", metadata=meta
        )
        assert len(tickets) == 28
        assert meta["guaranteed"] is True
        assert meta["partial_coverage"] is False
        assert meta["heuristic"] is False

    def test_empty_result_not_guaranteed(self):
        meta: dict = {}
        tickets, desc = generate_abbreviated_wheel([1, 2, 3], "4 if 4", metadata=meta)
        assert tickets == []
        assert meta["guaranteed"] is False

    def test_metadata_optional_contract_unchanged(self):
        tickets, desc = generate_abbreviated_wheel(list(range(1, 11)), "4 if 4")
        assert tickets and isinstance(desc, str)

    def test_prefer_numbers_extension_to_heuristic_flagged(self):
        meta: dict = {}
        tickets, desc = generate_abbreviated_wheel(
            list(range(1, 21)), "4 if 4", prefer_numbers=[35, 36, 37, 38], max_tickets=10,
            metadata=meta,
        )
        assert tickets
        assert meta["heuristic"] is True
        assert meta["guaranteed"] is False
        assert "guaranteed" not in desc.lower()


def _wizard_harness(pool_end: int, max_lines: int) -> str:
    return f"""
import streamlit as st
from ticket_wizard import render_wizard
st.session_state["wizard"] = {{
    "method": "Manual number selection",
    "pool": list(range(1, {pool_end})),
    "wheel_preset": None,
    "wheel_custom": {{"pool_size": 10, "guarantee": "4 if 4"}},
    "max_lines": {max_lines},
    "powerball": None,
}}
st.session_state["wiz_step"] = 6
render_wizard()
"""


@pytest.fixture
def wizard_db(tmp_path, monkeypatch):
    """Isolate the wizard's DB reads (compliance score) from the live DB."""
    import database_engine

    db = tmp_path / "wizard.db"
    url = f"sqlite:///{db}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr("ticket_wizard.DB_PATH", str(db))
    # database_engine prefers the root settings singleton (frozen at import).
    monkeypatch.setattr("settings.settings.database_url", url, raising=False)
    database_engine.reset_engine()
    yield db
    database_engine.reset_engine()


class TestWizardSurfacing:
    def test_partial_coverage_warning_visible(self, wizard_db):
        at = AppTest.from_string(
            _wizard_harness(11, 10), default_timeout=60
        )
        at.run()
        assert not at.exception, [str(e.value) for e in at.exception]
        warnings = [w.value for w in at.warning]
        assert any("partial coverage" in w for w in warnings), (
            f"partial-coverage WARNING not surfaced via st.warning: {warnings}"
        )

    def test_heuristic_not_labelled_guaranteed(self, wizard_db):
        at = AppTest.from_string(
            _wizard_harness(23, 10), default_timeout=60
        )
        at.run()
        assert not at.exception, [str(e.value) for e in at.exception]
        rendered = [m.value for m in at.markdown] + [i.value for i in at.info]
        assert any("No covering guarantee" in t for t in rendered)
        assert not any("guaranteed" in t.lower() for t in rendered), (
            "heuristic wheel must not display 'guaranteed'"
        )

    def test_full_cover_no_warning(self, wizard_db):
        at = AppTest.from_string(
            _wizard_harness(11, 200), default_timeout=60
        )
        at.run()
        assert not at.exception, [str(e.value) for e in at.exception]
        assert not any("partial coverage" in w.value for w in at.warning)

    def test_generation_value_error_graceful(self, wizard_db, monkeypatch):
        def _raise(*a, **k):
            raise ValueError("pool exploded")

        monkeypatch.setattr("wheel_generator.generate_abbreviated_wheel", _raise)
        at = AppTest.from_string(
            _wizard_harness(11, 10), default_timeout=60
        )
        at.run()
        assert not at.exception, "ValueError must not leak as a traceback"
        assert any("pool exploded" in e.value for e in at.error)
