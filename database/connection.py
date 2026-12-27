"""SQLite connection handling for the WIS+ database.

PRAGMA foreign_keys is per-connection in SQLite, so every connection
opened here sets it explicitly.

Use transaction() for anything that writes: the transaction commits when
the block finishes and rolls back if an exception is raised inside it.

Re-ingesting a changed file must not delete procedures by accident.
Replace the document's pages in place (DELETE FROM pages WHERE
document_id = ?, then insert the new pages) and re-point the entries
that belonged to it at the new page numbers, setting needs_review = 1.
Do not delete those entries: a procedure that also exists in another
document must survive. delete_document() is only for files that are
really gone.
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
    conn.execute("PRAGMA recursive_triggers = ON")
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


# Columns of entries that callers may set. source, topic and document_id
# are NOT NULL and must be provided on insert. Timestamp columns are
# managed by the schema and the helpers below, never by callers.
ENTRY_COLUMNS = (
    "source",
    "topic",
    "procedure_type",
    "applies_to",
    "notes",
    "document_id",
    "page_start",
    "page_end",
    "page_label",
    "label_inferred",
    "needs_review",
    "defers_to_dealer",
    "tools",
    "orientation",
)

DOCUMENT_COLUMNS = ("file_path", "file_hash", "source", "page_count")

PAGE_COLUMNS = ("document_id", "page_number", "text", "text_source", "native_text", "flag_reason")

ENTRY_SOURCE_COLUMNS = ("entry_id", "document_id", "page_start", "page_end")

TORQUE_STAGE_COLUMNS = ("entry_id", "component", "stage_no", "nm", "angle_deg")


def _check_fields(fields: dict, allowed: Sequence[str]) -> None:
    unknown = set(fields) - set(allowed)
    if unknown:
        raise ValueError(f"unknown field(s): {', '.join(sorted(unknown))}")
    if "updated_at" in fields:
        raise ValueError("'updated_at' is managed automatically")


def insert_entry(fields: dict, db_path: Path = DB_PATH) -> int:
    """Insert one entry. Returns the new row id.

    source, topic and document_id are required (NOT NULL in the schema).
    """
    _check_fields(fields, ENTRY_COLUMNS)
    missing = {"source", "topic", "document_id"} - set(fields)
    if missing:
        raise ValueError(f"missing required field(s): {', '.join(sorted(missing))}")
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
    """Delete one entry by id. Does nothing if the id does not exist.

    Its torque_stages and entry_sources rows go with it via foreign keys.
    """
    with transaction(db_path) as conn:
        conn.execute("DELETE FROM entries WHERE id = ?", (entry_id,))


def insert_document(fields: dict, db_path: Path = DB_PATH) -> int:
    """Insert one document. Returns the new row id.

    Raises sqlite3.IntegrityError if the file path is already stored:
    the path column is UNIQUE.
    """
    _check_fields(fields, DOCUMENT_COLUMNS)
    cols = ", ".join(fields)
    placeholders = ", ".join("?" * len(fields))
    with transaction(db_path) as conn:
        cur = conn.execute(f"INSERT INTO documents ({cols}) VALUES ({placeholders})", tuple(fields.values()))
        return cur.lastrowid


def insert_page(fields: dict, db_path: Path = DB_PATH) -> int:
    """Insert one page row. Returns the new row id.

    document_id and page_number are required. Raises
    sqlite3.IntegrityError on a duplicate (document_id, page_number) or
    a missing document.
    """
    _check_fields(fields, PAGE_COLUMNS)
    missing = {"document_id", "page_number"} - set(fields)
    if missing:
        raise ValueError(f"missing required field(s): {', '.join(sorted(missing))}")
    cols = ", ".join(fields)
    placeholders = ", ".join("?" * len(fields))
    with transaction(db_path) as conn:
        cur = conn.execute(f"INSERT INTO pages ({cols}) VALUES ({placeholders})", tuple(fields.values()))
        return cur.lastrowid


def add_entry_source(fields: dict, db_path: Path = DB_PATH) -> int:
    """Record that another document holds the same procedure.

    Returns the new row id. The other document must differ from the
    entry's own document; raises ValueError if it does not, or if the
    entry does not exist.
    """
    _check_fields(fields, ENTRY_SOURCE_COLUMNS)
    if "entry_id" not in fields or "document_id" not in fields:
        raise ValueError("entry_id and document_id are required")
    with transaction(db_path) as conn:
        entry = conn.execute(
            "SELECT document_id FROM entries WHERE id = ?", (fields["entry_id"],)
        ).fetchone()
        if entry is None:
            raise ValueError(f"entry {fields['entry_id']} does not exist")
        if entry["document_id"] == fields["document_id"]:
            raise ValueError("entry_sources must point at another document")
        cols = ", ".join(fields)
        placeholders = ", ".join("?" * len(fields))
        cur = conn.execute(f"INSERT INTO entry_sources ({cols}) VALUES ({placeholders})", tuple(fields.values()))
        return cur.lastrowid


def add_torque_stage(fields: dict, db_path: Path = DB_PATH) -> int:
    """Add one torque or angle stage to an entry. Returns the new row id.

    component names the bolt or fitting, or is "" when unnamed. Limits
    (stage number, Nm range, angle range) are enforced by the schema and
    raise sqlite3.IntegrityError.
    """
    _check_fields(fields, TORQUE_STAGE_COLUMNS)
    if "entry_id" not in fields or "stage_no" not in fields:
        raise ValueError("entry_id and stage_no are required")
    fields.setdefault("component", "")
    cols = ", ".join(fields)
    placeholders = ", ".join("?" * len(fields))
    with transaction(db_path) as conn:
        cur = conn.execute(f"INSERT INTO torque_stages ({cols}) VALUES ({placeholders})", tuple(fields.values()))
        return cur.lastrowid


def delete_document(document_id: int, db_path: Path = DB_PATH) -> None:
    """Delete a document and everything that only exists because of it.

    Done in one transaction. Entries that pointed at this document are
    handled per entry:

    - If the entry has an entry_sources row for another document, that
      row is promoted onto the entry: document_id and page range move to
      it, entries.source is set to that document's source, and the row
      is removed. Any further entry_sources rows stay: they are still
      other documents holding the same procedure.
    - Otherwise the entry is deleted, which cascades to its torque_stages
      and entry_sources rows.

    Pages of the document cascade away and the FTS index follows via
    triggers. entry_sources rows that pointed at this document are
    deleted first, so entries that only had this document as a source
    are deleted and entries with other sources stay unchanged.
    Does nothing if the document id does not exist.
    """
    with transaction(db_path) as conn:
        # Rows that point at this document go first. That covers
        # secondary-source rows and any row that now points at the
        # document the entry itself lives in, so promotion below can
        # only pick a row for a different document and a self row can
        # never survive the delete.
        conn.execute("DELETE FROM entry_sources WHERE document_id = ?", (document_id,))
        entries = conn.execute(
            "SELECT id FROM entries WHERE document_id = ?", (document_id,)
        ).fetchall()
        for entry in entries:
            promoted = conn.execute(
                "SELECT id, document_id, page_start, page_end FROM entry_sources "
                "WHERE entry_id = ? ORDER BY id LIMIT 1",
                (entry["id"],),
            ).fetchone()
            if promoted is None:
                conn.execute("DELETE FROM entries WHERE id = ?", (entry["id"],))
                continue
            doc = conn.execute(
                "SELECT source FROM documents WHERE id = ?", (promoted["document_id"],)
            ).fetchone()
            conn.execute(
                "UPDATE entries SET document_id = ?, source = ?, page_start = ?, page_end = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (promoted["document_id"], doc["source"], promoted["page_start"], promoted["page_end"], entry["id"]),
            )
            conn.execute("DELETE FROM entry_sources WHERE id = ?", (promoted["id"],))
        conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))