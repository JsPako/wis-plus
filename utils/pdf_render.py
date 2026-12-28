"""Render PDF pages to PNG images using pdftoppm (poppler).

Thin wrapper: build the pdftoppm command line for the requested pages,
run it, and return the generated PNG paths sorted by page number.

max_long_side caps the longest rendered edge in pixels: a page that would
render longer than the cap at the requested dpi gets just that page's dpi
lowered (see effective_dpi), so huge full-page scans stay inside PIL's
decompression limits. Pages already under the cap render at the requested dpi.

Requires pdftoppm to be on PATH (poppler-utils).
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional, Sequence

DEFAULT_DPI = 300

# Rendered long edge, in pixels, that ingest_ocr caps huge scans at.
DEFAULT_MAX_LONG_SIDE = 4000


def _contiguous_ranges(pages: Sequence[int]) -> list[tuple[int, int]]:
    """Collapse a page list into (first, last) runs for pdftoppm -f/-l."""
    ranges: list[tuple[int, int]] = []
    for page in sorted(set(pages)):
        if page < 1:
            raise ValueError(f"Page numbers are 1-based, got {page}")
        if ranges and page == ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], page)
        else:
            ranges.append((page, page))
    return ranges


def effective_dpi(long_side_pt: float, dpi: int, max_long_side: Optional[int]) -> int:
    """The dpi that keeps a page's long edge under a pixel cap.

    long_side_pt is the page's long edge in PDF points (rotation applied).
    If the page at the requested dpi would render its long edge longer than
    max_long_side pixels, a floored dpi is returned that keeps the long edge
    at or under the cap; otherwise the requested dpi is returned. A falsy
    max_long_side disables the cap.
    """
    if not max_long_side or long_side_pt <= 0:
        return dpi
    if long_side_pt * dpi <= 72 * max_long_side:
        return dpi
    return int(max_long_side * 72 // long_side_pt)


def render_pages(
    pdf_path: Path | str,
    out_dir: Path | str,
    pages: Optional[Sequence[int]] = None,
    dpi: int = DEFAULT_DPI,
    max_long_side: Optional[int] = None,
    long_sides: Optional[Sequence[float]] = None,
) -> list[Path]:
    """Render pages of a PDF into PNGs in out_dir.

    pdf_path: source PDF.
    out_dir: created if missing; PNGs are written here.
    pages: 1-based page numbers to render. None renders every page,
    an empty list returns [] without running pdftoppm.
    dpi: resolution in dots per inch.
    max_long_side: optional cap on the longest rendered edge in pixels;
    only pages that would exceed the cap at dpi get a lower dpi.
    long_sides: optional precomputed page sizes; long_sides[i] is the long
    edge in points (rotation applied) of page i + 1. Supplying it skips
    opening the PDF to measure page sizes, so callers that already parsed
    the document do not pay for a second full parse.

    Returns only the PNGs produced by this call, sorted by page number,
    named <pdf-stem>-<page>.png (pdftoppm zero-pads the page number
    based on the page count of the PDF). Other files in out_dir are
    left untouched.
    """
    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        raise FileNotFoundError(f"No such PDF: {pdf_path}")
    if shutil.which("pdftoppm") is None:
        raise RuntimeError("pdftoppm not found on PATH (install poppler-utils)")
    if pages is not None and not pages:
        return []

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if max_long_side:
        if long_sides is None:
            # Measure each page's long edge (rotation applied) so oversized
            # pages render at a lower dpi; other pages stay at the dpi.
            import pdfplumber

            with pdfplumber.open(pdf_path) as pdf:
                long_sides = [max(p.width or 0, p.height or 0) for p in pdf.pages]
        by_dpi: dict[int, list[int]] = {}
        for page_no in pages if pages is not None else range(1, len(long_sides) + 1):
            if page_no < 1:
                raise ValueError(f"Page numbers are 1-based, got {page_no}")
            if 1 <= page_no <= len(long_sides):
                eff = effective_dpi(long_sides[page_no - 1], dpi, max_long_side)
            else:
                eff = dpi  # let pdftoppm's own error surface
            by_dpi.setdefault(eff, []).append(page_no)
        ranges = []
        for eff in sorted(by_dpi):
            ranges += [(eff, first, last) for first, last in _contiguous_ranges(by_dpi[eff])]
    elif pages is None:
        ranges = [(dpi, 1, -1)]  # -1 means "to end"
    else:
        ranges = [(dpi, first, last) for first, last in _contiguous_ranges(pages)]

    with tempfile.TemporaryDirectory(dir=out_dir) as staging:
        staging_dir = Path(staging)
        prefix = staging_dir / pdf_path.stem
        for eff, first, last in ranges:
            cmd = ["pdftoppm", "-png", "-r", str(eff), "-f", str(first), "-l", str(last)]
            cmd += [str(pdf_path), str(prefix)]
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode != 0:
                raise RuntimeError(f"pdftoppm failed: {result.stderr.strip()}")

        pngs = _produced_pngs(staging_dir, pdf_path.stem)
        if not pngs:
            raise RuntimeError(f"pdftoppm produced no files for {pdf_path}")
        for png in pngs:
            shutil.move(str(png), out_dir / png.name)

    return [out_dir / png.name for png in pngs]


def _produced_pngs(staging_dir: Path, stem: str) -> list[Path]:
    """PNGs pdftoppm just wrote into staging_dir, sorted by page number.

    Files are listed from the staging directory, not globbed by name, so
    glob characters in the PDF stem cannot corrupt the match.
    """
    pngs = [p for p in staging_dir.iterdir() if p.suffix == ".png"]
    # pdftoppm names files <stem>-<page>.png, page possibly zero-padded.
    return sorted(pngs, key=lambda p: int(p.name[len(stem) + 1 : -len(".png")]))