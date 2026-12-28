"""Tests for utils/pdf_render.py: pdftoppm PNG rendering."""

import shutil
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from utils import pdf_render
from test_ingest_native import _build_pdf as _build_pdf_from_specs


def _build_pdf(n_pages: int) -> bytes:
    """Assemble a minimal valid PDF with n_pages text pages, no dependencies.

    Object numbering is fixed: 1 catalog, 2 pages tree, 3.. page objects,
    then content streams, then the Helvetica font object.
    """
    font_obj = 3 + 2 * n_pages
    objs: list[bytes] = []

    kids = " ".join(f"{3 + i} 0 R" for i in range(n_pages))
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    for i in range(n_pages):
        content_obj = 3 + n_pages + i
        objs.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
            b"/Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>"
            % (font_obj, content_obj)
        )
    for i in range(n_pages):
        stream = b"BT /F1 24 Tf 20 100 Td (Page %d) Tj ET" % (i + 1)
        objs.append(b"<< /Length %d >>\nstream\n%b\nendstream" % (len(stream), stream))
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


def _png_size(path: Path) -> tuple[int, int]:
    """Read width and height from a PNG IHDR header."""
    data = path.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n"), f"not a PNG: {path}"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


@unittest.skipUnless(shutil.which("pdftoppm"), "pdftoppm not installed")
class TestPdfRender(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.pdf = self.tmp / "doc.pdf"
        self.pdf.write_bytes(_build_pdf(3))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_render_all_pages(self):
        pngs = pdf_render.render_pages(self.pdf, self.tmp / "out")
        self.assertEqual([p.name for p in pngs], ["doc-1.png", "doc-2.png", "doc-3.png"])

    def test_render_selected_pages(self):
        pngs = pdf_render.render_pages(self.pdf, self.tmp / "out", pages=[1, 3], dpi=72)
        self.assertEqual([p.name for p in pngs], ["doc-1.png", "doc-3.png"])

    def test_duplicate_pages_rendered_once(self):
        pngs = pdf_render.render_pages(self.pdf, self.tmp / "out", pages=[2, 2], dpi=72)
        self.assertEqual([p.name for p in pngs], ["doc-2.png"])

    def test_dpi_controls_pixel_size(self):
        # Page is 200x200pt = 200/72 inch, so pixel size scales with dpi.
        low = pdf_render.render_pages(self.pdf, self.tmp / "low", pages=[1], dpi=72)[0]
        high = pdf_render.render_pages(self.pdf, self.tmp / "high", pages=[1], dpi=144)[0]
        self.assertEqual(_png_size(low), (200, 200))
        self.assertEqual(_png_size(high), (400, 400))

    def test_max_long_side_cap_lowers_dpi_for_oversized_page(self):
        # A 4000x6000pt page renders 16667x25000 px at 300 dpi, far over
        # PIL's decompression limit. With the cap, only this page's dpi
        # drops and its long edge lands at the cap.
        pdf = self.tmp / "big.pdf"
        pdf.write_bytes(_build_pdf_from_specs([{"lines": [], "mediabox": [0, 0, 4000, 6000]}]))
        png = pdf_render.render_pages(
            pdf, self.tmp / "out", pages=[1], dpi=300,
            max_long_side=pdf_render.DEFAULT_MAX_LONG_SIDE,
            long_sides={1: 6000.0},
        )[0]
        width, height = _png_size(png)
        self.assertLessEqual(max(width, height), 4000)
        # 6000pt long edge at the floored cap dpi (~48) is ~4000 px.
        self.assertGreaterEqual(max(width, height), 3900)

    def test_cap_leaves_normal_pages_at_requested_dpi(self):
        png = pdf_render.render_pages(
            self.pdf, self.tmp / "out", pages=[1], dpi=300,
            max_long_side=pdf_render.DEFAULT_MAX_LONG_SIDE,
            long_sides={1: 200.0},
        )[0]
        width, height = _png_size(png)
        # A 200x200pt page at 300 dpi is ~833 px, well under the cap.
        self.assertLessEqual(max(width, height), 900)

    def test_cap_without_long_sides_raises(self):
        # The cap needs the caller's page sizes; measuring is the
        # caller's job, once on its main thread.
        with self.assertRaises(ValueError):
            pdf_render.render_pages(
                self.pdf, self.tmp / "out", pages=[1], dpi=300,
                max_long_side=pdf_render.DEFAULT_MAX_LONG_SIDE,
            )

    def test_bracket_in_stem_pages_all(self):
        # Brackets in the PDF name must not be treated as glob magic.
        pdf = self.tmp / "manual [W201].pdf"
        pdf.write_bytes(_build_pdf(3))
        pngs = pdf_render.render_pages(pdf, self.tmp / "out")
        self.assertEqual(
            [p.name for p in pngs],
            ["manual [W201]-1.png", "manual [W201]-2.png", "manual [W201]-3.png"],
        )

    def test_bracket_in_stem_selected_pages(self):
        pdf = self.tmp / "manual [W201].pdf"
        pdf.write_bytes(_build_pdf(3))
        pngs = pdf_render.render_pages(pdf, self.tmp / "out", pages=[1, 3], dpi=72)
        self.assertEqual([p.name for p in pngs], ["manual [W201]-1.png", "manual [W201]-3.png"])

    def test_stale_pngs_from_earlier_renders_excluded(self):
        # A full render leaves doc-1..3.png in out; a pages=[2] render must
        # return only doc-2.png, not every matching file in out_dir.
        pdf_render.render_pages(self.pdf, self.tmp / "out")
        pngs = pdf_render.render_pages(self.pdf, self.tmp / "out", pages=[2], dpi=72)
        self.assertEqual([p.name for p in pngs], ["doc-2.png"])

    def test_other_pdf_with_shared_prefix_excluded(self):
        # "doc-appendix.pdf" renders to doc-appendix-1.png, which matches the
        # old glob pattern "doc-*.png" and used to leak into the result.
        appendix = self.tmp / "doc-appendix.pdf"
        appendix.write_bytes(_build_pdf(2))
        pdf_render.render_pages(appendix, self.tmp / "out", dpi=72)
        pngs = pdf_render.render_pages(self.pdf, self.tmp / "out", pages=[1], dpi=72)
        self.assertEqual([p.name for p in pngs], ["doc-1.png"])

    def test_empty_page_list_returns_empty_list(self):
        # pages=[] means no pages requested; must return [] without error.
        self.assertEqual(pdf_render.render_pages(self.pdf, self.tmp / "out", pages=[]), [])

    def test_missing_pdf_raises(self):
        with self.assertRaises(FileNotFoundError):
            pdf_render.render_pages(self.tmp / "nope.pdf", self.tmp / "out")

    def test_invalid_page_number_raises(self):
        with self.assertRaises(ValueError):
            pdf_render.render_pages(self.pdf, self.tmp / "out", pages=[0])

    def test_page_beyond_end_raises(self):
        with self.assertRaises(RuntimeError):
            pdf_render.render_pages(self.pdf, self.tmp / "out", pages=[99])

    def test_missing_pdftoppm_raises(self):
        with mock.patch.object(pdf_render.shutil, "which", return_value=None):
            with self.assertRaises(RuntimeError):
                pdf_render.render_pages(self.pdf, self.tmp / "out")


if __name__ == "__main__":
    unittest.main()