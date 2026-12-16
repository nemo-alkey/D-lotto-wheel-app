"""Regressions for canonical SQLite paths and ingestion-created schemas."""

from __future__ import annotations

import ast
import sqlite3
from pathlib import Path

import pytest

from powerball_rules import POWERBALL_MAX_NEW

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Runtime entry points plus maintenance scripts used by the active application.
# Standalone analysis and historical backfill utilities are intentionally not
# application runtime paths; every module in this explicit scope is scanned.
ACTIVE_DB_MODULES = (
    "accuracy_tracker.py",
    "api.py",
    "auth.py",
    "crawler.py",
    "csv_importer.py",
    "dashboard.py",
    "database_backup.py",
    "diagnose_db.py",
    "ensemble_cv.py",
    "ga_optimizer.py",
    "main.py",
    "monitoring/health.py",
    "pos_neg_tracker.py",
    "predict_ml.py",
    "quantum_selector.py",
    "rotation_scheduler.py",
    "scripts/backfill_draws.py",
    "scripts/migrate_rule_era.py",
    "scripts/smoke_v2_api.py",
    "ticket_wizard.py",
    "train_ml_model.py",
    "update_draws.py",
    "wheel_explorer.py",
)

_SCOPED_NAMES = {
    "db_path",
    "db_file",
    "dest",
    "source",
    "source_db",
    "target",
    "target_db",
    "tmp_db",
    "tmpdir",
    "tmp_path",
}


def _is_scoped_name(name: str) -> bool:
    lowered = name.lower()
    return (
        lowered in _SCOPED_NAMES
        or lowered.startswith(("tmp_", "temp_", "test_"))
        or lowered.endswith("_db_path")
    )


def _allowed_path(
    node: ast.AST,
    canonical: set[str],
    scoped: set[str],
    settings_objects: set[str],
) -> bool:
    if isinstance(node, ast.Constant):
        return node.value == ":memory:"
    if isinstance(node, ast.Name):
        return node.id in canonical or node.id in scoped or _is_scoped_name(node.id)
    if isinstance(node, ast.Attribute):
        if isinstance(node.value, ast.Name) and node.value.id == "auth":
            return node.attr == "DB_PATH"
        return (
            isinstance(node.value, ast.Name)
            and node.value.id in settings_objects
            and node.attr in {"DB_PATH", "db_path"}
        )
    if isinstance(node, (ast.List, ast.Tuple)):
        return all(_allowed_path(item, canonical, scoped, settings_objects) for item in node.elts)
    if isinstance(node, ast.JoinedStr):
        return all(
            _allowed_path(item.value, canonical, scoped, settings_objects)
            for item in node.values
            if isinstance(item, ast.FormattedValue)
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _allowed_path(node.left, canonical, scoped, settings_objects)
    if not isinstance(node, ast.Call):
        return False

    function = ast.unparse(node.func)
    if function in {"str", "Path", "os.fspath"} and node.args:
        return _allowed_path(node.args[0], canonical, scoped, settings_objects)
    if function == "os.path.join" and node.args:
        return _allowed_path(node.args[0], canonical, scoped, settings_objects)
    if function.endswith(".resolve") and isinstance(node.func, ast.Attribute):
        return _allowed_path(node.func.value, canonical, scoped, settings_objects)
    return False


def _module_bindings(tree: ast.AST) -> tuple[set[str], set[str], set[str]]:
    canonical: set[str] = set()
    scoped: set[str] = set()
    settings_objects: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module == "config.settings":
                for alias in node.names:
                    if alias.name == "DB_PATH":
                        canonical.add(alias.asname or alias.name)
                    elif alias.name == "settings":
                        settings_objects.add(alias.asname or alias.name)
            elif node.module == "settings":
                for alias in node.names:
                    if alias.name == "settings":
                        settings_objects.add(alias.asname or alias.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            scoped.update(arg.arg for arg in arguments if _is_scoped_name(arg.arg))

    # Resolve simple aliases, including temp paths derived from another temp path.
    for _ in range(4):
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                value = node.value
                is_temp_creation = (
                    isinstance(value, ast.Call)
                    and ast.unparse(value.func).endswith(("mkdtemp", "mktemp"))
                )
                if not is_temp_creation and not _allowed_path(
                    value, canonical, scoped, settings_objects
                ):
                    continue
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        if is_temp_creation or _is_scoped_name(target.id) or any(
                            isinstance(item, ast.Name) and item.id in scoped
                            for item in ast.walk(value)
                        ):
                            scoped.add(target.id)
                        else:
                            canonical.add(target.id)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if node.value is not None and _allowed_path(
                    node.value, canonical, scoped, settings_objects
                ):
                    scoped.add(node.target.id) if _is_scoped_name(node.target.id) else canonical.add(
                        node.target.id
                    )
            elif isinstance(node, ast.For) and isinstance(node.target, ast.Name):
                if _allowed_path(node.iter, canonical, scoped, settings_objects):
                    canonical.add(node.target.id)
            elif isinstance(node, ast.Assign) is False:
                continue

        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and ast.unparse(node.value.func).endswith("get_settings")
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        settings_objects.add(target.id)

    return canonical, scoped, settings_objects


def test_active_sqlite_connections_use_canonical_or_scoped_paths() -> None:
    violations: list[str] = []
    connection_count = 0

    for relative_path in ACTIVE_DB_MODULES:
        path = PROJECT_ROOT / relative_path
        assert path.is_file(), f"Active database module is missing: {relative_path}"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative_path)
        bindings = _module_bindings(tree)
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and ast.unparse(node.func) == "sqlite3.connect"
            ):
                continue
            connection_count += 1
            if not node.args or not _allowed_path(node.args[0], *bindings):
                expression = ast.unparse(node.args[0]) if node.args else "<missing>"
                violations.append(f"{relative_path}:{node.lineno}: {expression}")

    assert connection_count > 0
    assert not violations, "Unapproved SQLite connection targets:\n" + "\n".join(violations)


def test_sqlite_path_guard_rejects_root_database_drift() -> None:
    tree = ast.parse('sqlite3.connect("lotto.db")')
    call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call))
    assert not _allowed_path(call.args[0], set(), set(), set())


def test_crawler_fresh_schema_uses_shared_powerball_limit() -> None:
    import crawler

    conn = sqlite3.connect(":memory:")
    try:
        crawler._init_db(conn)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(draws)")}
        schema = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='draws'"
        ).fetchone()[0]
    finally:
        conn.close()

    assert {"draw_number", "rule_era"} <= columns
    assert f"powerball BETWEEN 1 AND {POWERBALL_MAX_NEW}" in schema


def test_csv_importer_fresh_schema_accepts_current_powerball(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import csv_importer

    db_path = tmp_path / "fresh-import.db"
    source = tmp_path / "draws.csv"
    source.write_text(
        "Date,Numbers,Bonus,Powerball\n"
        f"2026-09-16,1 2 3 4 5 6,7,{POWERBALL_MAX_NEW}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(csv_importer, "DB_PATH", str(db_path))

    assert csv_importer.import_csv(str(source), auto=True) == 1
    conn = sqlite3.connect(db_path)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(draws)")}
        stored_powerball = conn.execute("SELECT powerball FROM draws").fetchone()[0]
        schema = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='draws'"
        ).fetchone()[0]
    finally:
        conn.close()

    assert stored_powerball == POWERBALL_MAX_NEW
    assert {"draw_number", "rule_era"} <= columns
    # C5 fix (audit 2026-12-15): the fresh schema is the CANONICAL
    # database.create_all schema — no CHECK-constraint divergence from
    # existing DBs. Row validity (including era-correct Powerball) is
    # enforced by database.validate_draw, not by schema constraints.
    assert "CHECK" not in schema
