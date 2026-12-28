"""Tests for ingestion.run: the whole pipeline, end to end.

The test PDFs are built byte by byte by make_pdf() below, so the suite
needs no PDF library beyond pdfplumber and pypdfium2, and no fixture
files. OCR runs for real through tesseract, so the generated pages use
plain Helvetica text that the eng pack reads reliably.
"""

import contextlib
import io
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ingestion.run import main
from tests.test_ingest_native import _build_pdf

BOX = [0, 0, 612, 792]


def text_page(lines, top=700, step=50):
    """A page spec: each string on one line down the page."""
    return {
        "mediabox": BOX,
        "lines": [(line, 50, top - i * step) for i, line in enumerate(lines)],
    }


def blank_page():
    return {"mediabox": BOX, "lines": []}


def write_pdf(path, page_specs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_build_pdf(page_specs))


class TestRun(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.pdf_dir = self.tmp / "pdfs"
        self.db = self.tmp / "test.db"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_main(self, lang="eng"):
        """Run main() with temp paths, returning (code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(
                [
                    "--pdf-dir", str(self.pdf_dir),
                    "--db", str(self.db),
                    "--lang", lang,
                ]
            )
        return code, out.getvalue(), err.getvalue()

    def query(self, sql, params=()):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def make_corpus(self):
        """Three good PDFs, one per recognised source folder."""
        write_pdf(self.pdf_dir / "WIS" / "chassis.pdf", [
            text_page(["Chassis front axle", "Torque 120 Nm", "Angle 90 deg"]),
            text_page(["Chassis rear axle", "Torque 28-32 Nm"]),
            blank_page(),  # a page with no text at all
        ])
        write_pdf(self.pdf_dir / "SUPPLEMENT" / "ke.pdf", [
            text_page(["KE-Jetronic pressure regulator"]),
            text_page(["Part number A 201 589 00 21 00"]),
        ])
        write_pdf(self.pdf_dir / "Haynes" / "engine.pdf", [
            text_page(["Engine mount bolt"]),
            text_page(["Torque 55 Nm"]),
        ])

    # --- a full run ---

    def test_full_run_stores_every_document_and_page(self):
        self.make_corpus()
        code, out, err = self.run_main()
        self.assertEqual(code, 0, err)
        self.assertNotIn("load error(s)", err)
        self.assertNotIn("failed file(s)", err)

        docs = self.query("SELECT file_path, page_count FROM documents ORDER BY file_path")
        self.assertEqual(docs, [("Haynes/engine.pdf", 2), ("SUPPLEMENT/ke.pdf", 2), ("WIS/chassis.pdf", 3)])

        total_pages = self.query("SELECT count(*) FROM pages")[0][0]
        self.assertEqual(total_pages, 7)

        # Text pages have readable text from one of the two readers.
        sources = self.query("SELECT DISTINCT text_source FROM pages")
        self.assertTrue(all(row[0] in ("ocr", "native") for row in sources))
        with_text = self.query(
            "SELECT count(*) FROM pages p JOIN documents d ON p.document_id = d.id "
            "WHERE d.file_path != 'WIS/chassis.pdf' AND p.text = ''"
        )[0][0]
        self.assertEqual(with_text, 0, "every text page has some text")
        blank = self.query(
            "SELECT count(*) FROM pages p JOIN documents d ON p.document_id = d.id "
            "WHERE d.file_path = 'WIS/chassis.pdf' AND p.page_number = 3 AND p.text = ''"
        )[0][0]
        self.assertEqual(blank, 1, "the blank page is stored with empty text")
        self.assertIn("Done: 3 document(s) stored", out)

    # --- a second run skips everything ---

    def test_second_run_skips_everything(self):
        self.make_corpus()
        code, out, err = self.run_main()
        self.assertEqual(code, 0, err)
        before = self.query("SELECT count(*) FROM documents")[0][0]
        pages_before = self.query("SELECT count(*) FROM pages")[0][0]

        code2, out2, err2 = self.run_main()
        self.assertEqual(code2, 0, err2)
        after = self.query("SELECT count(*) FROM documents")[0][0]
        pages_after = self.query("SELECT count(*) FROM pages")[0][0]
        self.assertEqual((after, pages_after), (before, pages_before))
        self.assertIn("Done: 0 document(s) stored", out2)

    # --- one bad file among good ones ---

    def test_bad_file_among_good_ones_does_not_stop_the_run(self):
        self.make_corpus()
        write_pdf(self.pdf_dir / "WIS" / "broken.pdf", [text_page(["x"])])
        (self.pdf_dir / "WIS" / "broken.pdf").write_bytes(b"this is not a PDF")

        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("broken.pdf", err)

        # The good files were still ingested.
        docs = self.query("SELECT count(*) FROM documents")[0][0]
        self.assertEqual(docs, 3)

    # --- the batch size follows the CPU count ---

    def test_batch_size_scales_with_cpu_count(self):
        import os
        from unittest import mock

        from ingestion.run import _batch_pages

        # Batch size is twice the worker count (count minus 2, at least 1),
        # clamped to 10..44.
        expected = {1: 10, 2: 10, 4: 10, 8: 12, 24: 44}
        for cpus, want in expected.items():
            with mock.patch.object(
                os, "sched_getaffinity", return_value=set(range(cpus)), create=True
            ):
                self.assertEqual(_batch_pages(), want)


if __name__ == "__main__":
    unittest.main()