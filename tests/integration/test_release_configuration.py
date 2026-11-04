"""Regression tests for release-blocking path and deployment settings."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from config.settings import DB_PATH
from config_manager import get_settings
from database_engine import _absolute_sqlite_url
from powerball_rules import POWERBALL_MAX_NEW, validate_powerball

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_runtime_database_path_is_absolute_and_canonical() -> None:
    expected = PROJECT_ROOT / "data" / "lotto.db"
    assert Path(DB_PATH) == expected
    assert Path(DB_PATH).is_absolute()
    assert Path(get_settings().DB_PATH) == expected


def test_backend_database_defaults_are_canonical() -> None:
    import accuracy_tracker
    import update_draws
    from monitoring import alerting

    for actual in (
        accuracy_tracker.DB_PATH,
        update_draws.DB_PATH,
        alerting._DB_PATH,
    ):
        assert Path(actual) == Path(DB_PATH)


def test_api_sqlite_connections_use_canonical_config() -> None:
    tree = ast.parse((PROJECT_ROOT / "api.py").read_text(encoding="utf-8"))
    connections = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "sqlite3.connect"
    ]

    assert connections
    for connection in connections:
        assert len(connection.args) == 1
        assert ast.unparse(connection.args[0]) == "_cfg.DB_PATH"


def test_relative_sqlite_url_is_anchored_to_project_root() -> None:
    assert _absolute_sqlite_url("sqlite:///data/lotto.db") == f"sqlite:///{DB_PATH}"
    assert _absolute_sqlite_url("sqlite:///:memory:") == "sqlite:///:memory:"


def test_cd_mounts_persistent_volume_at_app_data() -> None:
    workflow = (PROJECT_ROOT / ".github" / "workflows" / "cd.yml").read_text(encoding="utf-8")
    entrypoint = (PROJECT_ROOT / "scripts" / "docker-entrypoint.sh").read_text(encoding="utf-8")

    assert workflow.count("-v lotto-data:/app/data") == 2
    assert "-v lotto-data:/data" not in workflow
    assert 'DATA_DIR="${DATA_DIR:-/app/data}"' in entrypoint


def test_check_numbers_ui_uses_current_powerball_pool() -> None:
    page = (PROJECT_ROOT / "mobile-frontend" / "src" / "pages" / "CheckNumbers.jsx").read_text(
        encoding="utf-8"
    )

    assert "Number.isNaN(pb) || pb < 1 || pb > 14" in page
    assert "Powerball (1-14)" in page
    assert 'min="1"' in page
    assert 'max="14"' in page
    assert "pb > 10" not in page


def test_check_draw_input_uses_current_powerball_pool() -> None:
    tree = ast.parse((PROJECT_ROOT / "dashboard.py").read_text(encoding="utf-8"))
    powerball_inputs = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) == "st.number_input"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "Powerball"
    ]

    assert len(powerball_inputs) == 1
    keywords = {keyword.arg: keyword.value for keyword in powerball_inputs[0].keywords}
    assert ast.unparse(keywords["max_value"]) == "POWERBALL_MAX"


def test_current_powerball_constant_is_fourteen() -> None:
    assert POWERBALL_MAX_NEW == 14


@pytest.mark.parametrize("powerball", range(1, POWERBALL_MAX_NEW + 1))
def test_current_rules_accept_every_powerball(powerball: int) -> None:
    assert validate_powerball(powerball, "2026-09-16") == powerball


@pytest.mark.parametrize("powerball", [0, 15])
def test_current_rules_reject_out_of_range_powerballs(powerball: int) -> None:
    with pytest.raises(ValueError, match="out of range"):
        validate_powerball(powerball, "2026-09-16")
