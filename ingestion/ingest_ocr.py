"""Extract line-level anchors from PDFs via OCR (tesseract).

Slow path for pages without a usable native text layer: renders each
selected page to a PNG with utils.pdf_render, runs tesseract through
pytesseract, and maps word boxes back to PDF points.

Rendering caps the longest edge at utils.pdf_render.DEFAULT_MAX_LONG_SIDE
pixels: a page that would render larger than the cap at the requested dpi
has only that page's dpi lowered, so huge full-page scans stay inside
PIL's decompression limits. Each rendered page is also orientation-checked
with tesseract's OSD (--psm 0) and rotated upright before OCR when
detection confidently reports 90, 180 or 270, covering scan content that
is sideways or upside down inside the page. Detected boxes are mapped back
to the upright-rendered PNG space, so the anchor contract is unchanged.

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

Extraction is parallel by default: the selected pages are split into
contiguous chunks, one per worker thread (default: the CPUs available
to this process minus 2, at least 1, see default_workers()), and each
worker renders and OCRs its chunk independently.
OMP_THREAD_LIMIT is pinned to 1 at import time so each tesseract child
uses a single OpenMP thread and the workers spread across cores instead
of oversubscribing them. Output order is unchanged: anchors come back
by page then line, exactly as a serial run would produce.
"""

from __future__ import annotations

import math
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import pdfplumber
import pytesseract
from PIL import Image

from ingestion import anchors
from utils import pdf_render

DEFAULT_LANG = "eng"

# Minimum tesseract OSD orientation confidence, in 0-10 points, needed to
# trust a 90/180/270 reading and rotate the image before OCR. OSD is
# unreliable on sparse pages; below this the page is OCR'd as rendered.
ORIENTATION_MIN_CONFIDENCE = 5

# Each tesseract invocation is its own process; one OpenMP thread per
# process keeps N parallel workers from multiplying into N*N threads.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")


def extract_anchors(
    pdf_path: Path | str,
    doc_id: str,
    pages: Optional[Sequence[int]] = None,
    lang: str = DEFAULT_LANG,
    dpi: int = pdf_render.DEFAULT_DPI,
    workers: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Extract one anchor per visual line from PDF pages via tesseract.

    pdf_path: source PDF. Raises FileNotFoundError if missing.
    doc_id: identifies the document; written into every anchor.
    pages: 1-based page numbers to extract, in any order; duplicates
    are dropped. None means all pages, [] yields no anchors.
    lang: tesseract language string, "+"-joined (eng, deu, eng+deu),
    defaulting to eng. Missing language packs raise RuntimeError.
    Out-of-range page numbers raise ValueError.
    workers: page-processing threads; None means default_workers().
    Output does not depend on this: anchors are always ordered by page
    then line.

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

        # Parse every page's geometry once, on the main thread: pdfplumber
        # parsing is pure Python and serializes on the GIL, so worker
        # threads must never do it; they only see the plain values below.
        meta: dict[int, tuple[float, float, int, Any]] = {}
        for page_no in selected:
            page = pdf.pages[page_no - 1]
            meta[page_no] = (
                float(page.width),
                float(page.height),
                int(page.rotation),
                anchors.recorded_cropbox(page),
            )

    # Long edge per selected page, for the render dpi cap.
    long_sides: dict[int, float] = {
        page_no: max(page_width, page_height)
        for page_no, (page_width, page_height, _rotation, _cropbox) in meta.items()
    }

    chunks = _chunks(selected, workers if workers is not None else default_workers())
    if len(chunks) == 1:
        return _extract_chunk(pdf_path, chunks[0], doc_id, dpi, lang, meta, long_sides)

    with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
        futures = [
            pool.submit(_extract_chunk, pdf_path, chunk, doc_id, dpi, lang, meta, long_sides)
            for chunk in chunks
        ]
        out: list[dict[str, Any]] = []
        for future in futures:
            out.extend(future.result())
    return out


def default_workers() -> int:
    """Default worker count: CPUs available to this process minus 2, at least 1.

    The count is the CPU affinity mask where the platform has one (so
    taskset and cgroup limits are respected), falling back to
    os.cpu_count().
    """
    try:
        cpus = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cpus = os.cpu_count() or 1
    return max(1, cpus - 2)


def _chunks(items: Sequence[int], n: int) -> list[list[int]]:
    """Split items into at most n contiguous, order-preserving chunks."""
    if not items:
        return []
    n = max(1, min(n, len(items)))
    size = math.ceil(len(items) / n)
    return [list(items[i:i + size]) for i in range(0, len(items), size)]


def _extract_chunk(
    pdf_path: Path,
    page_nos: Sequence[int],
    doc_id: str,
    dpi: int,
    lang: str,
    meta: dict[int, tuple[float, float, int, Any]],
    long_sides: Mapping[int, float],
) -> list[dict[str, Any]]:
    """Render and OCR a contiguous page chunk, returning anchors in page
    order. Rendering is one batched pdftoppm call per chunk; page sizes
    come from the caller's long_sides, so no worker parses the PDF.
    """
    out: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        pngs = pdf_render.render_pages(
            pdf_path, tmp, pages=list(page_nos), dpi=dpi,
            max_long_side=pdf_render.DEFAULT_MAX_LONG_SIDE,
            long_sides=long_sides,
        )
        for png in pngs:
            page_no = int(png.stem.rsplit("-", 1)[1])
            page_width, page_height, rotation, cropbox = meta[page_no]
            # Pixel boxes are scaled with the dpi that page actually
            # rendered at; oversized pages render lower than dpi.
            page_dpi = pdf_render.effective_dpi(
                max(page_width, page_height), dpi, pdf_render.DEFAULT_MAX_LONG_SIDE
            )
            out.extend(
                _png_anchors(doc_id, page_no, rotation, cropbox, page_width, page_height, png, page_dpi, lang)
            )
    return out


def _check_langs(lang: str) -> None:
    """Raise RuntimeError unless every requested language pack and tesseract's
    orientation model (osd.traineddata) are installed."""
    available = set(pytesseract.get_languages())
    missing = {part for part in lang.split("+") if part not in available}
    if missing or "osd" not in available:
        problems = []
        if missing:
            problems.append(f"missing tesseract language pack(s): {', '.join(sorted(missing))}")
        if "osd" not in available:
            problems.append("missing tesseract orientation model (osd.traineddata)")
        raise RuntimeError(
            "; ".join(problems) + f"; available: {', '.join(sorted(available))}"
        )


def _png_anchors(
    doc_id: str,
    page_no: int,
    rotation: int,
    cropbox: Any,
    page_width: float,
    page_height: float,
    png: Path,
    dpi: int,
    lang: str,
) -> list[dict[str, Any]]:
    words = _ocr_lines(png, page_width, page_height, dpi, lang)

    out: list[dict[str, Any]] = []
    for idx, (bbox, text) in enumerate(words, start=1):
        out.append(
            anchors.build_anchor(
                anchor_id=f"p{page_no}-l{idx}",
                doc_id=doc_id,
                page=page_no,
                source_kind="ocr",
                rotation=rotation,
                cropbox=cropbox,
                bbox=bbox,
                text=text,
            )
        )
    return out


def _osd_correct(img: Image.Image) -> tuple[Image.Image, int]:
    """Return the image rotated upright per tesseract OSD, plus the angle.

    The angle is the CCW rotation applied to make the page upright: 0 when
    detection fails, reports an upright page, or lacks confidence (below
    ORIENTATION_MIN_CONFIDENCE). Blank and sparse pages routinely make OSD
    fail or guess, so anything unexpected leaves the image untouched.
    """
    try:
        osd = pytesseract.image_to_osd(img)
    except Exception:
        return img, 0
    degrees: Optional[int] = None
    confidence = 0.0
    for line in str(osd).strip().splitlines():
        key, _, value = line.partition(": ")
        if key == "Orientation in degrees":
            degrees = int(value.strip())
        elif key == "Orientation confidence":
            confidence = float(value.strip())
    if degrees in (90, 180, 270) and confidence >= ORIENTATION_MIN_CONFIDENCE:
        return img.rotate(degrees, expand=True), degrees
    return img, 0


def _unrotate_box(box: list[float], angle: int, width_px: int, height_px: int) -> list[float]:
    """Map a pixel box from orientation-corrected image space back to the
    rendered PNG, keeping boxes in the upright-rendered space anchors.py
    promises. angle is the CCW rotation _osd_correct applied: PIL's
    rotate(90) maps (x, y) to (y, width - 1 - x); 180 and 270 follow the
    same quarter turns, and the inverse map restores rendered space.
    """
    x0, y0, x1, y1 = box
    if angle == 90:
        return [width_px - 1 - y1, x0, width_px - 1 - y0, x1]
    if angle == 180:
        return [width_px - 1 - x1, height_px - 1 - y1, width_px - 1 - x0, height_px - 1 - y0]
    if angle == 270:
        return [y0, height_px - 1 - x1, y1, height_px - 1 - x0]
    return box


def _ocr_lines(
    png: Path,
    page_width: float,
    page_height: float,
    dpi: int,
    lang: str,
) -> list[tuple[list[float], str]]:
    """Run tesseract on one rendered page and return (bbox, text) lines.

    The page is orientation-checked with tesseract OSD (--psm 0) and
    rotated upright when detection confidently reports 90, 180 or 270
    (_osd_correct). Words are grouped into lines by tesseract's
    (block, par, line) numbering; lines and the words within each line
    keep the order the engine returned, which is reading order of the
    upright page. Boxes are mapped back to the upright-rendered PNG space,
    scaled to points with the page's actual dpi and clamped to the page
    bounds. Word text is whitespace-normalized.
    """
    scale = 72.0 / dpi
    with Image.open(png) as img:
        width_px, height_px = img.size
        corrected, angle = _osd_correct(img)
        try:
            data = pytesseract.image_to_data(
                corrected, lang=lang, output_type=pytesseract.Output.DICT
            )
        finally:
            if corrected is not img:
                corrected.close()

    lines: dict[tuple[int, int, int], list[tuple[list[float], str]]] = {}
    for i, text in enumerate(data["text"]):
        text = " ".join(text.split())
        if not text:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        box = _unrotate_box(
            [
                float(data["left"][i]),
                float(data["top"][i]),
                float(data["left"][i] + data["width"][i]),
                float(data["top"][i] + data["height"][i]),
            ],
            angle,
            width_px,
            height_px,
        )
        box = [c * scale for c in box]
        box[0] = max(0.0, box[0])
        box[1] = max(0.0, box[1])
        box[2] = min(page_width, box[2])
        box[3] = min(page_height, box[3])
        if box[2] > box[0] and box[3] > box[1]:
            lines.setdefault(key, []).append((box, text))

    out: list[tuple[list[float], str]] = []
    for words in lines.values():
        # No spatial sort here: the engine's enumeration order is reading
        # order of the upright page, and after boxes are mapped back from a
        # rotated page a y/x sort would scramble it.
        bbox = [
            min(box[0] for box, _ in words),
            min(box[1] for box, _ in words),
            max(box[2] for box, _ in words),
            max(box[3] for box, _ in words),
        ]
        text = " ".join(word_text for _, word_text in words)
        out.append((bbox, text))
    return out