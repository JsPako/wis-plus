"""Create the SQLite database on first run.

Call ensure_db() once at app startup. If the database file does not exist
yet, it is created and the schema in schema.sql is applied. If it already
exists and has the current schema, nothing happens.

There are no migrations. If the file exists but has an older schema (for
example a wis.db built before the documents/pages tables were added),
ensure_db() raises RuntimeError with rebuild instructions. Rebuilding is
manual: delete the old file and run python database/init_db.py. Nothing
deletes an old database file automatically.
"""

import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "wis.db"
SCHEMA_PATH = Path(__file__).parent / "schema.sql"

# Every table the application expects. Used to detect an old-schema file.
REQUIRED_TABLES = ("documents", "pages", "pages_fts", "entries", "entry_sources", "torque_stages")


def _check_schema_is_current(conn: sqlite3.Connection) -> None:
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    missing = [t for t in REQUIRED_TABLES if t not in names]
    if missing:
        raise RuntimeError(
            f"database schema is outdated (missing table(s): {', '.join(missing)}). "
            "There are no migrations: delete the database file and run "
            "python database/init_db.py to rebuild it."
        )


def ensure_db(db_path: Path = DB_PATH) -> None:
    """Create the database file with the schema if it is not there yet.

    An empty file counts as not there yet and gets the schema applied.
    Raises sqlite3.DatabaseError if an existing file is corrupt or
    truncated, and RuntimeError if it has an outdated schema, so problems
    surface here instead of at query time.
    """
    if db_path.exists() and db_path.stat().st_size > 0:
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
            _check_schema_is_current(conn)
        finally:
            conn.close()
        return

    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(schema)
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    ensure_db()
    print(f"Database ready at {DB_PATH}")