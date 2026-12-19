## Modified By: Callam
## Project: Lotto Generator
## Purpose of File: Manage Input/Output for Generated Ticket Data
## Description:
## This file provides functions to handle the saving and loading of generated lottery ticket data
## to and from the `current_ticket.json` file. The file ensures data integrity, handles errors gracefully,
## and logs relevant information for debugging.

import json  # For JSON read/write operations
import logging  # For logging events and errors
import os  # For checking file existence
import tempfile  # For atomic writes (D/m9)
from numbers import Integral  # Integer validation incl. numpy ints (D/m9)
from typing import Any, cast  # For type annotations

from powerball_rules import (  # Game rules — single source of truth (D/m9)
    LOTTO_NUMBERS_PER_DRAW,
    LOTTO_POOL_SIZE,
    POWERBALL_MAX_NEW,
)

# Configure logging for this module
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

# Constants for file paths
CURRENT_TICKET_FILE = "current_ticket.json"  # The file storing the current ticket data


def load_current_ticket() -> dict[str, list[dict[str, Any]]]:
    """
    Loads the currently generated ticket lines from `current_ticket.json`.

    Expected JSON structure:
    {
        "current_ticket": [
            {"line": [int, int, ...], "powerball": int},
            ...
        ]
    }

    Returns:
    - Dict[str, List[Dict[str, Any]]]: The loaded ticket data. If the file does not exist or contains
      invalid JSON, returns an empty ticket structure.
    """
    # Check if the file exists
    if not os.path.exists(CURRENT_TICKET_FILE):
        logging.warning(f"'{CURRENT_TICKET_FILE}' not found. Returning empty ticket structure.")
        return {"current_ticket": []}

    try:
        # Open and load JSON data from the file
        with open(CURRENT_TICKET_FILE) as f:
            data = json.load(f)
            # Validate that the file contains the expected structure
            if "current_ticket" not in data or not isinstance(data["current_ticket"], list):
                logging.error(
                    f"Invalid structure in '{CURRENT_TICKET_FILE}'. Expected 'current_ticket' as a list."
                )
                return {"current_ticket": []}
            logging.info(f"Successfully loaded ticket data from '{CURRENT_TICKET_FILE}'.")
            return cast(dict[str, list[dict[str, Any]]], data)
    except json.JSONDecodeError as e:
        logging.error(
            f"Error decoding JSON from '{CURRENT_TICKET_FILE}': {e}. Returning empty ticket structure."
        )
        return {"current_ticket": []}
    except Exception as e:
        logging.error(
            f"Unexpected error loading '{CURRENT_TICKET_FILE}': {e}. Returning empty ticket structure."
        )
        return {"current_ticket": []}


def save_current_ticket(ticket: list[dict[str, Any]]) -> None:
    """
    Saves the generated ticket lines to `current_ticket.json`.

    Each ticket entry should be a dictionary with:
        - "line": List[int] - A list of main lottery numbers.
        - "powerball": int - The Powerball number.

    D (m9): every entry is VALIDATED (exactly LOTTO_NUMBERS_PER_DRAW distinct
    integers in 1..LOTTO_POOL_SIZE; Powerball 1..POWERBALL_MAX_NEW) and
    invalid entries raise ValueError instead of being silently coerced or
    skipped. The file is written ATOMICALLY (temp file + os.replace) so a
    failed write never corrupts the previous ticket.

    Args:
    - ticket (List[Dict[str, Any]]): A list of ticket entries to be saved.

    Raises:
    - ValueError: If the ticket data is not in the expected format.
    """
    # Validate that the ticket data is a list
    if not isinstance(ticket, list):
        logging.error("Ticket data must be a list of dictionaries.")
        raise ValueError("Invalid ticket format: Expected a list of dictionaries.")

    normalized_ticket = []  # To store validated ticket entries
    for idx, line_dict in enumerate(ticket):
        if not isinstance(line_dict, dict) or "line" not in line_dict or "powerball" not in line_dict:
            raise ValueError(
                f"Ticket entry {idx}: expected a dict with 'line' and 'powerball' keys."
            )
        line = line_dict["line"]
        pball = line_dict["powerball"]
        if not isinstance(line, (list, tuple)) or len(line) != LOTTO_NUMBERS_PER_DRAW:
            raise ValueError(
                f"Ticket entry {idx}: line must have exactly {LOTTO_NUMBERS_PER_DRAW} numbers."
            )
        if any(isinstance(n, bool) or not isinstance(n, Integral) for n in line):
            raise ValueError(f"Ticket entry {idx}: main numbers must be integers.")
        if len(set(line)) != LOTTO_NUMBERS_PER_DRAW:
            raise ValueError(f"Ticket entry {idx}: duplicate main numbers.")
        if any(not (1 <= n <= LOTTO_POOL_SIZE) for n in line):
            raise ValueError(
                f"Ticket entry {idx}: main numbers must be in 1..{LOTTO_POOL_SIZE}."
            )
        if isinstance(pball, bool) or not isinstance(pball, Integral) or not (
            1 <= pball <= POWERBALL_MAX_NEW
        ):
            raise ValueError(
                f"Ticket entry {idx}: powerball must be an integer in 1..{POWERBALL_MAX_NEW}."
            )
        normalized_ticket.append({"line": [int(n) for n in line], "powerball": int(pball)})

    # Prepare the data to save
    data_to_save = {"current_ticket": normalized_ticket}

    # Atomic write: temp file in the same directory, then os.replace.
    target = os.path.abspath(CURRENT_TICKET_FILE)
    fd, tmp_path = tempfile.mkstemp(
        dir=os.path.dirname(target), prefix=".current_ticket_", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data_to_save, f, indent=2)
        os.replace(tmp_path, target)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    logging.info(
        f"Successfully saved {len(normalized_ticket)} ticket line(s) to '{CURRENT_TICKET_FILE}'."
    )
