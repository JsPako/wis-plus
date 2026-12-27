"""SQLite connection handling for the WIS+ database.

PRAGMA foreign_keys is per-connection in SQLite, so every connection
opened here sets it explicitly.

Use transaction() for anything that writes: the transaction commits when
the block finishes and rolls back if an exception is raised inside it.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

DB_PATH = Path(__file__).parent / "wis.db"

# How long a connection waits on a locked database before raising,
# instead of failing immediately with "database is locked".
BUSY_TIMEOUT_MS = 5000


def connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    """Open a connection with the settings every caller needs."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    return conn


@contextmanager
def transaction(db_path: Path = DB_PATH) -> Iterator[sqlite3.Connection]:
    """Yield a connection inside a transaction.

    Commits on success, rolls back on any exception.
    """
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def fetch_all(query: str, params: Sequence[Any] = (), db_path: Path = DB_PATH) -> list[sqlite3.Row]:
    """Read-only convenience: run a query and return all rows."""
    conn = connect(db_path)
    try:
        return conn.execute(query, params).fetchall()
    finally:
        conn.close()


def fetch_one(query: str, params: Sequence[Any] = (), db_path: Path = DB_PATH) -> Optional[sqlite3.Row]:
    """Read-only convenience: run a query and return the first row or None."""
    conn = connect(db_path)
    try:
        return conn.execute(query, params).fetchone()
    finally:
        conn.close()


# Columns of entries that callers may set. source and topic are NOT NULL
# and must be provided on insert. Timestamp columns are managed by the
# schema and the helpers below, never by callers.
ENTRY_COLUMNS = (
    "source",
    "topic",
    "procedure_type",
    "applies_to",
    "notes",
    "page_start",
    "page_end",
    "tools",
    "torque_nm",
    "torque_angle_deg",
    "orientation",
)


def _check_fields(fields: dict, allowed: Sequence[str]) -> None:
    unknown = set(fields) - set(allowed)
    if unknown:
        raise ValueError(f"unknown field(s): {', '.join(sorted(unknown))}")
    if "updated_at" in fields:
        raise ValueError("'updated_at' is managed automatically")


def insert_entry(fields: dict, db_path: Path = DB_PATH) -> int:
    """Insert one entry. Returns the new row id.

    source and topic are required (NOT NULL in the schema).
    """
    _check_fields(fields, ENTRY_COLUMNS)
    if "source" not in fields or "topic" not in fields:
        raise ValueError("source and topic are required")
    cols = ", ".join(fields)
    placeholders = ", ".join("?" * len(fields))
    with transaction(db_path) as conn:
        cur = conn.execute(f"INSERT INTO entries ({cols}) VALUES ({placeholders})", tuple(fields.values()))
        return cur.lastrowid


def amend_entry(entry_id: int, fields: dict, db_path: Path = DB_PATH) -> int:
    """Update the given fields of one entry.

    Returns the number of rows updated: 0 if the id does not exist.
    Raises ValueError if no fields are given.
    """
    _check_fields(fields, ENTRY_COLUMNS)
    if not fields:
        raise ValueError("no fields to amend")
    sets = ", ".join(f"{col} = ?" for col in fields)
    with transaction(db_path) as conn:
        cur = conn.execute(
            f"UPDATE entries SET {sets}, updated_at = datetime('now') WHERE id = ?",
            tuple(fields.values()) + (entry_id,),
        )
        return cur.rowcount


def delete_entry(entry_id: int, db_path: Path = DB_PATH) -> None:
    """Delete one entry by id. Does nothing if the id does not exist."""
    with transaction(db_path) as conn:
        conn.execute("DELETE FROM entries WHERE id = ?", (entry_id,))