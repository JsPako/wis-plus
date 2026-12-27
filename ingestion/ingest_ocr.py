"""Extract line-level anchors from PDFs via OCR (tesseract).

Slow path for pages without a usable native text layer: renders each
selected page to a PNG with utils.pdf_render, runs tesseract through
pytesseract, and maps word boxes back to PDF points.

Coordinates follow the same contract as ingestion/ingest_native.py:
bbox is [x0, y0, x1, y1] in points, top-left origin, upright-rendered
space. utils.pdf_render renders the full mediabox: pdftoppm runs without
-cropbox, so PNG pixels map to page coordinates. Boxes are scaled to
points and clamped to the rendered page bounds, so they match the
rendered PNG directly. The cropbox field records the page crop in the
top-left convention, or None when the crop equals the mediabox.
Rotation is taken from the PDF page /Rotate value via pdfplumber.

Language handling is deliberately strict: every language pack in the
requested "+"-joined lang string must be installed for tesseract, or a
RuntimeError lists what is available. There is no silent fallback to eng,
so requesting a missing pack (e.g. deu) fails loudly instead of quietly
misreading German documents.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Optional, Sequence

import pdfplumber
import pytesseract
from PIL import Image

from ingestion import anchors
from utils import pdf_render

DEFAULT_LANG = "eng"


def extract_anchors(
    pdf_path: Path | str,
    doc_id: str,
    pages: Optional[Sequence[int]] = None,
    lang: str = DEFAULT_LANG,
    dpi: int = pdf_render.DEFAULT_DPI,
) -> list[dict[str, Any]]:
    """Extract one anchor per visual line from PDF pages via tesseract.

    pdf_path: source PDF. Raises FileNotFoundError if missing.
    doc_id: identifies the document; written into every anchor.
    pages: 1-based page numbers to extract, in any order; duplicates
    are dropped. None means all pages, [] yields no anchors.
    lang: tesseract language string, "+"-joined (eng, deu, eng+deu),
    defaulting to eng. Missing language packs raise RuntimeError.
    Out-of-range page numbers raise ValueError.

    Returns anchor dicts matching the contract in ingestion.anchors,
    ordered by page then line. Each anchor is validated before returning.
    """
    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        raise FileNotFoundError(f"No such PDF: {pdf_path}")
    _check_langs(lang)

    with pdfplumber.open(pdf_path) as pdf:
        n_pages = len(pdf.pages)
        selected = list(range(1, n_pages + 1)) if pages is None else list(pages)
        for page_no in selected:
            if not isinstance(page_no, int) or not 1 <= page_no <= n_pages:
                raise ValueError(f"page {page_no!r} is outside 1..{n_pages}")
        selected = sorted(set(selected))
        if not selected:
            return []

        with tempfile.TemporaryDirectory() as tmp:
            pngs = pdf_render.render_pages(pdf_path, tmp, pages=selected, dpi=dpi)
            out: list[dict[str, Any]] = []
            for png in pngs:
                page_no = int(png.stem.rsplit("-", 1)[1])
                out.extend(_png_anchors(pdf.pages[page_no - 1], png, doc_id, page_no, dpi, lang))
    return out


def _check_langs(lang: str) -> None:
    """Raise RuntimeError unless every requested language pack is installed."""
    available = set(pytesseract.get_languages())
    missing = {part for part in lang.split("+") if part not in available}
    if missing:
        raise RuntimeError(
            f"missing tesseract language pack(s): {', '.join(sorted(missing))}; "
            f"available: {', '.join(sorted(available))}"
        )


def _png_anchors(
    page: Any, png: Path, doc_id: str, page_no: int, dpi: int, lang: str
) -> list[dict[str, Any]]:
    cropbox = anchors.recorded_cropbox(page)
    words = _ocr_lines(png, page.width, page.height, dpi, lang)

    out: list[dict[str, Any]] = []
    for idx, (bbox, text) in enumerate(words, start=1):
        out.append(
            anchors.build_anchor(
                anchor_id=f"p{page_no}-l{idx}",
                doc_id=doc_id,
                page=page_no,
                source_kind="ocr",
                rotation=int(page.rotation),
                cropbox=cropbox,
                bbox=bbox,
                text=text,
            )
        )
    return out


def _ocr_lines(
    png: Path,
    page_width: float,
    page_height: float,
    dpi: int,
    lang: str,
) -> list[tuple[list[float], str]]:
    """Run tesseract on one rendered page and return (bbox, text) lines.

    Pixel boxes are scaled to points and clamped to the rendered page
    bounds. Words are grouped into lines by tesseract's
    (block, par, line) numbering, then lines are sorted
    visually: top to bottom, left to right. Word text is whitespace-
    normalized so each line's text is a single-spaced run of words.
    """
    scale = 72.0 / dpi
    with Image.open(png) as img:
        data = pytesseract.image_to_data(
            img, lang=lang, output_type=pytesseract.Output.DICT
        )

    lines: dict[tuple[int, int, int], list[tuple[float, str]]] = {}
    for i, text in enumerate(data["text"]):
        text = " ".join(text.split())
        if not text:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        box = [
            data["left"][i] * scale,
            data["top"][i] * scale,
            (data["left"][i] + data["width"][i]) * scale,
            (data["top"][i] + data["height"][i]) * scale,
        ]
        box[0] = max(0.0, box[0])
        box[1] = max(0.0, box[1])
        box[2] = min(page_width, box[2])
        box[3] = min(page_height, box[3])
        if box[2] > box[0] and box[3] > box[1]:
            lines.setdefault(key, []).append((box, text))

    out: list[tuple[list[float], str]] = []
    for words in lines.values():
        bbox = [
            min(box[0] for box, _ in words),
            min(box[1] for box, _ in words),
            max(box[2] for box, _ in words),
            max(box[3] for box, _ in words),
        ]
        text = " ".join(word_text for _, word_text in sorted(words, key=lambda wt: wt[0][0]))
        out.append((bbox, text))
    out.sort(key=lambda line: (line[0][1], line[0][0]))
    return out