"""Create the SQLite database on first run.

Call ensure_db() once at app startup. If the database file does not exist
yet, it is created and the schema in schema.sql is applied. If it already
exists, nothing happens.
"""

import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "wis.db"
SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def ensure_db(db_path: Path = DB_PATH) -> None:
    """Create the database file with the schema if it is not there yet.

    An empty file counts as not there yet and gets the schema applied.
    Raises sqlite3.DatabaseError if an existing file is corrupt or
    truncated, so problems surface here instead of at query time.
    """
    if db_path.exists() and db_path.stat().st_size > 0:
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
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