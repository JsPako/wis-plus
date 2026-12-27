"""Tests for ingestion/ingest_native.py: pdfplumber line-level extraction."""

import shutil
import tempfile
import unittest
from pathlib import Path

from ingestion import anchors, ingest_native


def _build_pdf(page_specs: list[dict]) -> bytes:
    """Assemble a minimal valid PDF with no dependencies.

    Each page spec may set:
        lines:    list of (text, x, y) drawn at raw bottom-origin Td
        mediabox: [x0, y0, x1, y1], default [0 0 200 200]
        rotate:   0, 90, 180 or 270, default 0
        cropbox:  [x0, y0, x1, y1] in raw PDF space, default none
        content_rotate: 0, 90, 180 or 270, default 0; rotates the drawn
        content CCW about the page centre (cm matrix in the content stream),
        simulating scan content placed sideways or upside down in an upright
        page

    Object numbering is fixed: 1 catalog, 2 pages tree, then page objects
    (3..2+n_pages), then content streams, then the Helvetica font object.
    """
    n_pages = len(page_specs)
    font_obj = 3 + 2 * n_pages
    objs: list[bytes] = []

    kids = " ".join(f"{3 + i} 0 R" for i in range(n_pages))
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    for i, spec in enumerate(page_specs):
        mediabox = spec.get("mediabox", [0, 0, 200, 200])
        extras = b""
        if spec.get("rotate"):
            extras += b" /Rotate %d" % spec["rotate"]
        if spec.get("cropbox"):
            extras += b" /CropBox [%d %d %d %d]" % tuple(spec["cropbox"])
        objs.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [%d %d %d %d]%s "
            b"/Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>"
            % (mediabox[0], mediabox[1], mediabox[2], mediabox[3], extras, font_obj, 3 + n_pages + i)
        )
    for spec in page_specs:
        ops = b" ".join(
            b"BT /F1 24 Tf %d %d Td (%s) Tj ET" % (x, y, text.encode()) for text, x, y in spec.get("lines", [])
        )
        rot = spec.get("content_rotate", 0)
        if rot:
            ops = _rotation_matrix(spec.get("mediabox", [0, 0, 200, 200]), rot) + b"\n" + ops + b"\nQ"
        objs.append(b"<< /Length %d >>\nstream\n%b\nendstream" % (len(ops), ops))
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for num, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%b\nendobj\n" % (num, body)
    xref_pos = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1,
        xref_pos,
    )
    return bytes(out)


def _rotation_matrix(mediabox: list[int], degrees: int) -> bytes:
    """PDF cm operator rotating content CCW about the page centre."""
    import math

    x0, y0, x1, y1 = mediabox
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    cos, sin = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    e = cx - cx * cos + cy * sin
    f = cy - cx * sin - cy * cos
    return b"q %.6f %.6f %.6f %.6f %.6f %.6f cm" % (cos, sin, -sin, cos, e, f)


class _NativeTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_pdf(self, page_specs: list[dict], name: str = "doc.pdf") -> Path:
        pdf = self.tmp / name
        pdf.write_bytes(_build_pdf(page_specs))
        return pdf


class TestExtractAnchors(_NativeTestBase):
    def test_extracts_one_anchor_per_line(self):
        pdf = self.write_pdf([{"lines": [("Hello", 20, 150), ("World", 20, 100)]}])
        result = ingest_native.extract_anchors(pdf, "doc-1")
        self.assertEqual([a["text"] for a in result], ["Hello", "World"])
        self.assertEqual([a["anchor_id"] for a in result], ["p1-l1", "p1-l2"])
        for anchor in result:
            anchors.validate_anchor(anchor)
            self.assertEqual(anchor["source_kind"], "native")
            self.assertEqual(anchor["rotation"], 0)
            self.assertIsNone(anchor["cropbox"])
            x0, y0, x1, y1 = anchor["bbox"]
            self.assertGreaterEqual(x0, 0)
            self.assertLessEqual(x1, 200)

    def test_words_on_same_baseline_group_into_one_line(self):
        pdf = self.write_pdf([{"lines": [("torque", 20, 150), ("specs", 130, 150)]}])
        result = ingest_native.extract_anchors(pdf, "doc-1")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["text"], "torque specs")

    def test_pages_filter(self):
        pdf = self.write_pdf([{"lines": [("Page", 20, 100)]}, {"lines": []}, {"lines": [("End", 20, 100)]}])
        result = ingest_native.extract_anchors(pdf, "doc-1", pages=[1, 3])
        self.assertEqual(sorted({a["page"] for a in result}), [1, 3])
        self.assertEqual([a["text"] for a in result], ["Page", "End"])

    def test_duplicate_pages_yield_unique_anchor_ids(self):
        pdf = self.write_pdf([{"lines": [("First", 20, 100)]}, {"lines": [("Second", 20, 100)]}])
        result = ingest_native.extract_anchors(pdf, "doc-1", pages=[1, 1])
        ids = [a["anchor_id"] for a in result]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual([a["page"] for a in result], [1] * len(ids))

    def test_pages_returned_sorted_by_page(self):
        pdf = self.write_pdf([{"lines": [("First", 20, 100)]}, {"lines": [("Second", 20, 100)]}])
        result = ingest_native.extract_anchors(pdf, "doc-1", pages=[2, 1])
        self.assertEqual([a["page"] for a in result], [1, 2])
        self.assertEqual([a["text"] for a in result], ["First", "Second"])

    def test_empty_page_list_returns_empty_list(self):
        pdf = self.write_pdf([{"lines": [("First", 20, 100)]}])
        self.assertEqual(ingest_native.extract_anchors(pdf, "doc-1", pages=[]), [])

    def test_blank_page_yields_no_anchors(self):
        pdf = self.write_pdf([{"lines": [("Page", 20, 100)]}, {"lines": []}])
        result = ingest_native.extract_anchors(pdf, "doc-1")
        self.assertEqual([a["page"] for a in result], [1])

    def test_missing_pdf_raises(self):
        with self.assertRaises(FileNotFoundError):
            ingest_native.extract_anchors(self.tmp / "nope.pdf", "doc-1")

    def test_out_of_range_page_raises(self):
        pdf = self.write_pdf([{"lines": [("Page", 20, 100)]}])
        with self.assertRaises(ValueError):
            ingest_native.extract_anchors(pdf, "doc-1", pages=[0])
        with self.assertRaises(ValueError):
            ingest_native.extract_anchors(pdf, "doc-1", pages=[2])

    def test_cropbox_recorded_bboxes_not_shifted(self):
        # Asymmetric crop: raw /CropBox [60 40 140 160] on a 200x200 page.
        # The PNG shows the full mediabox (pdftoppm runs without -cropbox),
        # so bboxes stay in page coordinates: text at raw x=100 lands at 100.
        pdf = self.write_pdf([{"lines": [("Hello", 100, 120)], "cropbox": [60, 40, 140, 160]}])
        result = ingest_native.extract_anchors(pdf, "doc-1")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["cropbox"], [60.0, 40.0, 140.0, 160.0])
        self.assertAlmostEqual(result[0]["bbox"][0], 100.0, delta=2.0)
        self.assertLessEqual(result[0]["bbox"][2], 200.0)


class TestRotationHandling(_NativeTestBase):
    def test_rotation_180_reverses_word_text(self):
        # Pins a pdfplumber artifact, not intended behaviour: at /Rotate 180
        # and 270, extract_words() sorts characters by position and both
        # rotations mirror the x axis, so word text comes out reversed.
        # No corpus page has a readable text layer at these rotations; when
        # pdfplumber fixes this, update this test and the module docstring.
        pdf = self.write_pdf([{"lines": [("ALPHA", 20, 100)], "rotate": 180}])
        result = ingest_native.extract_anchors(pdf, "doc-1")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["rotation"], 180)
        self.assertEqual(result[0]["text"], "AHPLA")

    def test_rotation_90_records_rotation_and_stays_in_bounds(self):
        # Non-square page: raw 100 wide x 200 tall renders 200 wide x 100 tall.
        pdf = self.write_pdf(
            [{"lines": [("Hello", 20, 100)], "mediabox": [0, 0, 100, 200], "rotate": 90}]
        )
        result = ingest_native.extract_anchors(pdf, "doc-1")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["rotation"], 90)
        x0, y0, x1, y1 = result[0]["bbox"]
        self.assertGreaterEqual(x0, 0)
        self.assertLessEqual(x1, 200)
        self.assertGreaterEqual(y0, 0)
        self.assertLessEqual(y1, 100)


if __name__ == "__main__":
    unittest.main()