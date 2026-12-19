#!/usr/bin/env python3
"""
data_pipeline.py — Unified data-fetching pipeline with priority fallback and monitoring.

Tries API → HTML scraper → Selenium in priority order. Logs all attempts to
data_pipeline.log and records stats in the pipeline_stats table.

Usage:
    from data_pipeline import DataFetcher
    fetcher = DataFetcher()
    result = fetcher.fetch(draw_date="2026-01-15")
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import text

from database_engine import get_engine
from powerball_rules import POWERBALL_LAUNCH_DATE, parse_draw_date, validate_powerball

LOG_FILE = "data_pipeline.log"

#: First draw of the twice-weekly (Wed/Sat) era — verified against the full
#: stored history (Batch A / M2): 1987-08-01 → 2015-10-03 is weekly (gap 7,
#: with 15 legitimate holiday special short-gaps, e.g. New Year 1997-2000,
#: Dec 2004, Easter 2005); the first Wednesday draw is 2015-10-07 and every
#: gap from then on is exactly 3 or 4 days.
TWICE_WEEKLY_START = date(2015, 10, 7)


def _log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


class DataFetcher:
    """Unified data fetcher with priority-based fallback."""

    METHODS = ["api", "html", "selenium"]

    def __init__(self) -> None:
        self._init_stats_table()

    def _init_stats_table(self) -> None:
        engine = get_engine()
        with engine.connect() as conn:
            conn.execute(
                text("""
                CREATE TABLE IF NOT EXISTS pipeline_stats (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_time TEXT DEFAULT (datetime('now')),
                    source_used TEXT,
                    draw_date TEXT,
                    success INTEGER DEFAULT 0,
                    error_message TEXT
                )
            """)
            )
            conn.commit()

    def _record_stat(self, source: str, draw_date: str, success: bool, error: str = "") -> None:
        engine = get_engine()
        with engine.connect() as conn:
            conn.execute(
                text(
                    "INSERT INTO pipeline_stats (run_time, source_used, draw_date, success, error_message) "
                    "VALUES (datetime('now'), :source, :draw_date, :success, :error)"
                ),
                {
                    "source": source,
                    "draw_date": draw_date,
                    "success": 1 if success else 0,
                    "error": error,
                },
            )
            # M3 fix (Batch A): commit INSIDE the context manager. The old
            # dedented commit ran after the connection was returned to the
            # pool, so the INSERT was rolled back and stats silently lost.
            conn.commit()

    def _try_fetch(self, method: str, date: str | None = None) -> dict[str, Any] | None:
        """Try a single fetch method. Returns draw dict or None."""
        if method == "api":
            from update_draws import fetch_draw

            return fetch_draw(date)

        elif method == "html":
            from html_scraper import scrape_my_lotto_results

            return scrape_my_lotto_results(date)

        elif method == "selenium":
            from selenium_scraper import selenium_scrape_results

            draws = selenium_scrape_results()
            if draws:
                for d in draws:
                    if date is None or d["draw_date"] == date:
                        return {
                            "draw_date": d["draw_date"],
                            "numbers": d["numbers"],
                            "bonus": d["bonus"],
                            "powerball": d["powerball"],
                        }
            return None

        return None

    def fetch(self, draw_date: str | None = None) -> dict[str, Any] | None:
        """Fetch a draw using the priority chain.

        Parameters
        ----------
        draw_date : str or None
            Specific date (YYYY-MM-DD), or None for latest.

        Returns
        -------
        dict or None
            draw_date, numbers, bonus, powerball. None if all methods fail.
        """
        label = draw_date or "latest"
        _log(f"Fetching {label} draw...")

        for method in self.METHODS:
            _log(f"  Trying {method}...")
            try:
                result = self._try_fetch(method, draw_date)
                if result and result.get("numbers"):
                    _log(f"  {method} succeeded: {result['draw_date']}")
                    self._record_stat(method, result["draw_date"], True)
                    return result
                else:
                    _log(f"  {method} returned no data.")
            except Exception as e:
                _log(f"  {method} failed: {e}")
                self._record_stat(method, label, False, str(e))

        _log(f"  All methods exhausted for {label}.")
        return None

    def fetch_latest(self) -> dict[str, Any] | None:
        """Fetch the latest draw and insert into DB if new.

        D (m10): returns a distinguishable result instead of always None —
        the fetched draw dict plus ``draw_id`` and ``status``
        ("inserted" | "exists") on success, None on fetch failure, invalid
        draw (era/range validation happens in insert_draw, C4) or insert
        failure. scheduler.check_job relies on the returned draw.
        """
        result = self.fetch()
        if not result:
            _log("No draw data retrieved.")
            return None

        from database import draw_exists as _de
        from database import insert_draw

        # D (m10): insert_draw raises ValueError on a duplicate date (C4),
        # so check existence up front to report "exists" distinguishably.
        if _de(result["draw_date"]):
            _log(f"  Draw {result['draw_date']} already exists.")
            return {**result, "draw_id": None, "status": "exists"}

        try:
            new_id = insert_draw(
                result["draw_date"],
                result["numbers"],
                result.get("bonus", 0),
                result["powerball"],
            )
        except ValueError as e:
            # C4: invalid draw rejected at the DB boundary — log, don't crash.
            _log(f"  Invalid draw {result['draw_date']}: {e}")
            return None
        if new_id:
            _log(f"  Inserted draw {result['draw_date']}.")
            # Trigger notification
            self._notify_new_draw(result)
            return {**result, "draw_id": new_id, "status": "inserted"}
        _log(f"  Failed to insert draw {result['draw_date']}.")
        return None

    def _notify_new_draw(self, draw: dict[str, Any]) -> None:
        """Send notification when new draw data is available."""
        try:
            from notifier import notify_new_draw

            notify_new_draw(
                draw["draw_date"],
                draw["numbers"],
                draw.get("bonus", 0),
                draw.get("powerball", 0),
                source="Pipeline",
            )
        except ImportError:
            pass

    def get_stats(self) -> list[dict[str, Any]]:
        """Return recent pipeline stats."""
        engine = get_engine()
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT run_time, source_used, draw_date, success, error_message "
                    "FROM pipeline_stats ORDER BY run_time DESC LIMIT 50"
                )
            ).fetchall()
        return [
            {
                "run_time": r[0],
                "source": r[1],
                "draw_date": r[2],
                "success": bool(r[3]),
                "error": r[4] or "",
            }
            for r in rows
        ]


# ---------------------------------------------------------------------------
# Scheduled job entry point
# ---------------------------------------------------------------------------


def fetch_latest_job() -> None:
    """Entry point for scheduler — fetch latest draw and insert."""
    _log("Scheduled fetch triggered.")
    fetcher = DataFetcher()
    fetcher.fetch_latest()
    _log("Scheduled fetch complete.")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def validate_db(engine: Any = None) -> dict[str, Any]:
    """Validate the database for data quality issues.

    Batch A fixes (audit M1/M2):
      - M1: all SQL wrapped in sqlalchemy.text() — raw strings crash on the
        pinned SQLAlchemy 2.x (ObjectNotExecutableError).
      - M2: era-aware checks. Draw cadence: weekly (gap <= 7) before
        TWICE_WEEKLY_START (2015-10-07), Wed/Sat (gap <= 4) after; holiday
        special short-gaps are legitimate. powerball=0 is legitimate before
        POWERBALL_LAUNCH_DATE (2001-02-17). Real checks are NOT weakened:
        duplicate dates, out-of-range/duplicate/wrong-count mains,
        bonus range/bonus-in-main, era PB violations and missing draws
        within an era are all still flagged.

    Returns dict with keys: duplicates, gaps, bad_numbers, bad_bonus, bad_pb.

    D (m1): accepts an optional engine so callers (``make check``, tests)
    can validate a TEMP COPY / read-only target instead of the live DB.
    """
    from database_engine import get_engine

    if engine is None:
        engine = get_engine()
    issues: dict[str, list[str]] = {
        "duplicates": [],
        "gaps": [],
        "bad_numbers": [],
        "bad_bonus": [],
        "bad_pb": [],
    }

    with engine.connect() as conn:
        # Duplicates (dead under the canonical UNIQUE(draw_date), but kept for
        # legacy schemas without the constraint).
        dupes = conn.execute(
            text("SELECT draw_date, COUNT(*) FROM draws GROUP BY draw_date HAVING COUNT(*) > 1")
        ).fetchall()
        issues["duplicates"] = [d[0] for d in dupes]

        # Date gaps — era-aware cadence (M2). Missing draws within an era
        # still flag: weekly era gap > 7, Wed/Sat era gap > 4.
        rows = conn.execute(text("SELECT draw_date FROM draws ORDER BY draw_date")).fetchall()
        for i in range(len(rows) - 1):
            try:
                d1 = parse_draw_date(rows[i][0])
                d2 = parse_draw_date(rows[i + 1][0])
            except (ValueError, TypeError):
                issues["gaps"].append(f"{rows[i][0]} → {rows[i+1][0]} (unparseable date)")
                continue
            gap = (d2 - d1).days
            max_gap = 7 if d2 < TWICE_WEEKLY_START else 4
            if gap > max_gap:
                issues["gaps"].append(
                    f"{rows[i][0]} → {rows[i+1][0]} ({gap} days, expected ≤{max_gap})"
                )

        # Row-level checks
        for row in conn.execute(text("SELECT draw_date, numbers, bonus, powerball FROM draws")):
            draw_date, nums_str, bonus, pb = row
            try:
                row_date = parse_draw_date(draw_date)
            except (ValueError, TypeError):
                issues["gaps"].append(f"{draw_date}: unparseable draw_date")
                row_date = None

            nums: list[int] | None = None
            try:
                nums = [int(x) for x in nums_str.split(",")]
            except (ValueError, AttributeError):
                issues["bad_numbers"].append(f"{draw_date}: parse error '{nums_str}'")
            if nums is not None:
                if len(nums) != 6:
                    issues["bad_numbers"].append(f"{draw_date}: {len(nums)} numbers (expected 6)")
                elif len(set(nums)) != 6:
                    issues["bad_numbers"].append(f"{draw_date}: duplicate numbers")
                elif any(not (1 <= n <= 40) for n in nums):
                    bad = next(n for n in nums if not (1 <= n <= 40))
                    issues["bad_numbers"].append(f"{draw_date}: number {bad} out of range")

            if not isinstance(bonus, int) or isinstance(bonus, bool) or not (1 <= bonus <= 40):
                issues["bad_bonus"].append(f"{draw_date}: bonus {bonus}")
            elif nums is not None and bonus in nums:
                issues["bad_bonus"].append(f"{draw_date}: bonus {bonus} is a main number")

            if row_date is not None and pb == 0 and row_date < POWERBALL_LAUNCH_DATE:
                pass  # legitimate pre-Powerball representation (C4/M2)
            else:
                try:
                    validate_powerball(pb, draw_date)
                except (ValueError, TypeError):
                    issues["bad_pb"].append(f"{draw_date}: powerball {pb}")

    return issues


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Unified data pipeline")
    parser.add_argument("--date", help="Specific draw date (YYYY-MM-DD)")
    parser.add_argument("--validate", action="store_true", help="Validate database integrity")
    parser.add_argument(
        "--db",
        default=None,
        help="SQLite path to validate (use a COPY; never validates the live DB in-place)",
    )
    args = parser.parse_args()

    if args.validate:
        if args.db:
            from pathlib import Path

            from sqlalchemy import create_engine

            target = Path(args.db).resolve()
            if not target.exists():
                parser.error(f"--db path does not exist: {target}")
            from config.settings import DB_PATH as _LIVE_DB

            if target == Path(_LIVE_DB).resolve():
                parser.error(
                    "refusing to validate the live DB in-place — pass a COPY "
                    "(see `make check`)"
                )
            issues = validate_db(engine=create_engine(f"sqlite:///{target}"))
        else:
            issues = validate_db()
        total = sum(len(v) for v in issues.values())
        print(f"DB Validation: {total} issues found\n")
        for category, items in issues.items():
            if items:
                print(f"  {category}: {len(items)}")
                for item in items[:10]:
                    print(f"    - {item}")
                if len(items) > 10:
                    print(f"    ... and {len(items) - 10} more")
        if total == 0:
            print("  No issues found — database is clean.")
    else:
        fetcher = DataFetcher()
        result = fetcher.fetch(args.date)
        if result:
            print(f"Success: {result['draw_date']} — {result['numbers']}")
        else:
            print("Failed to fetch draw.")
