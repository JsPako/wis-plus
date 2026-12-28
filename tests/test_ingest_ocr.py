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

    def test_parallel_output_matches_serial(self):
        # Six pages through workers=1 and workers=4 must give identical
        # anchors, page order included.
        specs = [{"lines": [("PAGE TEXT LINE", 20, 100), ("ANOTHER LINE", 20, 140)]} for _ in range(6)]
        pdf = self.write_pdf(specs)
        serial = ingest_ocr.extract_anchors(pdf, "doc-1", dpi=200, workers=1)
        parallel = ingest_ocr.extract_anchors(pdf, "doc-1", dpi=200, workers=4)
        self.assertEqual(parallel, serial)
        self.assertGreaterEqual(len(serial), 6)
        self.assertEqual(
            [anchor["page"] for anchor in serial], sorted(anchor["page"] for anchor in serial)
        )

    def test_workers_exceeding_page_count(self):
        pdf = self.write_pdf([{"lines": [("ONLY PAGE", 20, 100)]}] * 2)
        result = ingest_ocr.extract_anchors(pdf, "doc-1", dpi=200, workers=8)
        self.assertEqual({anchor["page"] for anchor in result}, {1, 2})

    def test_default_workers_formula_and_chunking(self):
        import os

        # The worker count follows the CPUs available to the process, read
        # from the affinity mask where the platform has one: count minus 2,
        # at least 1.
        for cpus in (1, 2, 4, 8, 24):
            with mock.patch.object(
                os, "sched_getaffinity", return_value=set(range(cpus)), create=True
            ):
                self.assertEqual(ingest_ocr.default_workers(), max(1, cpus - 2))
        # Without an affinity mask, os.cpu_count() is the fallback.
        with mock.patch.object(os, "sched_getaffinity", side_effect=AttributeError):
            self.assertEqual(
                ingest_ocr.default_workers(), max(1, (os.cpu_count() or 1) - 2)
            )
        self.assertEqual(os.environ.get("OMP_THREAD_LIMIT"), "1")
        # Chunks keep order and cover every page exactly once.
        chunks = ingest_ocr._chunks(list(range(1, 11)), 3)
        self.assertEqual(sum(len(chunk) for chunk in chunks), 10)
        self.assertEqual([page for chunk in chunks for page in chunk], list(range(1, 11)))
        self.assertLessEqual(len(chunks), 3)
        self.assertEqual(ingest_ocr._chunks([7], 4), [[7]])
        self.assertEqual(ingest_ocr._chunks([], 4), [])

    def test_render_pages_long_sides_hint_skips_pdfplumber(self):
        # Worker threads must not re-parse the source PDF: render_pages
        # takes precomputed page long edges keyed by 1-based page number
        # and never opens the file through pdfplumber when they are given.
        from utils import pdf_render

        pdf = self.write_pdf(
            [{"lines": [("HELLO WORLD", 20, 100)]}, {"lines": [("SECOND LINE", 20, 140)]}]
        )
        out_hinted = self.tmp / "hinted"
        with mock.patch("pdfplumber.open", side_effect=AssertionError("pdfplumber opened")):
            hinted = pdf_render.render_pages(
                pdf, out_hinted, pages=[1, 2], dpi=200,
                max_long_side=pdf_render.DEFAULT_MAX_LONG_SIDE,
                long_sides={1: 200.0, 2: 200.0},
            )
        # The pages are well under the cap, so the PNGs match an uncapped
        # render byte for byte.
        out_plain = self.tmp / "plain"
        plain = pdf_render.render_pages(pdf, out_plain, pages=[1, 2], dpi=200)
        self.assertEqual([p.name for p in hinted], [p.name for p in plain])
        for a, b in zip(hinted, plain):
            self.assertEqual(a.read_bytes(), b.read_bytes())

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

    def test_oversized_page_renders_under_cap(self):
        # A 4000x6000pt page renders 16667x25000 px at 300 dpi, over
        # PIL's decompression bomb limit. The cap lowers only this page's
        # dpi, so extraction succeeds and anchors stay valid.
        pdf = self.write_pdf(
            [{"lines": [("HELLO WORLD", 100, 5850)], "mediabox": [0, 0, 4000, 6000]}]
        )
        result = ingest_ocr.extract_anchors(pdf, "doc-1", dpi=300)
        for anchor in result:
            anchors.validate_anchor(anchor)
            x0, y0, x1, y1 = anchor["bbox"]
            self.assertGreaterEqual(x0, 0)
            self.assertLessEqual(x1, 4000)
            self.assertGreaterEqual(y0, 0)
            self.assertLessEqual(y1, 6000)
        self.assertGreaterEqual(len(result), 1)

    def test_rotated_content_line_order_matches_upright_page(self):
        # Content rotated 90/180/270 inside an upright page is rotated
        # back by OSD before OCR, so the joined text comes out in the same
        # reading order as the upright page. Tesseract's OSD detector needs
        # enough varied text to detect orientation reliably, so the page is
        # A4 at 300 dpi with 18 short lines of differing length.
        wordpool = ("the quick brown fox jumps over lazy dog while reading "
                    "technical manuals fuel injection electrical wiring workshops").split()
        lines = []
        y = 680
        for i in range(18):
            words = [wordpool[(i * 3 + j * 5) % len(wordpool)] for j in range(3 + (i % 4))]
            lines.append((" ".join(words), 40, y))
            y -= 30
        specs = [{"lines": list(lines), "mediabox": [0, 0, 595, 842]}]
        specs.extend(
            {"lines": list(lines), "mediabox": [0, 0, 595, 842], "content_rotate": angle}
            for angle in (90, 180, 270)
        )
        pdf = self.write_pdf(specs)
        result = ingest_ocr.extract_anchors(pdf, "doc-1", dpi=300)
        by_page: dict[int, list[str]] = {}
        for anchor in result:
            by_page.setdefault(anchor["page"], []).append(anchor["text"])
        upright = [" ".join(text.split()) for text in by_page.get(1, [])]
        self.assertEqual(len(upright), 18)
        for angle, page_no in zip((90, 180, 270), (2, 3, 4)):
            got = [" ".join(text.split()) for text in by_page.get(page_no, [])]
            self.assertEqual(got, upright, msg=f"content_rotate {angle}")

    def test_blank_page_yields_no_anchors(self):
        # OSD fails on a blank page; the page is OCR'd as-is and yields
        # nothing, with no exception.
        pdf = self.write_pdf([{"lines": []}, {"lines": [("TEXT", 20, 100)]}])
        result = ingest_ocr.extract_anchors(pdf, "doc-1", pages=[1], dpi=200)
        self.assertEqual(result, [])


class TestLangPreflight(unittest.TestCase):
    def test_missing_lang_pack_raises_with_available_list(self):
        # Mocked rather than relying on deu being absent, so the test stays
        # meaningful once German tessdata is installed.
        with mock.patch.object(pytesseract, "get_languages", return_value=["eng"]):
            with self.assertRaises(RuntimeError) as ctx:
                ingest_ocr._check_langs("eng+deu")
        self.assertIn("deu", str(ctx.exception))

    def test_installed_lang_passes(self):
        with mock.patch.object(pytesseract, "get_languages", return_value=["eng", "deu", "osd"]):
            ingest_ocr._check_langs("eng")
            ingest_ocr._check_langs("eng+deu")

    def test_missing_osd_model_raises(self):
        # OSD detection needs osd.traineddata; a missing model must fail
        # loudly even when every language pack is present.
        with mock.patch.object(pytesseract, "get_languages", return_value=["eng"]):
            with self.assertRaises(RuntimeError) as ctx:
                ingest_ocr._check_langs("eng")
        self.assertIn("osd.traineddata", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()