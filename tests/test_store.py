"""Tests for ingestion.store: saving new documents and changed files."""

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from database import connection
from database.init_db import ensure_db
from ingestion.load import Document
from ingestion.store import save_document


def make_doc(rel_path, file_hash, page_count, source="WIS"):
    """A Document as find_documents() would produce it."""
    return Document(
        path=Path("/somewhere") / rel_path,
        rel_path=Path(rel_path),
        file_hash=file_hash,
        source=source,
        page_count=page_count,
    )


def make_page(number, text="body text", text_source="native"):
    """One row in the shape save_document() expects for pages."""
    return {
        "page_number": number,
        "text": text,
        "text_source": text_source,
        "native_text": None,
        "flag_reason": None,
    }


class TestSaveDocument(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "test.db"
        ensure_db(self.db)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pages(self, count, prefix="page"):
        return [make_page(n, text=f"{prefix} {n}") for n in range(1, count + 1)]

    def _stored_pages(self, doc_id):
        return connection.fetch_all(
            "SELECT page_number, text FROM pages WHERE document_id = ? "
            "ORDER BY page_number",
            (doc_id,),
            db_path=self.db,
        )

    # --- new file ---

    def test_new_file_stores_document_and_pages(self):
        doc = make_doc("WIS/chassis.pdf", "hash-a", 3)
        doc_id = save_document(doc, self._pages(3), self.db)

        self.assertIsInstance(doc_id, int)
        row = connection.fetch_one(
            "SELECT * FROM documents WHERE id = ?", (doc_id,), db_path=self.db
        )
        self.assertEqual(row["file_path"], "WIS/chassis.pdf")
        self.assertEqual(row["file_hash"], "hash-a")
        self.assertEqual(row["source"], "WIS")
        self.assertEqual(row["page_count"], 3)

        stored = self._stored_pages(doc_id)
        self.assertEqual([r["page_number"] for r in stored], [1, 2, 3])
        self.assertEqual([r["text"] for r in stored], ["page 1", "page 2", "page 3"])

        # FTS follows the pages through its triggers
        fts = connection.fetch_all(
            "SELECT rowid FROM pages_fts", db_path=self.db
        )
        self.assertEqual(len(fts), 3)

    def test_bad_page_numbers_write_nothing(self):
        doc = make_doc("WIS/chassis.pdf", "hash-a", 3)
        for pages in ([], [make_page(n) for n in (1, 2, 4)],
                      [make_page(n) for n in (0, 1, 2)],
                      [make_page(1), make_page(1), make_page(2)]):
            with self.assertRaises(ValueError):
                save_document(doc, pages, self.db)
        rows = connection.fetch_all("SELECT id FROM documents", db_path=self.db)
        self.assertEqual(rows, [])
        rows = connection.fetch_all("SELECT id FROM pages", db_path=self.db)
        self.assertEqual(rows, [])

    # --- changed file ---

    def test_changed_file_keeps_id_and_replaces_pages(self):
        doc = make_doc("WIS/chassis.pdf", "hash-a", 3)
        doc_id = save_document(doc, self._pages(3), self.db)

        changed = make_doc("WIS/chassis.pdf", "hash-b", 2)
        again = save_document(changed, self._pages(2, prefix="new"), self.db)

        self.assertEqual(again, doc_id)  # same document, new content
        row = connection.fetch_one(
            "SELECT * FROM documents WHERE id = ?", (doc_id,), db_path=self.db
        )
        self.assertEqual(row["file_hash"], "hash-b")
        self.assertEqual(row["page_count"], 2)

        stored = self._stored_pages(doc_id)
        self.assertEqual([r["text"] for r in stored], ["new 1", "new 2"])

        # Only one document row ever exists for this file path
        count = connection.fetch_one(
            "SELECT count(*) AS n FROM documents", db_path=self.db
        )
        self.assertEqual(count["n"], 1)

    def test_fewer_pages_than_before(self):
        doc = make_doc("WIS/chassis.pdf", "hash-a", 5)
        doc_id = save_document(doc, self._pages(5), self.db)

        shrunk = make_doc("WIS/chassis.pdf", "hash-b", 3)
        save_document(shrunk, self._pages(3, prefix="new"), self.db)

        row = connection.fetch_one(
            "SELECT * FROM documents WHERE id = ?", (doc_id,), db_path=self.db
        )
        self.assertEqual(row["page_count"], 3)
        stored = self._stored_pages(doc_id)
        self.assertEqual([r["page_number"] for r in stored], [1, 2, 3])
        self.assertEqual([r["text"] for r in stored], ["new 1", "new 2", "new 3"])

        # The FTS index lost the two deleted pages, not all of them
        count = connection.fetch_one("SELECT count(*) AS n FROM pages_fts", db_path=self.db)
        self.assertEqual(count["n"], 3)

    # --- entries kept and marked ---

    def test_entries_kept_and_marked(self):
        doc = make_doc("WIS/chassis.pdf", "hash-a", 5)
        doc_id = save_document(doc, self._pages(5), self.db)
        other_id = save_document(make_doc("supplement/x.pdf", "h", 1, "supplement"),
                                 self._pages(1), self.db)

        entry_a = connection.insert_entry(
            {"source": "WIS", "topic": "chassis", "document_id": doc_id,
             "page_start": 2, "page_end": 3},
            db_path=self.db,
        )
        entry_b = connection.insert_entry(
            {"source": "supplement", "topic": "gearbox", "document_id": other_id},
            db_path=self.db,
        )
        # entry_b also uses doc_id as a secondary source
        connection.add_entry_source(
            {"entry_id": entry_b, "document_id": doc_id}, db_path=self.db
        )

        changed = make_doc("WIS/chassis.pdf", "hash-b", 2)
        save_document(changed, self._pages(2, prefix="new"), self.db)

        # Both entries survived the re-ingest
        count = connection.fetch_one("SELECT count(*) AS n FROM entries", db_path=self.db)
        self.assertEqual(count["n"], 2)

        row_a = connection.fetch_one(
            "SELECT * FROM entries WHERE id = ?", (entry_a,), db_path=self.db
        )
        self.assertEqual(row_a["needs_review"], 1)
        self.assertEqual(row_a["document_id"], doc_id)
        # Page numbers are left as they are, even past the new page count
        self.assertEqual(row_a["page_start"], 2)
        self.assertEqual(row_a["page_end"], 3)

        row_b = connection.fetch_one(
            "SELECT * FROM entries WHERE id = ?", (entry_b,), db_path=self.db
        )
        self.assertEqual(row_b["needs_review"], 1)  # flagged through entry_sources
        self.assertEqual(row_b["document_id"], other_id)

        # The entry_sources row still points at the kept document
        sources = connection.fetch_all(
            "SELECT document_id FROM entry_sources WHERE entry_id = ?",
            (entry_b,),
            db_path=self.db,
        )
        self.assertEqual([s["document_id"] for s in sources], [doc_id])

    # --- failure part way through ---

    def test_failure_part_way_leaves_old_data_intact(self):
        doc = make_doc("WIS/chassis.pdf", "hash-a", 3)
        doc_id = save_document(doc, self._pages(3), self.db)
        entry_id = connection.insert_entry(
            {"source": "WIS", "topic": "chassis", "document_id": doc_id},
            db_path=self.db,
        )

        # A changed file whose third page fails the text_source CHECK
        # constraint part way through the insert. The transaction must
        # roll back the document update, the page replacement and the
        # entry flag together.
        changed = make_doc("WIS/chassis.pdf", "hash-b", 3)
        bad_pages = self._pages(3, prefix="new")
        bad_pages[2]["text_source"] = "bogus"
        with self.assertRaises(sqlite3.IntegrityError):
            save_document(changed, bad_pages, self.db)

        row = connection.fetch_one(
            "SELECT * FROM documents WHERE id = ?", (doc_id,), db_path=self.db
        )
        self.assertEqual(row["file_hash"], "hash-a")  # old hash kept
        self.assertEqual(row["page_count"], 3)

        stored = self._stored_pages(doc_id)
        self.assertEqual([r["text"] for r in stored], ["page 1", "page 2", "page 3"])

        entry = connection.fetch_one(
            "SELECT * FROM entries WHERE id = ?", (entry_id,), db_path=self.db
        )
        self.assertEqual(entry["needs_review"], 0)  # not flagged, untouched

    def test_failure_on_new_file_leaves_nothing_behind(self):
        bad_pages = self._pages(3)
        bad_pages[1]["text_source"] = "bogus"
        with self.assertRaises(sqlite3.IntegrityError):
            save_document(make_doc("WIS/chassis.pdf", "hash-a", 3), bad_pages, self.db)
        self.assertEqual(connection.fetch_all("SELECT id FROM documents", db_path=self.db), [])
        self.assertEqual(connection.fetch_all("SELECT id FROM pages", db_path=self.db), [])


if __name__ == "__main__":
    unittest.main()