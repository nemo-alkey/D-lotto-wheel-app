"""Shared fixtures for integration tests.

C4b (audit 2026-12-15): ``live_db_write_guard`` fails any test that opens the
real data/lotto.db with write capability. Read-only URI opens (mode=ro),
:memory:, and temp paths are allowed. Modules that must never touch the live
DB request it via an autouse fixture (see test_database.py).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from config.settings import DB_PATH

_LIVE_DB = Path(DB_PATH).resolve()


@pytest.fixture
def live_db_write_guard(monkeypatch: pytest.MonkeyPatch):
    """Block write-capable opens of the live lotto.db for the test's duration.

    Wraps sqlite3.connect (also used by SQLAlchemy's pysqlite dialect), so
    both raw sqlite3 and engine-based access are covered. Raises
    AssertionError naming the offending path; read-only URI opens pass.
    """
    real_connect = sqlite3.connect

    def guarded_connect(database, *args, **kwargs):
        s = str(database)
        if s.startswith("file:"):
            path_part = s[5:].split("?", 1)[0]
            read_only = "mode=ro" in s
            target = Path(path_part).resolve() if path_part else None
        elif s == ":memory:":
            target, read_only = None, True
        else:
            target, read_only = Path(s).resolve(), False
        if target == _LIVE_DB and not read_only:
            raise AssertionError(
                f"C4b guard: integration test opened the live DB for write: {s!r}. "
                "Use a temp DB or a mode=ro URI."
            )
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", guarded_connect)
    yield
