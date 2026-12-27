"""Sidecar anchor schema: the data contract for extracted text regions.

One anchor describes one text region on one page of a source document.
Anchors are in-memory shapes passed between the extractors and the
comparison gate; extracted text now goes to the database (documents and
pages tables), so no sidecar files are written any more. Anchors are the
only shape the extractors are allowed to produce, so native text
extraction and OCR must agree on every field.

Coordinate convention (locked here, do not change per extractor):
    bbox    = [x0, y0, x1, y1], PDF points, origin top-left. Matches
              rendered page images from utils.pdf_render, so an anchor
              maps onto a PNG by scaling points to pixels with the DPI.
    cropbox = same shape, the page's crop box in the same convention;
              None when the page has no explicit crop.
    rotation = the page rotation in degrees at extraction time, one of
              0, 90, 180, 270. bbox coordinates are always expressed
              for the rendered (upright) page, never the raw PDF page.
              Extractors must not do the rotation math themselves.
              pdfplumber native output is already upright: pdfplumber
              applies the page /Rotate value to word coordinates, so
              ingest_native.py needs no rotation math. OCR boxes are
              measured on a rendered PNG, which is upright by
              construction. upright_bbox() maps raw coordinates for any
              source that reports them unrotated.

Field rules enforced by validate_anchor():
    anchor_id    non-empty str, unique within a document
    doc_id       non-empty str, identifies the source document
    page         int, 1-based (same convention as pdf_render)
    source_kind  "native" or "ocr"
    rotation     0, 90, 180 or 270
    cropbox      None or a valid box
    bbox         a valid box: 4 non-negative numbers, x1 > x0, y1 > y0
    text         str, may be empty
    text_sha256 sha256 hex digest of text, checked on validation
"""

from __future__ import annotations

import hashlib
from typing import Any, Iterable, Mapping, Optional

SOURCE_KINDS = ("native", "ocr")

ANCHOR_FIELDS = (
    "anchor_id",
    "doc_id",
    "page",
    "source_kind",
    "rotation",
    "cropbox",
    "bbox",
    "text",
    "text_sha256",
)

_ROTATIONS = (0, 90, 180, 270)


def recorded_cropbox(page: Any) -> Optional[list[float]]:
    """Page crop as [x0, y0, x1, y1], top-left origin, None if no crop.

    Shared by both extractors. pdfplumber reports cropbox and mediabox
    in the top-left convention; rotation is not applied. A page whose
    crop equals its mediabox records None.
    """
    crop = tuple(float(v) for v in page.cropbox)
    if crop == tuple(float(v) for v in page.mediabox):
        return None
    return list(crop)


def build_anchor(
    *,
    anchor_id: str,
    doc_id: str,
    page: int,
    source_kind: str,
    rotation: int,
    cropbox: Optional[list[float]],
    bbox: list[float],
    text: str,
) -> dict[str, Any]:
    """Assemble one anchor dict, validate it, and return it.

    Shared by both extractors so the field set and text_sha256 live in
    one place. Raises ValueError if the assembled anchor breaks the
    contract; validate_anchor() documents the rules.
    """
    anchor: dict[str, Any] = {
        "anchor_id": anchor_id,
        "doc_id": doc_id,
        "page": page,
        "source_kind": source_kind,
        "rotation": rotation,
        "cropbox": cropbox,
        "bbox": bbox,
        "text": text,
        "text_sha256": compute_text_sha256(text),
    }
    validate_anchor(anchor)
    return anchor


def compute_text_sha256(text: str) -> str:
    """Hex digest used for the text_sha256 field. UTF-8 encoded."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def upright_bbox(
    box: Any, rotation: int, page_width: float, page_height: float
) -> list[float]:
    """Map a bbox from raw PDF coordinates to upright-rendered coordinates.

    box is [x0, y0, x1, y1] in raw PDF space, origin top-left, as the
    text layer reports it before any page rotation. page_width and
    page_height are the raw (unrotated) page size in points. rotation
    is the page's /Rotate value (0, 90, 180 or 270); the page is
    rotated clockwise when rendered, matching pdftoppm and the app's
    viewer. Returns the box in upright space, where a 90/270 rotation
    swaps the width and height. This is the only place the rotation
    math lives; ingest_native.py and ingest_ocr.py must both go through it.
    """
    _validate_box(box, "bbox")
    if rotation not in _ROTATIONS:
        raise ValueError(f"rotation must be one of {_ROTATIONS}, got {rotation!r}")
    if not _is_number(page_width) or page_width <= 0 or not _is_number(page_height) or page_height <= 0:
        raise ValueError("page_width and page_height must be positive numbers")

    x0, y0, x1, y1 = box
    if rotation == 0:
        return [float(x0), float(y0), float(x1), float(y1)]
    if rotation == 90:
        return [float(page_height - y1), float(x0), float(page_height - y0), float(x1)]
    if rotation == 180:
        return [float(page_width - x1), float(page_height - y1), float(page_width - x0), float(page_height - y0)]
    # rotation == 270
    return [float(y0), float(page_width - x1), float(y1), float(page_width - x0)]


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_box(box: Any, name: str) -> None:
    if not isinstance(box, (list, tuple)) or len(box) != 4 or not all(_is_number(v) for v in box):
        raise ValueError(f"{name} must be [x0, y0, x1, y1] as four numbers")
    x0, y0, x1, y1 = box
    if x0 < 0 or y0 < 0 or x1 <= x0 or y1 <= y0:
        raise ValueError(f"{name} must be non-negative and non-degenerate: {box}")


def validate_anchor(anchor: Mapping[str, Any]) -> None:
    """Raise ValueError if anchor does not match the contract.

    Checks that every field is present, no unknown fields exist, and
    each field has the shape documented at the top of this module.
    """
    unknown = set(anchor) - set(ANCHOR_FIELDS)
    if unknown:
        raise ValueError(f"unknown field(s): {', '.join(sorted(unknown))}")
    missing = set(ANCHOR_FIELDS) - set(anchor)
    if missing:
        raise ValueError(f"missing field(s): {', '.join(sorted(missing))}")

    for field in ("anchor_id", "doc_id"):
        if not isinstance(anchor[field], str) or not anchor[field]:
            raise ValueError(f"{field} must be a non-empty string")

    page = anchor["page"]
    if not _is_number(page) or not float(page).is_integer() or page < 1:
        raise ValueError(f"page must be an integer >= 1, got {page!r}")

    if anchor["source_kind"] not in SOURCE_KINDS:
        raise ValueError(f"source_kind must be one of {SOURCE_KINDS}, got {anchor['source_kind']!r}")

    if anchor["rotation"] not in _ROTATIONS:
        raise ValueError(f"rotation must be one of {_ROTATIONS}, got {anchor['rotation']!r}")

    if anchor["cropbox"] is not None:
        _validate_box(anchor["cropbox"], "cropbox")
    _validate_box(anchor["bbox"], "bbox")

    if not isinstance(anchor["text"], str):
        raise ValueError("text must be a string")

    if anchor["text_sha256"] != compute_text_sha256(anchor["text"]):
        raise ValueError("text_sha256 does not match text")


def group_by_page(anchors: Iterable[Mapping[str, Any]]) -> dict[int, list[Mapping[str, Any]]]:
    """Group anchors by page. Returns a dict keyed by page, in page order.

    Anchors within a page keep their input order. Assumes anchors are
    valid; run validate_anchor() when loading untrusted sidecar files.
    """
    grouped: dict[int, list[Mapping[str, Any]]] = {}
    for anchor in anchors:
        grouped.setdefault(anchor["page"], []).append(anchor)
    return {page: grouped[page] for page in sorted(grouped)}


def slice_pages(
    anchors: Iterable[Mapping[str, Any]], page_start: int, page_end: int
) -> list[Mapping[str, Any]]:
    """Return anchors whose page is within [page_start, page_end], both inclusive.

    Pages are 1-based. The result is sorted by page; anchors on the same
    page keep their input order. Raises ValueError for an invalid range.
    """
    if page_start < 1:
        raise ValueError(f"page_start must be >= 1, got {page_start}")
    if page_end < page_start:
        raise ValueError(f"page_end ({page_end}) is before page_start ({page_start})")
    selected = [a for a in anchors if page_start <= a["page"] <= page_end]
    return sorted(selected, key=lambda a: a["page"])