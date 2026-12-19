## Modified By: Callam / CodeWhale
## Project: Lotto Generator
## Purpose of File: Database Initialization and Management
## Description:
## This file provides database functions using SQLAlchemy Core, supporting
## both SQLite (default) and PostgreSQL via the DATABASE_URL setting.
## All function signatures are backward-compatible with the old sqlite3 API.

from typing import Any

from numbers import Integral

import logging

from sqlalchemy import (
    Column,
    Connection,
    Float,
    Integer,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    text,
)

from database_engine import get_engine

logger = logging.getLogger(__name__)
from powerball_rules import (
    LOTTO_NUMBERS_PER_DRAW,
    LOTTO_POOL_SIZE,
    POWERBALL_LAUNCH_DATE,
    parse_draw_date,
    validate_powerball,
)

# ---------------------------------------------------------------------------
# Table metadata for schema introspection / creation
# ---------------------------------------------------------------------------
_metadata = MetaData()

_draws_table = Table(
    "draws",
    _metadata,
    Column("draw_id", Integer, primary_key=True),
    Column("draw_date", Text, nullable=False, unique=True),
    Column("numbers", Text, nullable=False),
    Column("bonus", Integer, nullable=False),
    Column("powerball", Integer, nullable=False),
    # C5 (audit 2026-12-15): match the migrated live schema (alembic 006) so
    # fresh DBs created via create_all are canonical too. Row validity is
    # enforced by validate_draw, NOT by CHECK constraints (which diverged
    # between fresh and existing DBs and rejected legitimate pre-launch pb=0).
    Column("draw_number", Integer),
    Column("rule_era", Text),
)

_epochs_table = Table(
    "epochs",
    _metadata,
    Column("id", Integer, primary_key=True),
    Column("run_date", Text, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("loss", Float, nullable=False),
    Column("val_loss", Float, nullable=False),
    Column("binary_accuracy", Float, nullable=False),
    Column("val_binary_accuracy", Float, nullable=False),
    Column("auc", Float, nullable=False),
    Column("val_auc", Float, nullable=False),
    Column("mae", Float, nullable=False),
    Column("val_mae", Float, nullable=False),
)

# ---------------------------------------------------------------------------
# Syndicate tables (see syndicate.py)
# ---------------------------------------------------------------------------
_syndicates_table = Table(
    "syndicates",
    _metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", Text, nullable=False),
    Column("created_by", Integer, nullable=False),  # auth users.id
    Column("created_at", Text, server_default=text("CURRENT_TIMESTAMP")),
    Column("total_contribution", Float, nullable=False, server_default=text("0")),
)

_members_table = Table(
    "members",
    _metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("syndicate_id", Integer, nullable=False),
    Column("user_id", Integer, nullable=False),  # auth users.id
    Column("contribution_pct", Float, nullable=False),
    Column("email", Text),
    UniqueConstraint("syndicate_id", "user_id", name="uq_member_syndicate_user"),
)

_syndicate_tickets_table = Table(
    "syndicate_tickets",
    _metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("syndicate_id", Integer, nullable=False),
    Column("ticket_numbers", Text, nullable=False),  # JSON list of 6 ints
    Column("draw_id", Text, nullable=False),
    Column("contributor_splits", Text),  # JSON {user_id: pct}
)


# ---------------------------------------------------------------------------
# Connection helper
# ---------------------------------------------------------------------------
def get_connection() -> Connection:
    """Return a SQLAlchemy Connection from the engine pool.

    Callers MUST call ``conn.close()`` or use a context manager.
    """
    engine = get_engine()
    return engine.connect()


# ---------------------------------------------------------------------------
# Schema management
# ---------------------------------------------------------------------------
def initialize_database(engine: Any = None) -> None:
    """Ensure the canonical tables exist (create if missing).

    C5: accepts an optional engine so importers can create the SAME canonical
    schema on a target path — fresh and existing DBs behave identically.
    """
    if engine is None:
        engine = get_engine()
    # Create tables that don't exist yet
    _metadata.create_all(engine, checkfirst=True)


# ---------------------------------------------------------------------------
# Draw operations
# ---------------------------------------------------------------------------
def validate_draw(
    draw_date: str,
    numbers: list[int] | tuple[int, ...],
    bonus: int,
    powerball: int,
    *,
    check_duplicate: bool = True,
) -> None:
    """Validate a draw against NZ Lotto game rules; raise ValueError on violation.

    C4 fix (audit 2026-12-15): reusable boundary validator, called by
    insert_draw before any DB write and exposed for csv_importer (C5).
    All ranges/era boundaries come from powerball_rules — nothing hardcoded
    here. Rules verified against the full stored history (1987-2026):

    - draw_date must be parseable (ISO or MyLotto formats).
    - exactly LOTTO_NUMBERS_PER_DRAW distinct integers in 1..LOTTO_POOL_SIZE.
    - bonus: integer 1..LOTTO_POOL_SIZE, never one of the main numbers
      (always present in legitimate history; never 0/NULL).
    - powerball: 0 allowed only before POWERBALL_LAUNCH_DATE (pre-Powerball
      era); otherwise the era-correct range via validate_powerball
      (1-10 before 2026-09-16, 1-14 on/after).
    - duplicate draw_date rejected (schema UNIQUE(draw_date)); pass
      check_duplicate=False for pure field validation without a DB lookup.

    Raises
    ------
    ValueError
        With a clear message naming the violated rule. Performs no writes.
    """
    try:
        parsed_date = parse_draw_date(draw_date)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid draw_date {draw_date!r}: {exc}") from exc

    if not isinstance(numbers, (list, tuple)):
        raise ValueError(
            f"numbers must be a list/tuple of integers, got {type(numbers).__name__}"
        )
    if len(numbers) != LOTTO_NUMBERS_PER_DRAW:
        raise ValueError(
            f"expected {LOTTO_NUMBERS_PER_DRAW} main numbers, got {len(numbers)}"
        )
    for n in numbers:
        if isinstance(n, bool) or not isinstance(n, Integral):
            raise ValueError(f"main numbers must be integers, got {n!r}")
        if not 1 <= n <= LOTTO_POOL_SIZE:
            raise ValueError(f"main number {n} out of range 1-{LOTTO_POOL_SIZE}")
    if len(set(numbers)) != LOTTO_NUMBERS_PER_DRAW:
        raise ValueError("duplicate numbers in main draw")

    if isinstance(bonus, bool) or not isinstance(bonus, Integral):
        raise ValueError(f"bonus must be an integer, got {bonus!r}")
    if not 1 <= bonus <= LOTTO_POOL_SIZE:
        raise ValueError(f"bonus {bonus} out of range 1-{LOTTO_POOL_SIZE}")
    if bonus in numbers:
        raise ValueError(f"bonus {bonus} cannot be one of the main numbers")

    if isinstance(powerball, bool) or not isinstance(powerball, Integral):
        raise ValueError(f"powerball must be an integer, got {powerball!r}")
    if powerball == 0:
        if parsed_date >= POWERBALL_LAUNCH_DATE:
            raise ValueError(
                f"powerball 0 invalid on {draw_date}: Powerball draws exist from "
                f"{POWERBALL_LAUNCH_DATE.isoformat()} onwards"
            )
    else:
        # Era-aware official validation (raises ValueError with the valid range).
        validate_powerball(int(powerball), parsed_date)

    if check_duplicate and draw_exists(draw_date):
        raise ValueError(f"draw for {draw_date} already exists (UNIQUE draw_date)")


def insert_draw(
    draw_date: str,
    numbers: list[int],
    bonus: int,
    powerball: int,
) -> int | None:
    """Insert a single draw record. Returns new draw_id, or None on DB error.

    C4 fix (audit 2026-12-15): the draw is validated by validate_draw BEFORE
    any DB write; invalid draws (range/count/duplicates/bonus/era/duplicate
    date) raise ValueError and leave the database unchanged.

    Raises
    ------
    ValueError
        If the draw violates game rules or the date already exists.
    """
    validate_draw(draw_date, numbers, bonus, powerball)
    numbers_str = ",".join(str(n) for n in numbers)
    engine = get_engine()
    with engine.connect() as conn:
        try:
            # Get next draw_id
            result = conn.execute(text("SELECT COALESCE(MAX(draw_id), 0) FROM draws"))
            max_id = result.scalar()
            new_id = (max_id or 0) + 1

            conn.execute(
                text(
                    "INSERT INTO draws (draw_id, draw_date, numbers, bonus, powerball) "
                    "VALUES (:draw_id, :draw_date, :numbers, :bonus, :powerball)"
                ),
                {
                    "draw_id": new_id,
                    "draw_date": draw_date,
                    "numbers": numbers_str,
                    "bonus": bonus,
                    "powerball": powerball,
                },
            )
            conn.commit()
            return new_id
        except Exception as e:
            conn.rollback()
            print(f"Error inserting draw on {draw_date}: {e}")
            return None


def fetch_all_draws() -> list[dict[str, Any]]:
    """Fetch all draw records, ordered by date ascending."""
    engine = get_engine()
    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT draw_date, numbers, bonus, powerball FROM draws ORDER BY draw_date ASC")
        )
        rows = result.fetchall()
        draws_list = []
        for draw_date, nums_str, bonus, powerball in rows:
            try:
                num_list = [int(x) for x in str(nums_str).split(",")]
            except (ValueError, AttributeError):
                # D (m8): never drop a corrupt row silently.
                logger.warning(
                    "fetch_all_draws: skipping corrupt numbers row for %s: %r",
                    draw_date,
                    nums_str,
                )
                continue
            draws_list.append(
                {
                    "draw_date": draw_date,
                    "numbers": num_list,
                    "bonus": bonus,
                    "powerball": powerball,
                }
            )
        return draws_list


def fetch_recent_draws(limit: int = 10) -> list[dict[str, Any]]:
    """Fetch the most recent `limit` draw records."""
    engine = get_engine()
    with engine.connect() as conn:
        result = conn.execute(
            text(
                "SELECT draw_date, numbers, bonus, powerball "
                "FROM draws ORDER BY draw_date DESC LIMIT :limit"
            ),
            {"limit": limit},
        )
        rows = result.fetchall()
        draws_list = []
        for draw_date, nums_str, bonus, powerball in rows:
            try:
                num_list = [int(x) for x in str(nums_str).split(",")]
            except (ValueError, AttributeError):
                # D (m8): never drop a corrupt row silently.
                logger.warning(
                    "fetch_recent_draws: skipping corrupt numbers row for %s: %r",
                    draw_date,
                    nums_str,
                )
                continue
            draws_list.append(
                {
                    "draw_date": draw_date,
                    "numbers": num_list,
                    "bonus": bonus,
                    "powerball": powerball,
                }
            )
        return draws_list


def fetch_draw_by_date(draw_date: str) -> dict[str, Any] | None:
    """Fetch a single draw by its date."""
    engine = get_engine()
    with engine.connect() as conn:
        result = conn.execute(
            text(
                "SELECT draw_date, numbers, bonus, powerball "
                "FROM draws WHERE draw_date = :draw_date"
            ),
            {"draw_date": draw_date},
        )
        row = result.fetchone()
        if row:
            try:
                num_list = [int(x) for x in str(row[1]).split(",")]
            except (ValueError, AttributeError):
                return None
            return {
                "draw_date": row[0],
                "numbers": num_list,
                "bonus": row[2],
                "powerball": row[3],
            }
        return None


def draw_exists(draw_date: str) -> bool:
    """Return True if a draw with the given date already exists."""
    engine = get_engine()
    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT 1 FROM draws WHERE draw_date = :draw_date"),
            {"draw_date": draw_date},
        )
        return result.fetchone() is not None


# ---------------------------------------------------------------------------
# Epoch metrics
# ---------------------------------------------------------------------------
def insert_epoch_metrics(
    run_date: str,
    epoch: int,
    loss: float,
    val_loss: float,
    binary_accuracy: float,
    val_binary_accuracy: float,
    auc: float,
    val_auc: float,
    mae: float,
    val_mae: float,
) -> int | None:
    """Insert a single epoch's training metrics. Returns row id or None."""
    engine = get_engine()
    with engine.connect() as conn:
        try:
            result = conn.execute(
                text(
                    "INSERT INTO epochs (run_date, epoch, loss, val_loss, "
                    "binary_accuracy, val_binary_accuracy, auc, val_auc, mae, val_mae) "
                    "VALUES (:run_date, :epoch, :loss, :val_loss, "
                    ":bin_acc, :val_bin_acc, :auc, :val_auc, :mae, :val_mae)"
                ),
                {
                    "run_date": run_date,
                    "epoch": epoch,
                    "loss": loss,
                    "val_loss": val_loss,
                    "bin_acc": binary_accuracy,
                    "val_bin_acc": val_binary_accuracy,
                    "auc": auc,
                    "val_auc": val_auc,
                    "mae": mae,
                    "val_mae": val_mae,
                },
            )
            conn.commit()
            return result.lastrowid
        except Exception as e:
            conn.rollback()
            print("Error inserting epoch metrics:", e)
            return None
