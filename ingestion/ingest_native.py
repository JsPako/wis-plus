"""Extract line-level anchors from PDFs with a native text layer.

Fast path for the WIS corpus: uses pdfplumber, which already applies the
page /Rotate value to word coordinates, so the bboxes returned here are
in upright-rendered space and no extra rotation math is needed (the
anchors.upright_bbox() helper is for sources reporting raw coordinates;
pdfplumber output is already upright).

Two coordinate notes:
    Crop: pdfplumber reports word coordinates against the raw mediabox,
    not the crop box, and utils.pdf_render renders the full mediabox
    because pdftoppm runs without -cropbox. The two agree, so bboxes
    are left in raw page coordinates and match the rendered PNG. The
    cropbox field records the page crop in the top-left convention, or
    None when the page crop equals the mediabox.
    Bounds: word boxes are clamped to the rendered page bounds; boxes
    that become degenerate (e.g. entirely off the page) are dropped.

Known pdfplumber artifact: on /Rotate 180 and 270 pages, extracted word
text is reversed character by character, because pdfplumber sorts
characters by position and both rotations mirror the x axis. No page in
the current corpus hits this (the 180-degree Bosch pages are scanned
with garbage OCR layers anyway), so nothing corrects it; tests/test_ingest_native.py
pins the behaviour so a future pdfplumber change is noticed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional, Sequence

import pdfplumber

from ingestion import anchors


def extract_anchors(
    pdf_path: Path | str,
    doc_id: str,
    pages: Optional[Sequence[int]] = None,
) -> list[dict[str, Any]]:
    """Extract one anchor per visual line from a PDF's native text layer.

    pdf_path: source PDF. Raises FileNotFoundError if missing.
    doc_id: identifies the document; written into every anchor.
    pages: 1-based page numbers to extract, in any order; duplicates
    are dropped. None means all pages, [] yields no anchors.
    Out-of-range page numbers raise ValueError.

    Returns anchor dicts matching the contract in ingestion.anchors,
    ordered by page then line. Each anchor is validated before returning.
    """
    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        raise FileNotFoundError(f"No such PDF: {pdf_path}")

    with pdfplumber.open(pdf_path) as pdf:
        n_pages = len(pdf.pages)
        selected = list(range(1, n_pages + 1)) if pages is None else list(pages)
        for page_no in selected:
            if not isinstance(page_no, int) or not 1 <= page_no <= n_pages:
                raise ValueError(f"page {page_no!r} is outside 1..{n_pages}")

        out: list[dict[str, Any]] = []
        for page_no in sorted(set(selected)):
            out.extend(_page_anchors(pdf.pages[page_no - 1], doc_id, page_no))
    return out


def _page_anchors(page: Any, doc_id: str, page_no: int) -> list[dict[str, Any]]:
    cropbox = anchors.recorded_cropbox(page)
    words = _prepared_words(page.extract_words(), page.width, page.height)

    out: list[dict[str, Any]] = []
    for idx, (bbox, text) in enumerate(_group_into_lines(words), start=1):
        out.append(
            anchors.build_anchor(
                anchor_id=f"p{page_no}-l{idx}",
                doc_id=doc_id,
                page=page_no,
                source_kind="native",
                rotation=int(page.rotation),
                cropbox=cropbox,
                bbox=bbox,
                text=text,
            )
        )
    return out


def _prepared_words(
    words: list[dict[str, Any]], page_width: float, page_height: float
) -> list[tuple[list[float], str]]:
    """Clamp word boxes to page bounds.

    Returns (bbox, text) per surviving word. pdfplumber coordinates are
    already page coordinates matching the rendered PNG, so nothing is
    shifted. Words that become degenerate after clamping are dropped.
    """
    prepared: list[tuple[list[float], str]] = []
    for w in words:
        box = [w["x0"], w["top"], w["x1"], w["bottom"]]
        box[0] = max(0.0, box[0])
        box[1] = max(0.0, box[1])
        box[2] = min(page_width, box[2])
        box[3] = min(page_height, box[3])
        if box[2] > box[0] and box[3] > box[1]:
            prepared.append(([float(v) for v in box], w["text"]))
    return prepared


def _group_into_lines(words: list[tuple[list[float], str]]) -> list[tuple[list[float], str]]:
    """Cluster words into visual lines by vertical midpoint proximity.

    Words whose vertical midpoint is within half the median word height of
    the current line's midpoint join that line. Returns (bbox, text) per
    line in reading order: top to bottom, left to right within a line.
    """
    if not words:
        return []
    heights = sorted(box[3] - box[1] for box, _ in words)
    tolerance = max(heights[len(heights) // 2] / 2.0, 1.0)

    lines: list[list[Any]] = []  # per line: [x0, top, x1, bottom, mid, words]
    for box, text in sorted(words, key=lambda wt: ((wt[0][1] + wt[0][3]) / 2, wt[0][0])):
        mid = (box[1] + box[3]) / 2
        if lines and abs(mid - lines[-1][4]) <= tolerance:
            line = lines[-1]
            line[0] = min(line[0], box[0])
            line[1] = min(line[1], box[1])
            line[2] = max(line[2], box[2])
            line[3] = max(line[3], box[3])
            line[5].append((box, text))
        else:
            lines.append([box[0], box[1], box[2], box[3], mid, [(box, text)]])

    return [
        (line[:4], " ".join(text for _, text in sorted(line[5], key=lambda wt: wt[0][0])))
        for line in lines
    ]