"""Render PDF pages to PNG images using pdftoppm (poppler).

Thin wrapper: build the pdftoppm command line for the requested pages,
run it, and return the generated PNG paths sorted by page number.

Requires pdftoppm to be on PATH (poppler-utils).
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Optional, Sequence

DEFAULT_DPI = 300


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


def render_pages(
    pdf_path: Path | str,
    out_dir: Path | str,
    pages: Optional[Sequence[int]] = None,
    dpi: int = DEFAULT_DPI,
) -> list[Path]:
    """Render pages of a PDF into PNGs in out_dir.

    pdf_path: source PDF.
    out_dir: created if missing; PNGs are written here.
    pages: 1-based page numbers to render. None renders every page.
    dpi: resolution in dots per inch.

    Returns the generated PNG paths sorted by page number, named
    <pdf-stem>-<page>.png (pdftoppm zero-pads the page number based
    on the page count of the PDF).
    """
    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        raise FileNotFoundError(f"No such PDF: {pdf_path}")
    if shutil.which("pdftoppm") is None:
        raise RuntimeError("pdftoppm not found on PATH (install poppler-utils)")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if pages is None:
        ranges = [(1, -1)]  # -1 means "to end"
    else:
        ranges = _contiguous_ranges(pages)

    for first, last in ranges:
        cmd = ["pdftoppm", "-png", "-r", str(dpi), "-f", str(first), "-l", str(last)]
        cmd += [str(pdf_path), str(out_dir / pdf_path.stem)]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"pdftoppm failed: {result.stderr.strip()}")

    pngs = list(out_dir.glob(f"{pdf_path.stem}-*.png"))
    return sorted(pngs, key=lambda p: int(p.stem.rsplit("-", 1)[1]))