#!/usr/bin/env python3
"""
csv_importer.py — Import lottery draw data from external CSV files.

Supports common formats from Kaggle, data.gov, and other sources.
Auto-detects column mappings based on header names and normalises
data into the unified lotto.db schema.

C5 fix (audit 2026-12-15) — import policy:
  * Dates: strict ISO YYYY-MM-DD ONLY. Ambiguous (e.g. 01/02/2025) or
    unparseable (e.g. 13/13/2025) dates are REJECTED with row number and
    reason — never guessed day-first/month-first, never stored verbatim.
  * Every row is validated with database.validate_draw (the C4 boundary
    validator) before insert: ranges, counts, duplicates, bonus-in-main,
    era-correct Powerball (pb=0 allowed only before the 2001-02-17 launch).
  * Duplicate draw_date (within the file or already in the DB) is SKIPPED —
    the importer's existing intended behavior — and counted separately.
  * Fresh DBs are created with the CANONICAL schema
    (database.initialize_database), identical to existing DBs; validity is
    enforced by validate_draw, not divergent CHECK constraints.
  * Two-phase import: ALL rows are validated first, then the valid rows are
    inserted in ONE transaction. A rejected row never touches the DB; a
    failed transaction rolls back everything.
  * Per-row REJECTED/SKIPPED report + summary; the CLI exits non-zero if
    any row was rejected or a structural error occurred.

Usage:
    python csv_importer.py input.csv --date-col Date --numbers-col Numbers
    python csv_importer.py input.csv --auto  # auto-detect columns
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sqlite3
import sys
from datetime import datetime

from config.settings import DB_PATH

# Common column name patterns for auto-detection
DATE_PATTERNS = ["draw_date", "date", "drawdate", "draw date"]
NUMBERS_PATTERNS = [
    "numbers",
    "main_numbers",
    "winning_numbers",
    "main",
    "balls",
    "result",
]
BONUS_PATTERNS = ["bonus", "bonus_ball", "bonusball", "supplementary"]
PB_PATTERNS = ["powerball", "power_ball", "pb", "power ball"]


def _normalise(name: str) -> str:
    """Strip whitespace, lowercase, replace underscores/spaces."""
    return re.sub(r"[_\s]+", "", name.lower())


def _auto_detect_columns(headers: list[str]) -> dict[str, str]:
    """Detect column names for date, numbers, bonus, powerball."""
    mapping: dict[str, str] = {}
    norm_headers = {_normalise(h): h for h in headers}

    # Date
    for pat in DATE_PATTERNS:
        if _normalise(pat) in norm_headers:
            mapping["date"] = norm_headers[_normalise(pat)]
            break

    # Numbers
    for pat in NUMBERS_PATTERNS:
        if _normalise(pat) in norm_headers:
            mapping["numbers"] = norm_headers[_normalise(pat)]
            break

    # Bonus
    for pat in BONUS_PATTERNS:
        if _normalise(pat) in norm_headers:
            mapping["bonus"] = norm_headers[_normalise(pat)]
            break

    # Powerball
    for pat in PB_PATTERNS:
        if _normalise(pat) in norm_headers:
            mapping["powerball"] = norm_headers[_normalise(pat)]
            break

    return mapping


def _parse_numbers(value: str) -> list[int]:
    """Parse numbers from '1 2 3 4 5 6', '1,2,3,4,5,6', '[1,2,3]' STRICTLY.

    C5 fix: every token must be an integer — non-numeric tokens raise
    ValueError instead of being silently dropped. Negatives parse here and
    are rejected by database.validate_draw so the report names the actual
    rule violated (range, count, duplicates).
    """
    cleaned = re.sub(r"[\[\]\{\}]", "", value)
    parts = [p for p in re.split(r"[\s,;|]+", cleaned.strip()) if p]
    if not parts:
        raise ValueError("empty numbers field")
    nums: list[int] = []
    for p in parts:
        if not re.fullmatch(r"-?\d+", p):
            raise ValueError(f"non-numeric token {p!r} in numbers field")
        nums.append(int(p))
    return nums


def _parse_int_field(row: dict, col: str | None, field: str) -> int:
    """Strict integer parse for bonus/powerball cells.

    Absent column -> 0: bonus=0 is rejected by validate_draw (bonus is always
    present in legitimate history); powerball=0 is legitimate only before
    POWERBALL_LAUNCH_DATE (pre-Powerball draws).
    """
    if not col:
        return 0
    raw = (row.get(col) or "").strip()
    if not raw:
        raise ValueError(f"empty {field} value")
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"invalid {field} {raw!r} (expected an integer)") from None


_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def import_csv(
    filepath: str,
    date_col: str | None = None,
    numbers_col: str | None = None,
    bonus_col: str | None = None,
    pb_col: str | None = None,
    auto: bool = False,
) -> int:
    """Import draws from a CSV file into lotto.db.

    C5 fix: strict ISO dates, per-row database.validate_draw, duplicate
    skipping (file-internal + DB), canonical fresh schema, and a two-phase
    validate-then-single-transaction import. See the module docstring for
    the full policy. Prints a per-row REJECTED/SKIPPED report and a summary.

    Parameters
    ----------
    filepath : str
        Path to the CSV file.
    date_col, numbers_col, bonus_col, pb_col : str or None
        Explicit column names. If None and auto=True, auto-detected.
    auto : bool
        Auto-detect column mappings from header names.

    Returns
    -------
    int
        Number of draws imported.
    """
    return _import_csv_impl(filepath, date_col, numbers_col, bonus_col, pb_col, auto)["imported"]


def _import_csv_impl(
    filepath: str,
    date_col: str | None,
    numbers_col: str | None,
    bonus_col: str | None,
    pb_col: str | None,
    auto: bool,
) -> dict:
    """Full import with counts: imported / skipped_duplicate / rejected / error."""
    import database
    import database_engine

    counts = {"imported": 0, "skipped_duplicate": 0, "rejected": 0, "error": False}

    def reject(row_num: int, field: str, reason: str) -> None:
        counts["rejected"] += 1
        print(f"  Row {row_num}: REJECTED [{field}] {reason}")

    if not os.path.exists(filepath):
        print(f"File not found: {filepath}")
        counts["error"] = True
        return counts

    # C5: canonical schema — the SAME creation path as the app/migrations, so
    # a fresh DB behaves identically to an existing one (no CHECK divergence).
    eng = database_engine.create_engine(f"sqlite:///{DB_PATH}")
    try:
        database.initialize_database(eng)
    finally:
        eng.dispose()

    conn = sqlite3.connect(DB_PATH)
    valid_rows: list[tuple[str, str, int, int]] = []
    try:
        with open(filepath, encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames is None:
                print("No headers found in CSV.")
                counts["error"] = True
                return counts

            headers = list(reader.fieldnames)

            # Auto-detect
            if auto or not (date_col and numbers_col):
                mapping = _auto_detect_columns(headers)
                date_col = date_col or mapping.get("date")
                numbers_col = numbers_col or mapping.get("numbers")
                bonus_col = bonus_col or mapping.get("bonus")
                pb_col = pb_col or mapping.get("powerball")

            if not date_col or not numbers_col:
                print("Could not identify date and numbers columns.")
                print(f"Headers: {headers}")
                print("Try: --date-col NAME --numbers-col NAME")
                counts["error"] = True
                return counts

            print(f"Columns: date={date_col}, numbers={numbers_col}, bonus={bonus_col}, pb={pb_col}")

            existing_dates = {r[0] for r in conn.execute("SELECT draw_date FROM draws")}
            seen_in_file: set[str] = set()

            # ---- Phase 1: parse + validate EVERY row (no writes) ----
            for row_num, row in enumerate(reader, 2):
                date_raw = (row.get(date_col) or "").strip()
                if not date_raw:
                    reject(row_num, "date", "empty date")
                    continue
                if not _ISO_DATE.fullmatch(date_raw):
                    reject(
                        row_num,
                        "date",
                        f"{date_raw!r} is not ISO YYYY-MM-DD; ambiguous or unparseable "
                        "dates are rejected, never guessed",
                    )
                    continue
                try:
                    datetime.strptime(date_raw, "%Y-%m-%d")
                except ValueError:
                    reject(row_num, "date", f"{date_raw!r} is not a valid calendar date")
                    continue

                try:
                    numbers = _parse_numbers(row.get(numbers_col) or "")
                except ValueError as e:
                    reject(row_num, "numbers", str(e))
                    continue

                try:
                    bonus = _parse_int_field(row, bonus_col, "bonus")
                    powerball = _parse_int_field(row, pb_col, "powerball")
                except ValueError as e:
                    reject(row_num, "bonus/powerball", str(e))
                    continue

                try:
                    database.validate_draw(date_raw, numbers, bonus, powerball, check_duplicate=False)
                except ValueError as e:
                    reject(row_num, "draw", str(e))
                    continue

                # Duplicates: SKIP (the importer's existing intended behavior).
                if date_raw in seen_in_file:
                    counts["skipped_duplicate"] += 1
                    print(f"  Row {row_num}: SKIPPED duplicate date {date_raw} within file")
                    continue
                if date_raw in existing_dates:
                    counts["skipped_duplicate"] += 1
                    print(f"  Row {row_num}: SKIPPED {date_raw} already in database")
                    continue
                seen_in_file.add(date_raw)
                valid_rows.append((date_raw, ",".join(str(n) for n in numbers), bonus, powerball))

        # ---- Phase 2: insert all valid rows in ONE transaction ----
        if valid_rows:
            try:
                max_id = conn.execute("SELECT COALESCE(MAX(draw_id), 0) FROM draws").fetchone()[0]
                conn.execute("BEGIN")
                conn.executemany(
                    "INSERT INTO draws (draw_id, draw_date, numbers, bonus, powerball) "
                    "VALUES (?, ?, ?, ?, ?)",
                    [
                        (max_id + i + 1, d, n, b, p)
                        for i, (d, n, b, p) in enumerate(valid_rows)
                    ],
                )
                conn.commit()
                counts["imported"] = len(valid_rows)
            except sqlite3.Error as e:
                conn.rollback()
                print(f"Import transaction failed — rolled back, DB unchanged: {e}")
                counts["rejected"] += len(valid_rows)
                counts["error"] = True
    finally:
        conn.close()

    print(
        f"Imported: {counts['imported']}, "
        f"Skipped (duplicate): {counts['skipped_duplicate']}, "
        f"Rejected (invalid): {counts['rejected']}"
    )
    return counts


def import_csv_draws(
    file_path: str,
    mapping: dict[str, str],
    delimiter: str = ",",
) -> int:
    """Import draws from a CSV file using a column-mapping dict.

    Parameters
    ----------
    file_path : str
        Path to the CSV file.
    mapping : dict
        Maps CSV column names to DB fields, e.g.:
        {'Date': 'draw_date', 'Numbers': 'numbers', 'Bonus': 'bonus', 'Powerball': 'powerball'}
        Recognised DB fields: draw_date, numbers, bonus, powerball.
    delimiter : str
        CSV delimiter (default ',').

    Returns
    -------
    int
        Number of rows inserted.
    """
    # Convert mapping to the format expected by import_csv
    date_col = mapping.get("draw_date")
    numbers_col = mapping.get("numbers")
    bonus_col = mapping.get("bonus")
    powerball_col = mapping.get("powerball")

    # If using the mapping dict, the keys are CSV column names
    # so we invert: find which CSV column maps to each DB field
    inv = {v: k for k, v in mapping.items()}
    date_col = inv.get("draw_date", date_col)
    numbers_col = inv.get("numbers", numbers_col)
    bonus_col = inv.get("bonus", bonus_col)
    powerball_col = inv.get("powerball", powerball_col)

    return import_csv(
        filepath=file_path,
        date_col=date_col,
        numbers_col=numbers_col,
        bonus_col=bonus_col,
        pb_col=powerball_col,
        auto=False,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description="Import lottery draws from CSV.")
    parser.add_argument("file", help="CSV file to import")
    parser.add_argument("--date-col", help="Date column name")
    parser.add_argument("--numbers-col", help="Numbers column name")
    parser.add_argument("--bonus-col", help="Bonus ball column name")
    parser.add_argument("--pb-col", help="Powerball column name")
    parser.add_argument("--auto", action="store_true", help="Auto-detect columns")
    args = parser.parse_args()

    result = _import_csv_impl(
        args.file,
        date_col=args.date_col,
        numbers_col=args.numbers_col,
        bonus_col=args.bonus_col,
        pb_col=args.pb_col,
        auto=args.auto,
    )
    # C5: non-zero exit when any row was rejected or a structural error occurred.
    sys.exit(1 if (result["rejected"] or result["error"]) else 0)


if __name__ == "__main__":
    main()
