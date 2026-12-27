"""Tests for the database layer: init, insert, amend, delete, rollback."""

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from database import connection
from database.init_db import ensure_db


class TestDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "test.db"
        ensure_db(self.db)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_init_is_idempotent(self):
        ensure_db(self.db)
        ensure_db(self.db)  # second call must be a no-op
        rows = connection.fetch_all("SELECT count(*) AS n FROM entries", db_path=self.db)
        self.assertEqual(rows[0]["n"], 0)

    def test_init_recovers_from_empty_file(self):
        self.db.write_bytes(b"")
        ensure_db(self.db)
        rows = connection.fetch_all("SELECT count(*) AS n FROM entries", db_path=self.db)
        self.assertEqual(rows[0]["n"], 0)

    def test_insert_amend_delete(self):
        entry_id = connection.insert_entry(
            {"source": "WIS", "topic": "chassis", "procedure_type": "removal"}, db_path=self.db
        )
        connection.amend_entry(entry_id, {"notes": "part 123 456"}, db_path=self.db)
        row = connection.fetch_one("SELECT notes FROM entries WHERE id = ?", (entry_id,), db_path=self.db)
        self.assertEqual(row["notes"], "part 123 456")

        connection.delete_entry(entry_id, db_path=self.db)
        row = connection.fetch_one("SELECT id FROM entries WHERE id = ?", (entry_id,), db_path=self.db)
        self.assertIsNone(row)

    def test_rollback_on_exception(self):
        try:
            with connection.transaction(self.db) as conn:
                conn.execute("INSERT INTO entries (source, topic) VALUES ('WIS', 'chassis')")
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        rows = connection.fetch_all("SELECT id FROM entries", db_path=self.db)
        self.assertEqual(len(rows), 0)

    def test_guards_reject_bad_input(self):
        with self.assertRaises(ValueError):
            connection.insert_entry({"topic": "chassis"}, db_path=self.db)
        with self.assertRaises(ValueError):
            connection.insert_entry({"source": "WIS", "topic": "chassis", "bogus": 1}, db_path=self.db)
        with self.assertRaises(ValueError):
            connection.amend_entry(1, {}, db_path=self.db)

    def test_schema_check_constraints(self):
        with self.assertRaises(sqlite3.IntegrityError):
            connection.insert_entry(
                {"source": "WIS", "topic": "chassis", "procedure_type": "bogus"}, db_path=self.db
            )
        with self.assertRaises(sqlite3.IntegrityError):
            connection.insert_entry(
                {"source": "WIS", "topic": "chassis", "page_start": 10, "page_end": 5}, db_path=self.db
            )

    def test_delete_missing_id_is_noop(self):
        connection.delete_entry(999, db_path=self.db)
        self.assertEqual(connection.fetch_one("SELECT count(*) AS n FROM entries", db_path=self.db)["n"], 0)

    def test_amend_returns_rowcount(self):
        entry_id = connection.insert_entry(
            {"source": "WIS", "topic": "chassis"}, db_path=self.db
        )
        self.assertEqual(connection.amend_entry(entry_id, {"notes": "a"}, db_path=self.db), 1)
        self.assertEqual(connection.amend_entry(999, {"notes": "a"}, db_path=self.db), 0)

    def test_updated_at_cannot_be_set_by_caller(self):
        entry_id = connection.insert_entry(
            {"source": "WIS", "topic": "chassis"}, db_path=self.db
        )
        with self.assertRaises(ValueError):
            connection.insert_entry(
                {"source": "WIS", "topic": "chassis", "updated_at": "2020-01-01"}, db_path=self.db
            )
        with self.assertRaises(ValueError):
            connection.amend_entry(entry_id, {"updated_at": "2020-01-01"}, db_path=self.db)

    def test_connect_sets_pragmas(self):
        conn = connection.connect(self.db)
        try:
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], connection.BUSY_TIMEOUT_MS)
        finally:
            conn.close()

    def test_corrupt_file_raises_loudly(self):
        # Garbage bytes where a database should be
        self.db.write_bytes(b"not a sqlite file" * 64)
        with self.assertRaises(sqlite3.DatabaseError):
            ensure_db(self.db)

    def test_truncated_file_raises_loudly(self):
        connection.insert_entry({"source": "WIS", "topic": "chassis"}, db_path=self.db)
        data = self.db.read_bytes()
        self.db.write_bytes(data[: len(data) // 2])
        with self.assertRaises(sqlite3.DatabaseError):
            ensure_db(self.db)


if __name__ == "__main__":
    unittest.main()