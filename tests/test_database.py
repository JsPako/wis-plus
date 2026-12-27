"""Tests for the database layer: init, documents, pages, FTS, entries,
entry_sources, torque_stages and document deletion."""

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
        self.doc_counter = 0
        ensure_db(self.db)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _doc(self, source="WIS", path=None):
        """Insert a document and return its id."""
        self.doc_counter += 1
        path = path or f"/pdfs/{source}/doc{self.doc_counter}.pdf"
        return connection.insert_document(
            {"file_path": path, "file_hash": "abc123", "source": source, "page_count": 10},
            db_path=self.db,
        )

    def _entry(self, document_id=None, **extra):
        fields = {"source": "WIS", "topic": "chassis"}
        fields["document_id"] = document_id if document_id is not None else self._doc()
        fields.update(extra)
        return connection.insert_entry(fields, db_path=self.db)

    # --- init ---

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

    def test_init_creates_all_tables(self):
        names = {
            row[0]
            for row in connection.fetch_all(
                "SELECT name FROM sqlite_master WHERE type = 'table'", db_path=self.db
            )
        }
        for table in ("documents", "pages", "pages_fts", "entries", "entry_sources", "torque_stages"):
            self.assertIn(table, names)

    def test_old_schema_file_raises_with_rebuild_hint(self):
        # Simulate a database built before the new tables existed
        old = self.tmp / "old.db"
        conn = sqlite3.connect(old)
        conn.execute("CREATE TABLE entries (id INTEGER PRIMARY KEY, source TEXT)")
        conn.commit()
        conn.close()
        with self.assertRaises(RuntimeError) as ctx:
            ensure_db(old)
        self.assertIn("delete the database file", str(ctx.exception).lower())

    def test_corrupt_file_raises_loudly(self):
        # Garbage bytes where a database should be
        self.db.write_bytes(b"not a sqlite file" * 64)
        with self.assertRaises(sqlite3.DatabaseError):
            ensure_db(self.db)

    def test_truncated_file_raises_loudly(self):
        connection.insert_entry({"source": "WIS", "topic": "chassis", "document_id": self._doc()}, db_path=self.db)
        data = self.db.read_bytes()
        self.db.write_bytes(data[: len(data) // 2])
        with self.assertRaises(sqlite3.DatabaseError):
            ensure_db(self.db)

    # --- documents ---

    def test_insert_document(self):
        doc_id = self._doc(source="Haynes", path="/pdfs/haynes/om.pdf")
        row = connection.fetch_one("SELECT source, page_count FROM documents WHERE id = ?", (doc_id,), db_path=self.db)
        self.assertEqual(row["source"], "Haynes")
        self.assertEqual(row["page_count"], 10)

    def test_document_file_path_is_unique(self):
        self._doc(path="/pdfs/wis/a.pdf")
        with self.assertRaises(sqlite3.IntegrityError):
            self._doc(path="/pdfs/wis/a.pdf")

    def test_document_source_is_checked(self):
        with self.assertRaises(sqlite3.IntegrityError):
            connection.insert_document(
                {"file_path": "/pdfs/x.pdf", "file_hash": "h", "source": "forum", "page_count": 1},
                db_path=self.db,
            )

    def test_document_rejects_unknown_fields(self):
        with self.assertRaises(ValueError):
            connection.insert_document(
                {"file_path": "/pdfs/x.pdf", "file_hash": "h", "source": "WIS", "page_count": 1, "bogus": 1},
                db_path=self.db,
            )

    # --- pages and FTS ---

    def test_page_unique_per_document_page(self):
        doc = self._doc()
        connection.insert_page(
            {"document_id": doc, "page_number": 1, "text": "hello", "text_source": "native"}, db_path=self.db
        )
        with self.assertRaises(sqlite3.IntegrityError):
            connection.insert_page(
                {"document_id": doc, "page_number": 1, "text": "again", "text_source": "native"}, db_path=self.db
            )

    def test_page_text_source_is_checked(self):
        doc = self._doc()
        with self.assertRaises(sqlite3.IntegrityError):
            connection.insert_page(
                {"document_id": doc, "page_number": 1, "text": "x", "text_source": "guess"}, db_path=self.db
            )

    def test_page_requires_document_and_number(self):
        with self.assertRaises(ValueError):
            connection.insert_page({"text": "x", "text_source": "native"}, db_path=self.db)

    def test_fts_stays_in_step_on_replace(self):
        doc = self._doc()
        with connection.transaction(self.db) as conn:
            conn.execute(
                "INSERT INTO pages (document_id, page_number, text, text_source) VALUES (?, 1, 'alternator removal', 'native')",
                (doc,),
            )
            # REPLACE hits the same unique (document, page) row: the old
            # text must leave the index and the new one take its place
            conn.execute(
                "INSERT OR REPLACE INTO pages (document_id, page_number, text, text_source) VALUES (?, 1, 'crankshaft removal', 'native')",
                (doc,),
            )
        rows = connection.fetch_all("SELECT rowid FROM pages_fts WHERE pages_fts MATCH 'alternator'", db_path=self.db)
        self.assertEqual(len(rows), 0)
        rows = connection.fetch_all("SELECT rowid FROM pages_fts WHERE pages_fts MATCH 'crankshaft'", db_path=self.db)
        self.assertEqual(len(rows), 1)
        # The integrity check raises if the index is out of step; no raise means 1
        conn = connection.connect(self.db)
        try:
            conn.execute("INSERT INTO pages_fts(pages_fts) VALUES('integrity-check')")
        finally:
            conn.close()

    def test_fts_tracks_insert_update_delete(self):
        doc = self._doc()
        p1 = connection.insert_page(
            {"document_id": doc, "page_number": 1, "text": "alternator removal", "text_source": "native"},
            db_path=self.db,
        )
        p2 = connection.insert_page(
            {"document_id": doc, "page_number": 2, "text": "gearbox oil change", "text_source": "ocr"},
            db_path=self.db,
        )

        def hits(term):
            rows = connection.fetch_all(
                "SELECT rowid FROM pages_fts WHERE pages_fts MATCH ?", (term,), db_path=self.db
            )
            return {row[0] for row in rows}

        self.assertEqual(hits("alternator"), {p1})
        self.assertEqual(hits("gearbox"), {p2})

        # Update: the old term must disappear, the new one appear
        with connection.transaction(self.db) as conn:
            conn.execute("UPDATE pages SET text = 'crankshaft removal' WHERE id = ?", (p1,))
        self.assertEqual(hits("crankshaft"), {p1})
        self.assertEqual(hits("alternator"), set())

        # Delete: the row must leave the index
        with connection.transaction(self.db) as conn:
            conn.execute("DELETE FROM pages WHERE id = ?", (p2,))
        self.assertEqual(hits("gearbox"), set())
        self.assertEqual(hits("crankshaft"), {p1})

    def test_fts_covers_native_text(self):
        doc = self._doc()
        with connection.transaction(self.db) as conn:
            conn.execute(
                "INSERT INTO pages (document_id, page_number, text, text_source, native_text) "
                "VALUES (?, 1, 'alternator removal', 'native', 'Lambdasonde Diagnose')",
                (doc,),
            )
            conn.execute(
                "INSERT INTO pages (document_id, page_number, text, text_source, native_text) "
                "VALUES (?, 2, 'gearbox oil change', 'ocr', NULL)",
                (doc,),
            )
        rows = connection.fetch_all("SELECT id FROM pages ORDER BY page_number", db_path=self.db)
        p1, p2 = rows[0]["id"], rows[1]["id"]

        def hits(term):
            return [
                row[0]
                for row in connection.fetch_all(
                    "SELECT rowid FROM pages_fts WHERE pages_fts MATCH ?", (term,), db_path=self.db
                )
            ]

        # A term that lives only in native_text finds that page, exactly once
        self.assertEqual(hits("Lambdasonde"), [p1])
        # The main-text term still works next to it
        self.assertEqual(hits("alternator"), [p1])
        self.assertEqual(hits("gearbox"), [p2])

        # Replace: the old text and native_text must both leave the index
        with connection.transaction(self.db) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO pages (document_id, page_number, text, text_source, native_text) "
                "VALUES (?, 1, 'crankshaft removal', 'native', 'Kurbelwelle')",
                (doc,),
            )
        self.assertEqual(hits("alternator"), [])
        self.assertEqual(hits("Lambdasonde"), [])
        # REPLACE assigns the row a new rowid, so re-read it
        p1 = connection.fetch_one("SELECT id FROM pages WHERE document_id = ?", (doc,), db_path=self.db)["id"]
        self.assertEqual(hits("Kurbelwelle"), [p1])

        # Delete, including the page whose native_text was NULL: the row must
        # leave the index or integrity-check raises
        with connection.transaction(self.db) as conn:
            conn.execute("DELETE FROM pages WHERE id = ?", (p1,))
            conn.execute("DELETE FROM pages WHERE id = ?", (p2,))
        self.assertEqual(hits("crankshaft"), [])
        self.assertEqual(hits("Kurbelwelle"), [])
        self.assertEqual(hits("gearbox"), [])
        conn = connection.connect(self.db)
        try:
            conn.execute("INSERT INTO pages_fts(pages_fts) VALUES('integrity-check')")
        finally:
            conn.close()

    # --- entries ---

    def test_insert_amend_delete(self):
        entry_id = self._entry(procedure_type="removal")
        connection.amend_entry(entry_id, {"notes": "part 123 456"}, db_path=self.db)
        row = connection.fetch_one("SELECT notes FROM entries WHERE id = ?", (entry_id,), db_path=self.db)
        self.assertEqual(row["notes"], "part 123 456")

        connection.delete_entry(entry_id, db_path=self.db)
        row = connection.fetch_one("SELECT id FROM entries WHERE id = ?", (entry_id,), db_path=self.db)
        self.assertIsNone(row)

    def test_entry_new_fields_and_defaults(self):
        entry_id = self._entry(page_label="12a", label_inferred=1, needs_review=1, defers_to_dealer=1)
        row = connection.fetch_one(
            "SELECT page_label, label_inferred, needs_review, defers_to_dealer FROM entries WHERE id = ?",
            (entry_id,),
            db_path=self.db,
        )
        self.assertEqual(row["page_label"], "12a")
        self.assertEqual((row["label_inferred"], row["needs_review"], row["defers_to_dealer"]), (1, 1, 1))

        other = self._entry()
        row = connection.fetch_one(
            "SELECT label_inferred, needs_review, defers_to_dealer FROM entries WHERE id = ?", (other,), db_path=self.db
        )
        self.assertEqual((row["label_inferred"], row["needs_review"], row["defers_to_dealer"]), (0, 0, 0))

    def test_entry_requires_document_id(self):
        with self.assertRaises(ValueError):
            connection.insert_entry({"source": "WIS", "topic": "chassis"}, db_path=self.db)

    def test_torque_columns_are_gone_from_entries(self):
        # torque_nm and torque_angle_deg were replaced by torque_stages
        with self.assertRaises(ValueError):
            connection.insert_entry(
                {"source": "WIS", "topic": "chassis", "document_id": self._doc(), "torque_nm": 90.0},
                db_path=self.db,
            )

    def test_rollback_on_exception(self):
        doc = self._doc()
        try:
            with connection.transaction(self.db) as conn:
                conn.execute(
                    "INSERT INTO entries (source, topic, document_id) VALUES ('WIS', 'chassis', ?)", (doc,)
                )
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        rows = connection.fetch_all("SELECT id FROM entries", db_path=self.db)
        self.assertEqual(len(rows), 0)

    def test_guards_reject_bad_input(self):
        with self.assertRaises(ValueError):
            connection.insert_entry({"topic": "chassis", "document_id": 1}, db_path=self.db)
        with self.assertRaises(ValueError):
            connection.insert_entry(
                {"source": "WIS", "topic": "chassis", "document_id": 1, "bogus": 1}, db_path=self.db
            )
        with self.assertRaises(ValueError):
            connection.amend_entry(1, {}, db_path=self.db)

    def test_schema_check_constraints(self):
        with self.assertRaises(sqlite3.IntegrityError):
            connection.insert_entry(
                {"source": "WIS", "topic": "chassis", "document_id": self._doc(), "procedure_type": "bogus"},
                db_path=self.db,
            )
        with self.assertRaises(sqlite3.IntegrityError):
            connection.insert_entry(
                {"source": "WIS", "topic": "chassis", "document_id": self._doc(), "page_start": 10, "page_end": 5},
                db_path=self.db,
            )

    def test_delete_missing_id_is_noop(self):
        connection.delete_entry(999, db_path=self.db)
        connection.delete_document(999, db_path=self.db)
        self.assertEqual(connection.fetch_one("SELECT count(*) AS n FROM entries", db_path=self.db)["n"], 0)

    def test_amend_returns_rowcount(self):
        entry_id = self._entry()
        self.assertEqual(connection.amend_entry(entry_id, {"notes": "a"}, db_path=self.db), 1)
        self.assertEqual(connection.amend_entry(999, {"notes": "a"}, db_path=self.db), 0)

    def test_updated_at_cannot_be_set_by_caller(self):
        with self.assertRaises(ValueError):
            connection.insert_entry(
                {"source": "WIS", "topic": "chassis", "document_id": self._doc(), "updated_at": "2020-01-01"},
                db_path=self.db,
            )
        with self.assertRaises(ValueError):
            connection.amend_entry(self._entry(), {"updated_at": "2020-01-01"}, db_path=self.db)

    def test_connect_sets_pragmas(self):
        conn = connection.connect(self.db)
        try:
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA recursive_triggers").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], connection.BUSY_TIMEOUT_MS)
        finally:
            conn.close()

    # --- entry_sources ---

    def test_add_entry_source_records_other_document(self):
        doc_a = self._doc(path="/pdfs/wis/a.pdf")
        doc_b = self._doc(source="Haynes", path="/pdfs/haynes/b.pdf")
        entry_id = self._entry(document_id=doc_a)
        connection.add_entry_source(
            {"entry_id": entry_id, "document_id": doc_b, "page_start": 3, "page_end": 8}, db_path=self.db
        )
        rows = connection.fetch_all(
            "SELECT document_id FROM entry_sources WHERE entry_id = ?", (entry_id,), db_path=self.db
        )
        self.assertEqual([row["document_id"] for row in rows], [doc_b])

    def test_entry_sources_reject_same_document(self):
        doc = self._doc()
        entry_id = self._entry(document_id=doc)
        with self.assertRaises(ValueError):
            connection.add_entry_source({"entry_id": entry_id, "document_id": doc}, db_path=self.db)

    def test_entry_sources_reject_missing_entry(self):
        doc = self._doc()
        with self.assertRaises(ValueError):
            connection.add_entry_source({"entry_id": 999, "document_id": doc}, db_path=self.db)

    def test_entry_sources_reject_duplicate(self):
        doc_a = self._doc(path="/pdfs/wis/a.pdf")
        doc_b = self._doc(source="Haynes", path="/pdfs/haynes/b.pdf")
        entry_id = self._entry(document_id=doc_a)
        connection.add_entry_source(
            {"entry_id": entry_id, "document_id": doc_b, "page_start": 1, "page_end": 2}, db_path=self.db
        )
        with self.assertRaises(sqlite3.IntegrityError):
            connection.add_entry_source(
                {"entry_id": entry_id, "document_id": doc_b, "page_start": 1, "page_end": 2}, db_path=self.db
            )

    def test_delete_entry_removes_its_sources_and_stages(self):
        doc_a = self._doc(path="/pdfs/wis/a.pdf")
        doc_b = self._doc(source="Haynes", path="/pdfs/haynes/b.pdf")
        entry_id = self._entry(document_id=doc_a)
        connection.add_entry_source(
            {"entry_id": entry_id, "document_id": doc_b, "page_start": 1, "page_end": 2}, db_path=self.db
        )
        connection.add_torque_stage({"entry_id": entry_id, "component": "sump bolt", "stage_no": 1, "nm": 25.0}, db_path=self.db)
        connection.delete_entry(entry_id, db_path=self.db)
        self.assertEqual(connection.fetch_one("SELECT count(*) AS n FROM entry_sources", db_path=self.db)["n"], 0)
        self.assertEqual(connection.fetch_one("SELECT count(*) AS n FROM torque_stages", db_path=self.db)["n"], 0)

    # --- torque_stages ---

    def test_torque_stage_component_uniqueness(self):
        entry_id = self._entry()
        connection.add_torque_stage({"entry_id": entry_id, "stage_no": 1, "nm": 10.0}, db_path=self.db)
        # Same component ("" default) and stage: rejected
        with self.assertRaises(sqlite3.IntegrityError):
            connection.add_torque_stage({"entry_id": entry_id, "stage_no": 1, "nm": 20.0}, db_path=self.db)
        # A different component with the same stage number is fine
        connection.add_torque_stage(
            {"entry_id": entry_id, "component": "drain plug", "stage_no": 1, "nm": 30.0}, db_path=self.db
        )
        rows = connection.fetch_all(
            "SELECT component FROM torque_stages WHERE entry_id = ? ORDER BY component", (entry_id,), db_path=self.db
        )
        self.assertEqual([row["component"] for row in rows], ["", "drain plug"])

    def test_torque_stage_limits(self):
        entry_id = self._entry()
        # Limits from data/torque_limits.json: nm 1.0..500.0, angle 0..720, max 6 stages
        bad = [
            {"entry_id": entry_id, "component": "a", "stage_no": 1, "nm": 0.5},        # below nm_min
            {"entry_id": entry_id, "component": "b", "stage_no": 1, "nm": 600.0},     # above nm_max
            {"entry_id": entry_id, "component": "c", "stage_no": 1, "angle_deg": 800},  # above angle max
            {"entry_id": entry_id, "component": "d", "stage_no": 1, "angle_deg": -1},  # below angle min
            {"entry_id": entry_id, "component": "e", "stage_no": 7, "nm": 10.0},      # above max_stages
            {"entry_id": entry_id, "component": "f", "stage_no": 1},                  # neither torque nor angle
        ]
        for fields in bad:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.add_torque_stage(fields, db_path=self.db)

    def test_torque_stage_accepts_nm_and_or_angle(self):
        entry_id = self._entry()
        connection.add_torque_stage({"entry_id": entry_id, "component": "a", "stage_no": 1, "nm": 90.0}, db_path=self.db)
        connection.add_torque_stage(
            {"entry_id": entry_id, "component": "b", "stage_no": 1, "angle_deg": 60}, db_path=self.db
        )
        connection.add_torque_stage(
            {"entry_id": entry_id, "component": "c", "stage_no": 2, "nm": 90.0, "angle_deg": 60}, db_path=self.db
        )
        self.assertEqual(connection.fetch_one("SELECT count(*) AS n FROM torque_stages", db_path=self.db)["n"], 3)

    # --- delete_document ---

    def test_delete_document_promotes_entry_with_another_source(self):
        doc_a = self._doc(source="WIS", path="/pdfs/wis/a.pdf")
        doc_b = self._doc(source="Haynes", path="/pdfs/haynes/b.pdf")
        entry_id = self._entry(document_id=doc_a)
        connection.add_entry_source(
            {"entry_id": entry_id, "document_id": doc_b, "page_start": 12, "page_end": 15}, db_path=self.db
        )
        connection.add_torque_stage({"entry_id": entry_id, "component": "mount", "stage_no": 1, "nm": 25.0}, db_path=self.db)

        connection.delete_document(doc_a, db_path=self.db)

        row = connection.fetch_one("SELECT document_id, source, page_start, page_end FROM entries WHERE id = ?", (entry_id,), db_path=self.db)
        self.assertIsNotNone(row)
        self.assertEqual(row["document_id"], doc_b)
        self.assertEqual(row["source"], "Haynes")
        self.assertEqual((row["page_start"], row["page_end"]), (12, 15))
        # The promoted row is gone, no orphan rows anywhere
        self.assertEqual(connection.fetch_one("SELECT count(*) AS n FROM entry_sources", db_path=self.db)["n"], 0)
        self.assertEqual(connection.fetch_one("SELECT count(*) AS n FROM documents WHERE id = ?", (doc_a,), db_path=self.db)["n"], 0)
        self.assertEqual(connection.fetch_one("SELECT count(*) AS n FROM pages", db_path=self.db)["n"], 0)

    def test_delete_document_keeps_remaining_sources(self):
        doc_a = self._doc(source="WIS", path="/pdfs/wis/a.pdf")
        doc_b = self._doc(source="Haynes", path="/pdfs/haynes/b.pdf")
        doc_c = self._doc(source="supplement", path="/pdfs/sup/c.pdf")
        entry_id = self._entry(document_id=doc_a)
        connection.add_entry_source({"entry_id": entry_id, "document_id": doc_b, "page_start": 1, "page_end": 2}, db_path=self.db)
        connection.add_entry_source({"entry_id": entry_id, "document_id": doc_c, "page_start": 5, "page_end": 6}, db_path=self.db)

        connection.delete_document(doc_a, db_path=self.db)

        row = connection.fetch_one("SELECT document_id FROM entries WHERE id = ?", (entry_id,), db_path=self.db)
        self.assertEqual(row["document_id"], doc_b)  # earliest row promoted
        rows = connection.fetch_all("SELECT document_id FROM entry_sources WHERE entry_id = ?", (entry_id,), db_path=self.db)
        self.assertEqual([row["document_id"] for row in rows], [doc_c])  # the rest stay

    def test_delete_document_without_other_source_deletes_entry_cleanly(self):
        doc = self._doc()
        entry_id = self._entry(document_id=doc)
        connection.insert_page(
            {"document_id": doc, "page_number": 1, "text": "alternator", "text_source": "native"}, db_path=self.db
        )
        connection.add_torque_stage({"entry_id": entry_id, "component": "", "stage_no": 1, "nm": 10.0}, db_path=self.db)

        connection.delete_document(doc, db_path=self.db)

        for table in ("entries", "torque_stages", "entry_sources", "pages", "documents"):
            self.assertEqual(connection.fetch_one(f"SELECT count(*) AS n FROM {table}", db_path=self.db)["n"], 0, table)
        # FTS is empty too
        rows = connection.fetch_all("SELECT rowid FROM pages_fts WHERE pages_fts MATCH 'alternator'", db_path=self.db)
        self.assertEqual(len(rows), 0)

    def test_delete_secondary_document_leaves_entry_unchanged(self):
        doc_primary = self._doc(source="WIS", path="/pdfs/wis/a.pdf")
        doc_secondary = self._doc(source="Haynes", path="/pdfs/haynes/b.pdf")
        entry_id = self._entry(document_id=doc_primary)
        connection.add_entry_source(
            {"entry_id": entry_id, "document_id": doc_secondary, "page_start": 3, "page_end": 4}, db_path=self.db
        )
        before = dict(connection.fetch_one("SELECT * FROM entries WHERE id = ?", (entry_id,), db_path=self.db))

        connection.delete_document(doc_secondary, db_path=self.db)

        after = dict(connection.fetch_one("SELECT * FROM entries WHERE id = ?", (entry_id,), db_path=self.db))
        before.pop("updated_at")
        after.pop("updated_at")
        self.assertEqual(before, after)
        self.assertEqual(connection.fetch_one("SELECT count(*) AS n FROM entry_sources", db_path=self.db)["n"], 0)

    def test_delete_promoted_document_next_removes_entry_cleanly(self):
        # An entry in document A has two page ranges in document B.
        # Deleting A promotes the entry onto B and leaves one B row.
        # Deleting B must then remove that row and the entry, not try
        # to promote a row that points at the document being deleted.
        doc_a = self._doc(source="WIS", path="/pdfs/wis/a.pdf")
        doc_b = self._doc(source="Haynes", path="/pdfs/haynes/b.pdf")
        entry_id = self._entry(document_id=doc_a)
        connection.add_entry_source({"entry_id": entry_id, "document_id": doc_b, "page_start": 1, "page_end": 2}, db_path=self.db)
        connection.add_entry_source({"entry_id": entry_id, "document_id": doc_b, "page_start": 20, "page_end": 25}, db_path=self.db)

        connection.delete_document(doc_a, db_path=self.db)
        row = connection.fetch_one("SELECT document_id FROM entries WHERE id = ?", (entry_id,), db_path=self.db)
        self.assertEqual(row["document_id"], doc_b)

        connection.delete_document(doc_b, db_path=self.db)
        self.assertIsNone(connection.fetch_one("SELECT id FROM entries WHERE id = ?", (entry_id,), db_path=self.db))
        for table in ("entries", "entry_sources", "torque_stages", "pages", "documents"):
            self.assertEqual(connection.fetch_one(f"SELECT count(*) AS n FROM {table}", db_path=self.db)["n"], 0, table)

    def test_raw_delete_of_referenced_document_fails(self):
        # A direct SQL delete must not leave an entry without its document
        doc = self._doc()
        self._entry(document_id=doc)
        with self.assertRaises(sqlite3.IntegrityError):
            with connection.transaction(self.db) as conn:
                conn.execute("DELETE FROM documents WHERE id = ?", (doc,))

    def test_raw_delete_of_unreferenced_document_still_works(self):
        # Deleting a document with no entries only needs the helper-free
        # cascades, which foreign keys handle
        doc = self._doc()
        with connection.transaction(self.db) as conn:
            conn.execute("DELETE FROM documents WHERE id = ?", (doc,))
        self.assertEqual(connection.fetch_one("SELECT count(*) AS n FROM documents", db_path=self.db)["n"], 0)

    # --- re-ingest flow ---

    def test_reingest_keeps_entries_with_other_sources(self):
        # The documented flow for a changed file: replace pages in place,
        # re-point entries and flag them for review. Entries are never
        # deleted here, so a procedure with another source survives.
        doc_old = self._doc(path="/pdfs/wis/a.pdf")
        doc_other = self._doc(source="Haynes", path="/pdfs/haynes/b.pdf")
        entry_id = self._entry(document_id=doc_old)
        connection.add_entry_source(
            {"entry_id": entry_id, "document_id": doc_other, "page_start": 1, "page_end": 2}, db_path=self.db
        )
        for n in (1, 2, 3):
            connection.insert_page(
                {"document_id": doc_old, "page_number": n, "text": f"old text {n}", "text_source": "native"},
                db_path=self.db,
            )

        with connection.transaction(self.db) as conn:
            conn.execute("DELETE FROM pages WHERE document_id = ?", (doc_old,))
            for n in (1, 2):
                conn.execute(
                    "INSERT INTO pages (document_id, page_number, text, text_source) VALUES (?, ?, ?, 'native')",
                    (doc_old, n, f"new text {n}"),
                )
            conn.execute("UPDATE entries SET page_start = 1, page_end = 2, needs_review = 1 WHERE document_id = ?", (doc_old,))

        self.assertEqual(connection.fetch_one("SELECT count(*) AS n FROM pages WHERE document_id = ?", (doc_old,), db_path=self.db)["n"], 2)
        row = connection.fetch_one("SELECT needs_review, page_start, page_end FROM entries WHERE id = ?", (entry_id,), db_path=self.db)
        self.assertEqual((row["needs_review"], row["page_start"], row["page_end"]), (1, 1, 2))
        # The FTS index followed the page replacement
        rows = connection.fetch_all("SELECT rowid FROM pages_fts WHERE pages_fts MATCH 'old'", db_path=self.db)
        self.assertEqual(len(rows), 0)
        rows = connection.fetch_all("SELECT rowid FROM pages_fts WHERE pages_fts MATCH 'new'", db_path=self.db)
        self.assertEqual(len(rows), 2)


if __name__ == "__main__":
    unittest.main()