"""Tests for ingestion/ingest_ocr.py: tesseract line-level extraction."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytesseract

from ingestion import anchors, ingest_ocr

from test_ingest_native import _build_pdf  # tests dir is on sys.path when discovered


class TestExtractAnchorsOCR(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("tesseract"):
            raise unittest.SkipTest("tesseract not installed")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_pdf(self, page_specs: list[dict], name: str = "doc.pdf") -> Path:
        pdf = self.tmp / name
        pdf.write_bytes(_build_pdf(page_specs))
        return pdf

    def test_extracts_lines_from_rendered_page(self):
        pdf = self.write_pdf(
            [{"lines": [("HELLO WORLD", 20, 150), ("SECOND LINE", 20, 100)]}]
        )
        result = ingest_ocr.extract_anchors(pdf, "doc-1", dpi=200)
        self.assertGreaterEqual(len(result), 1)
        for anchor in result:
            anchors.validate_anchor(anchor)
            self.assertEqual(anchor["source_kind"], "ocr")
            self.assertEqual(anchor["rotation"], 0)
            self.assertIsNone(anchor["cropbox"])
            x0, y0, x1, y1 = anchor["bbox"]
            self.assertGreaterEqual(x0, 0)
            self.assertLessEqual(x1, 200)
        all_text = " ".join(anchor["text"] for anchor in result)
        self.assertIn("HELLO", all_text)

    def test_cropbox_recorded_bboxes_not_shifted(self):
        # Asymmetric crop: raw /CropBox [60 40 140 160] on a 200x200 page.
        # The PNG shows the full mediabox (pdftoppm runs without -cropbox),
        # so bboxes stay in page coordinates: text at raw x=100 lands at 100.
        pdf = self.write_pdf(
            [{"lines": [("HELLO", 100, 120)], "cropbox": [60, 40, 140, 160]}]
        )
        result = ingest_ocr.extract_anchors(pdf, "doc-1", dpi=200)
        self.assertGreaterEqual(len(result), 1)
        self.assertEqual(result[0]["cropbox"], [60.0, 40.0, 140.0, 160.0])
        for anchor in result:
            anchors.validate_anchor(anchor)
            x0, y0, x1, y1 = anchor["bbox"]
            self.assertAlmostEqual(x0, 100.0, delta=5.0)
            self.assertLessEqual(x1, 200)
            self.assertGreaterEqual(y0, 0)
            self.assertLessEqual(y1, 200)
        all_text = " ".join(anchor["text"] for anchor in result)
        self.assertIn("HELLO", all_text)

    def test_pages_filter(self):
        pdf = self.write_pdf(
            [{"lines": [("FIRST PAGE", 20, 100)]}, {"lines": [("SECOND PAGE", 20, 100)]}]
        )
        result = ingest_ocr.extract_anchors(pdf, "doc-1", pages=[2], dpi=200)
        self.assertEqual({anchor["page"] for anchor in result}, {2})
        all_text = " ".join(anchor["text"] for anchor in result)
        self.assertIn("SECOND", all_text)
        self.assertNotIn("FIRST", all_text)

    def test_duplicate_pages_yield_unique_anchor_ids(self):
        pdf = self.write_pdf(
            [{"lines": [("FIRST", 20, 100)]}, {"lines": [("SECOND", 20, 100)]}]
        )
        result = ingest_ocr.extract_anchors(pdf, "doc-1", pages=[1, 1], dpi=200)
        ids = [anchor["anchor_id"] for anchor in result]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual([anchor["page"] for anchor in result], [1] * len(ids))

    def test_pages_returned_sorted_by_page(self):
        pdf = self.write_pdf(
            [{"lines": [("FIRST", 20, 100)]}, {"lines": [("SECOND", 20, 100)]}]
        )
        result = ingest_ocr.extract_anchors(pdf, "doc-1", pages=[2, 1], dpi=200)
        self.assertEqual([anchor["page"] for anchor in result], [1, 2])

    def test_empty_page_list_returns_empty_list(self):
        pdf = self.write_pdf([{"lines": [("FIRST", 20, 100)]}])
        self.assertEqual(ingest_ocr.extract_anchors(pdf, "doc-1", pages=[], dpi=200), [])

    def test_missing_pdf_raises(self):
        with self.assertRaises(FileNotFoundError):
            ingest_ocr.extract_anchors(self.tmp / "nope.pdf", "doc-1")

    def test_out_of_range_page_raises(self):
        pdf = self.write_pdf([{"lines": [("Page", 20, 100)]}])
        with self.assertRaises(ValueError):
            ingest_ocr.extract_anchors(pdf, "doc-1", pages=[0])
        with self.assertRaises(ValueError):
            ingest_ocr.extract_anchors(pdf, "doc-1", pages=[2])


class TestLangPreflight(unittest.TestCase):
    def test_missing_lang_pack_raises_with_available_list(self):
        # Mocked rather than relying on deu being absent, so the test stays
        # meaningful once German tessdata is installed.
        with mock.patch.object(pytesseract, "get_languages", return_value=["eng"]):
            with self.assertRaises(RuntimeError) as ctx:
                ingest_ocr._check_langs("eng+deu")
        self.assertIn("deu", str(ctx.exception))

    def test_installed_lang_passes(self):
        with mock.patch.object(pytesseract, "get_languages", return_value=["eng", "deu"]):
            ingest_ocr._check_langs("eng")
            ingest_ocr._check_langs("eng+deu")


if __name__ == "__main__":
    unittest.main()