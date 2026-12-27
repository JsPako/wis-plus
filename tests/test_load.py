"""Tests for ingestion/load.py: finding new or changed PDFs."""

import hashlib
import sqlite3
import unittest
from pathlib import Path

from ingestion import load
from ingestion.load import Document, find_documents

SCHEMA = Path(__file__).resolve().parent.parent / "database" / "schema.sql"


def make_pdf(page_count: int) -> bytes:
    """Build a minimal but valid PDF with the given number of pages."""
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}

    def add(num: int, body: bytes) -> None:
        offsets[num] = len(out)
        out.extend(b"%d 0 obj\n" % num)
        out.extend(body)
        out.extend(b"\nendobj\n")

    total = 2 + 2 * page_count
    kids = b" ".join(b"%d 0 R" % (3 + 2 * i) for i in range(page_count))
    add(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    add(2, b"<< /Type /Pages /Kids [" + kids + b"] /Count " + b"%d >>" % page_count)
    for i in range(page_count):
        page_no = 3 + 2 * i
        content_no = page_no + 1
        add(page_no, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents " + b"%d 0 R >>" % content_no)
        stream = b"BT /F1 12 Tf 50 700 Td (page %d) Tj ET" % (i + 1)
        add(content_no, b"<< /Length " + b"%d >>\nstream\n" % len(stream) + stream + b"\nendstream")

    xref_pos = len(out)
    out.extend(b"xref\n0 " + b"%d\n" % (total + 1))
    out.extend(b"0000000000 65535 f \n")
    for num in sorted(offsets):
        out.extend(b"%010d 00000 n \n" % offsets[num])
    out.extend(b"trailer\n<< /Size " + b"%d /Root 1 0 R >>\nstartxref\n%d\n" % (total + 1, xref_pos))
    out.extend(b"%%EOF\n")
    return bytes(out)


def seed_documents(db_path: Path, rows) -> None:
    """Create the schema and insert (file_path, file_hash) rows."""
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA.read_text())
    conn.executemany(
        "INSERT INTO documents (file_path, file_hash, source, page_count) VALUES (?, ?, 'WIS', 1)",
        rows,
    )
    conn.commit()
    conn.close()


class TestDocument(unittest.TestCase):
    def test_fields(self):
        doc = Document(Path("/a/b.pdf"), Path("b.pdf"), "abc", "WIS", 3)
        self.assertEqual(doc.path, Path("/a/b.pdf"))
        self.assertEqual(doc.rel_path, Path("b.pdf"))
        self.assertEqual(doc.file_hash, "abc")
        self.assertEqual(doc.source, "WIS")
        self.assertEqual(doc.page_count, 3)

    def test_frozen(self):
        doc = Document(Path("/a/b.pdf"), Path("b.pdf"), "abc", "WIS", 3)
        with self.assertRaises(Exception):
            doc.source = "Haynes"


class TestFindDocuments(unittest.TestCase):
    def setUp(self):
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.pdf_dir = self.root / "pdfs"
        self.db_path = self.root / "wis.db"

        # A layout with one recognised folder in a different case for
        # each source, one unknown folder, and one loose file.
        self.files = {}
        for rel, pages in [
            ("WIS/chassis.pdf", 2),
            ("supplement/oil.pdf", 1),
            ("HAYNES/engine.pdf", 4),
            ("mystery/other.pdf", 1),
            ("loose.pdf", 1),
        ]:
            path = self.pdf_dir / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(make_pdf(pages))
            self.files[rel] = path

    def tearDown(self):
        self._tmp.cleanup()

    def run_find(self, **kwargs):
        errors = kwargs.pop("errors", [])
        docs = list(find_documents(self.pdf_dir, self.db_path, errors))
        return docs, errors

    def test_missing_db_treats_everything_as_new(self):
        self.assertFalse(self.db_path.exists())
        docs, errors = self.run_find()
        self.assertEqual(len(docs), 3)
        self.assertEqual(len(errors), 2)
        # The database was not created by the scan.
        self.assertFalse(self.db_path.exists())

    def test_fields_are_right(self):
        docs, _ = self.run_find()
        by_rel = {doc.rel_path.as_posix(): doc for doc in docs}
        self.assertEqual(set(by_rel), {"WIS/chassis.pdf", "supplement/oil.pdf", "HAYNES/engine.pdf"})

        doc = by_rel["WIS/chassis.pdf"]
        self.assertEqual(doc.path, self.files["WIS/chassis.pdf"])
        self.assertTrue(doc.path.is_absolute())
        self.assertEqual(doc.file_hash, hashlib.sha256(make_pdf(2)).hexdigest())
        self.assertEqual(doc.source, "WIS")
        self.assertEqual(doc.page_count, 2)

    def test_source_folder_ignores_case(self):
        docs, _ = self.run_find()
        sources = {doc.source for doc in docs}
        self.assertEqual(sources, {"WIS", "supplement", "Haynes"})

    def test_rel_path_is_relative_to_pdf_dir(self):
        docs, _ = self.run_find()
        for doc in docs:
            self.assertFalse(doc.rel_path.is_absolute())
            self.assertEqual(doc.path, self.pdf_dir.resolve() / doc.rel_path)

    def test_stored_hash_skips_unchanged_file(self):
        content = self.files["WIS/chassis.pdf"].read_bytes()
        seed_documents(
            self.db_path,
            [
                ("WIS/chassis.pdf", hashlib.sha256(content).hexdigest()),
                ("supplement/oil.pdf", hashlib.sha256(b"other").hexdigest()),
            ],
        )
        docs, _ = self.run_find()
        rels = {doc.rel_path.as_posix() for doc in docs}
        self.assertEqual(rels, {"supplement/oil.pdf", "HAYNES/engine.pdf"})

    def test_changed_file_is_yielded(self):
        # The stored hash for the WIS file is stale, so it counts as changed.
        seed_documents(self.db_path, [("WIS/chassis.pdf", "stale")])
        docs, _ = self.run_find()
        rels = {doc.rel_path.as_posix() for doc in docs}
        self.assertIn("WIS/chassis.pdf", rels)

    def test_db_without_documents_table_treats_everything_as_new(self):
        self.db_path.write_bytes(b"")
        docs, _ = self.run_find()
        self.assertEqual(len(docs), 3)

    def test_moving_the_pdf_folder_yields_nothing_new(self):
        # Stored rows are keyed by rel_path, so relocating the whole
        # folder must not make any file look new.
        seed_documents(
            self.db_path,
            [
                ("WIS/chassis.pdf", hashlib.sha256(self.files["WIS/chassis.pdf"].read_bytes()).hexdigest()),
                ("supplement/oil.pdf", hashlib.sha256(self.files["supplement/oil.pdf"].read_bytes()).hexdigest()),
                ("HAYNES/engine.pdf", hashlib.sha256(self.files["HAYNES/engine.pdf"].read_bytes()).hexdigest()),
            ],
        )
        moved = self.root / "elsewhere"
        self.pdf_dir.rename(moved)
        self.pdf_dir = moved
        docs, errors = self.run_find()
        # The renamed folder is scanned the same way, nothing is new.
        self.assertEqual(docs, [])
        self.assertEqual(len(errors), 2)

    def test_corrupt_database_raises(self):
        self.db_path.write_bytes(b"this is not a sqlite database")
        with self.assertRaises(sqlite3.DatabaseError):
            list(find_documents(self.pdf_dir, self.db_path))

    def test_unknown_folder_reported_without_stopping_the_walk(self):
        docs, errors = self.run_find(errors=[])
        self.assertEqual(len(docs), 3)
        self.assertEqual(len(errors), 2)
        self.assertTrue(any("mystery" in msg for msg in errors))
        self.assertTrue(any("loose.pdf" in msg for msg in errors))

    def test_errors_argument_is_optional(self):
        docs = list(find_documents(self.pdf_dir, self.db_path))
        self.assertEqual(len(docs), 3)

    def test_missing_pdf_dir_is_reported(self):
        errors = []
        docs = list(find_documents(self.root / "nope", self.db_path, errors))
        self.assertEqual(docs, [])
        self.assertEqual(len(errors), 1)

    def test_empty_pdf_dir(self):
        empty = self.root / "empty"
        empty.mkdir()
        errors = []
        docs = list(find_documents(empty, self.db_path, errors))
        self.assertEqual(docs, [])
        self.assertEqual(errors, [])

    def test_unreadable_file_reported_without_stopping_the_walk(self):
        import os

        if os.geteuid() == 0:
            self.skipTest("root ignores file permissions")
        unreadable = self.pdf_dir / "WIS" / "locked.pdf"
        unreadable.write_bytes(make_pdf(1))
        unreadable.chmod(0)
        try:
            docs, errors = self.run_find(errors=[])
        finally:
            unreadable.chmod(0o644)
        rels = {doc.rel_path.as_posix() for doc in docs}
        self.assertNotIn("WIS/locked.pdf", rels)
        self.assertEqual(len(docs), 3)
        self.assertTrue(any("locked.pdf" in msg for msg in errors))

    def test_corrupt_pdf_reported_without_stopping_the_walk(self):
        junk = self.pdf_dir / "supplement" / "broken.pdf"
        junk.write_bytes(b"this is not a pdf")
        docs, errors = self.run_find(errors=[])
        rels = {doc.rel_path.as_posix() for doc in docs}
        self.assertNotIn("supplement/broken.pdf", rels)
        self.assertEqual(len(docs), 3)
        self.assertTrue(any("broken.pdf" in msg for msg in errors))

    def test_no_database_writes(self):
        seed_documents(self.db_path, [("WIS/chassis.pdf", "stale")])
        before = self.db_path.read_bytes()
        list(find_documents(self.pdf_dir, self.db_path))
        self.assertEqual(self.db_path.read_bytes(), before)

    def test_nested_files_use_the_top_level_folder(self):
        nested = self.pdf_dir / "WIS" / "sub" / "deep.pdf"
        nested.parent.mkdir(parents=True, exist_ok=True)
        nested.write_bytes(make_pdf(2))
        docs, errors = self.run_find(errors=[])
        # Only the two files the layout deliberately breaks are reported.
        self.assertEqual(len(errors), 2)
        self.assertFalse(any("deep.pdf" in msg for msg in errors))
        doc = next(d for d in docs if d.rel_path.as_posix() == "WIS/sub/deep.pdf")
        self.assertEqual(doc.source, "WIS")


if __name__ == "__main__":
    unittest.main()