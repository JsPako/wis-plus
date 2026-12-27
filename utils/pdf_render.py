"""Render PDF pages to PNG images using pdftoppm (poppler).

Thin wrapper: build the pdftoppm command line for the requested pages,
run it, and return the generated PNG paths sorted by page number.

Requires pdftoppm to be on PATH (poppler-utils).
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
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
    pages: 1-based page numbers to render. None renders every page,
    an empty list returns [] without running pdftoppm.
    dpi: resolution in dots per inch.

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

    if pages is None:
        ranges = [(1, -1)]  # -1 means "to end"
    else:
        ranges = _contiguous_ranges(pages)

    with tempfile.TemporaryDirectory(dir=out_dir) as staging:
        staging_dir = Path(staging)
        prefix = staging_dir / pdf_path.stem
        for first, last in ranges:
            cmd = ["pdftoppm", "-png", "-r", str(dpi), "-f", str(first), "-l", str(last)]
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