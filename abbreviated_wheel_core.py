"""Pure pool/Powerball logic for the abbreviated-wheel Streamlit page.

Batch C (audit 2026-12-15, M10): the stats/selection logic lives here as
importable pure functions so it can be tested headlessly; abbreviated_wheel.py
keeps only thin UI wiring. No Streamlit import in this module.

Era rules are reused from powerball_rules (single source of truth):
pre-launch rows (before POWERBALL_LAUNCH_DATE) and pb=0 are NOT Powerball
observations, and each row's PB is validated against its own era maximum.

DB access is strictly READ-ONLY (mode=ro URI) so callers can never write the
live database (C4b guard).
"""

from __future__ import annotations

import random
import sqlite3
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path

from powerball_rules import (
    LOTTO_NUMBERS_PER_DRAW,
    LOTTO_POOL_SIZE,
    POWERBALL_LAUNCH_DATE,
    parse_draw_date,
    powerball_max_for_date,
)

LOTTO_MIN = 1
LOTTO_MAX = LOTTO_POOL_SIZE
TICKET_SIZE = LOTTO_NUMBERS_PER_DRAW
PB_MIN = 1

STRATEGIES = ("random", "hot", "cold", "balanced")


# ---------------------------------------------------------------------------
# Era-valid Powerball statistics (C1)
# ---------------------------------------------------------------------------
def era_valid_pb(pb: object, draw_date: object) -> bool:
    """True when (pb, draw_date) is a legitimate Powerball observation.

    Excludes pre-launch rows (date < POWERBALL_LAUNCH_DATE), pb=0/None,
    non-integers, unparseable dates, and values above the row's era maximum.
    """
    if isinstance(pb, bool) or not isinstance(pb, int):
        return False
    if pb < 1:
        return False
    try:
        d = parse_draw_date(draw_date)
    except (ValueError, TypeError):
        return False
    if d < POWERBALL_LAUNCH_DATE:
        return False
    return pb <= powerball_max_for_date(d)


def hot_powerball_from_rows(rows: Iterable[tuple[object, object]]) -> int | None:
    """Most frequent era-valid Powerball from (pb, draw_date) rows.

    Returns None when there is no era-valid PB history — never 0 and never
    a random substitute. Ties break to the smallest number (deterministic
    regardless of row order).
    """
    freq: Counter[int] = Counter()
    for pb, draw_date in rows:
        if era_valid_pb(pb, draw_date):
            freq[pb] += 1
    if not freq:
        return None
    return min(freq.items(), key=lambda kv: (-kv[1], kv[0]))[0]


# ---------------------------------------------------------------------------
# Input parsing / validation (C3)
# ---------------------------------------------------------------------------
def parse_number_list(text: str) -> list[int]:
    """Parse comma- or whitespace-separated integers.

    Raises ValueError with a clear message on any non-integer token (the old
    UI silently dropped invalid tokens).
    """
    nums: list[int] = []
    for token in text.replace(",", " ").split():
        try:
            nums.append(int(token))
        except ValueError:
            raise ValueError(
                f"Invalid number {token!r}: use comma-separated integers."
            ) from None
    return nums


def dedupe_numbers(nums: Iterable[int]) -> list[int]:
    """Order-preserving dedupe (force-include '7,7' becomes a single 7)."""
    seen: set[int] = set()
    out: list[int] = []
    for n in nums:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def validate_numbers(nums: Sequence[int], label: str = "Numbers") -> None:
    """Range-check against the Lotto pool (1..LOTTO_POOL_SIZE)."""
    bad = [n for n in nums if not (LOTTO_MIN <= n <= LOTTO_MAX)]
    if bad:
        raise ValueError(
            f"{label} must be between {LOTTO_MIN} and {LOTTO_MAX}. Invalid: {bad}"
        )


# ---------------------------------------------------------------------------
# Main-number frequency statistics
# ---------------------------------------------------------------------------
def main_frequencies_from_rows(number_strings: Iterable[str | None]) -> Counter[int]:
    """Count main-number occurrences; malformed rows are skipped, not fatal."""
    freq: Counter[int] = Counter()
    for raw in number_strings:
        if not raw:
            continue
        try:
            nums = [int(x) for x in str(raw).split(",")]
        except (ValueError, TypeError):
            continue
        freq.update(n for n in nums if LOTTO_MIN <= n <= LOTTO_MAX)
    return freq


def rank_hot(freq: Counter[int], candidates: Sequence[int]) -> list[int]:
    """Most frequent first; ties break to the smallest number (deterministic)."""
    return sorted(candidates, key=lambda n: (-freq.get(n, 0), n))


def rank_cold(freq: Counter[int], candidates: Sequence[int]) -> list[int]:
    """Genuinely least frequent first (zero-frequency numbers are coldest).

    Ties break to the smallest number. Unlike the old 'not in hot set'
    definition this always yields a full ranking, even when every number
    has appeared at least once.
    """
    return sorted(candidates, key=lambda n: (freq.get(n, 0), n))


# ---------------------------------------------------------------------------
# Pool generation (C2/C3)
# ---------------------------------------------------------------------------
def generate_pool(
    pool_size: int,
    strategy: str,
    include: Sequence[int],
    exclude: Sequence[int],
    freq: Counter[int] | None = None,
    rng: random.Random | None = None,
) -> list[int]:
    """Build a sorted, duplicate-free pool of exactly ``pool_size`` numbers.

    - hot/cold rank the available numbers by observed frequency (cold =
      genuinely least frequent). They NEVER fall back to random sampling.
    - balanced keeps the deterministic range-spread interleave.
    - random samples via ``rng`` (default: the global random module, so a
      global seed makes it reproducible).
    - include is deduped and range/count-validated; exclude wins over include
      (existing semantics). Insufficient available numbers raise ValueError
      instead of silently topping up with random picks.
    """
    if not (TICKET_SIZE <= pool_size <= LOTTO_MAX):
        raise ValueError(f"Pool size must be {TICKET_SIZE}-{LOTTO_MAX}.")
    if strategy not in STRATEGIES:
        raise ValueError(f"Unknown strategy: {strategy!r}. Choose from {STRATEGIES}.")

    include = dedupe_numbers(include)
    exclude = dedupe_numbers(exclude)
    validate_numbers(include, "Force-include numbers")
    validate_numbers(exclude, "Exclude numbers")
    if len(include) > pool_size:
        raise ValueError(
            f"Cannot force-include {len(include)} numbers in a pool of {pool_size}."
        )

    exclude_set = set(exclude)
    available = [n for n in range(LOTTO_MIN, LOTTO_MAX + 1) if n not in exclude_set]
    if len(available) < pool_size:
        raise ValueError(
            f"Only {len(available)} numbers available after exclusions; "
            f"need {pool_size}. Remove some exclusions."
        )

    include = [n for n in include if n not in exclude_set]
    include_set = set(include)
    remaining = [n for n in available if n not in include_set]
    needed = pool_size - len(include)
    freq = freq if freq is not None else Counter()

    if strategy == "hot":
        picks = rank_hot(freq, remaining)[:needed]
    elif strategy == "cold":
        picks = rank_cold(freq, remaining)[:needed]
    elif strategy == "balanced":
        picks = []
        sources = [remaining, remaining[::-1], remaining[::2], remaining[1::2]]
        idx = 0
        while len(picks) < needed and idx < 2000:
            src = sources[idx % len(sources)]
            pos = idx // len(sources)
            if pos < len(src) and src[pos] not in picks:
                picks.append(src[pos])
            idx += 1
        if len(picks) < needed:
            raise ValueError("Balanced strategy could not fill the pool.")
    else:  # random
        r = rng if rng is not None else random
        picks = r.sample(remaining, needed)

    pool = include + picks
    if len(pool) != pool_size or len(set(pool)) != pool_size:
        # Defensive: unreachable for valid inputs; explicit beats silent dupes.
        raise ValueError("Pool generation produced an invalid pool; aborting.")
    return sorted(pool)


# ---------------------------------------------------------------------------
# Read-only DB helpers
# ---------------------------------------------------------------------------
def _connect_ro(db_path: str | Path) -> sqlite3.Connection | None:
    p = Path(db_path)
    if not p.exists():
        return None
    return sqlite3.connect(f"file:{p.resolve()}?mode=ro", uri=True)


def load_draw_rows(db_path: str | Path) -> list[tuple[str | None, int | None, str | None]]:
    """(numbers, powerball, draw_date) rows; [] when the DB is missing/unreadable."""
    conn = _connect_ro(db_path)
    if conn is None:
        return []
    try:
        return conn.execute("SELECT numbers, powerball, draw_date FROM draws").fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def hot_powerball_from_db(db_path: str | Path) -> int | None:
    """Era-valid hot Powerball from the draws table; None when no valid history."""
    return hot_powerball_from_rows((pb, d) for _nums, pb, d in load_draw_rows(db_path))


def main_frequencies_from_db(db_path: str | Path) -> Counter[int]:
    return main_frequencies_from_rows(nums for nums, _pb, _d in load_draw_rows(db_path))
