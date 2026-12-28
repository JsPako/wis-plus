"""Ingestion runner: turn every new or changed PDF into stored pages.

main() is the whole pipeline:

- ensure_db() applies the schema to the --db file when it is missing.
- find_documents() decides which PDFs are new or changed and never
  stops on a bad file; its messages are collected in a list.
- Each document is read in batches sized by _batch_pages(), with both
  extractors: ingest_native and ingest_ocr see the same page batch, the
  batch's anchors are released before the next batch is read, and
  compare_page() gates every page (pages with no text are compared too,
  so their rows are stored like any other). save_document() then writes
  the document once, in one transaction.
- One failed file never stops the run: it joins a failure list and the
  walk carries on.

Progress is printed per file: path, page count, flag count, time taken.
At the end, find_documents() errors and failed files are listed. The
exit code is 0 when everything stored cleanly and 1 when anything was
reported, so a shell can tell a clean run from one needing a look.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any, List, Sequence

if __package__ in (None, ""):  # direct script run: python ingestion/run.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pdfplumber

from database.init_db import DB_PATH, ensure_db
from ingestion import anchors, compare, ingest_native, ingest_ocr
from ingestion.load import Document, find_documents
from ingestion.store import save_document

# How many pages both extractors read at once: twice the OCR worker
# count, clamped to 10..44. Big batches mean fewer re-parses of each
# PDF (pdfplumber parsing dominates), and the batch's anchors are
# released before the next batch, so memory stays bounded.
MAX_BATCH_PAGES = 44
MIN_BATCH_PAGES = 10


def _batch_pages() -> int:
    """Pages per batch: twice the worker count, clamped to 10..44."""
    return max(MIN_BATCH_PAGES, min(MAX_BATCH_PAGES, 2 * ingest_ocr.default_workers()))


def _page_heights(pdf_path: Path) -> list[float]:
    """The height of every page in PDF points, page order, 1-based."""
    with pdfplumber.open(pdf_path) as pdf:
        return [float(page.height) for page in pdf.pages]


def _compare_batch(
    doc: Document,
    doc_id: str,
    page_numbers: Sequence[int],
    heights: Sequence[float],
    lang: str,
) -> list[dict[str, Any]]:
    """Read one page batch with both extractors and gate every page.

    Returns one page row per page in page_numbers, including pages where
    neither reader found text. The batch's anchors stay local: they are
    gone when this function returns.
    """
    native = anchors.group_by_page(ingest_native.extract_anchors(doc.path, doc_id, pages=list(page_numbers)))
    ocr = anchors.group_by_page(ingest_ocr.extract_anchors(doc.path, doc_id, pages=list(page_numbers), lang=lang))
    rows = []
    for page_no in page_numbers:
        result = compare.compare_page(
            page_no,
            native.get(page_no, []),
            ocr.get(page_no, []),
            heights[page_no - 1],
        )
        rows.append(
            {
                "page_number": result["page_number"],
                "text": result["text"],
                "text_source": result["text_source"],
                "native_text": result["native_text"],
                "flag_reason": result["flag_reason"],
            }
        )
    del native, ocr
    return rows


def ingest_document(doc: Document, db_path: Path, lang: str) -> list[dict[str, Any]]:
    """Ingest one document: compare every page, then store it once.

    Reads _batch_pages() pages at a time with both extractors, using
    doc.rel_path.as_posix() as the doc_id. Returns the page rows that
    were saved, in page order.
    """
    doc_id = doc.rel_path.as_posix()
    heights = _page_heights(doc.path)
    batch_size = _batch_pages()
    pages: list[dict[str, Any]] = []
    for start in range(1, doc.page_count + 1, batch_size):
        batch = list(range(start, min(start + batch_size, doc.page_count + 1)))
        pages.extend(_compare_batch(doc, doc_id, batch, heights, lang))
        del batch
    save_document(doc, pages, db_path)
    return pages


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ingest new or changed PDFs into the WIS+ database."
    )
    parser.add_argument(
        "--pdf-dir",
        type=Path,
        default=Path("pdfs"),
        help="folder holding the source PDFs (default: pdfs)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DB_PATH,
        help="database file to write (default: the app database)",
    )
    parser.add_argument(
        "--lang",
        default="eng",
        help="tesseract language string for OCR, plus-joined (default: eng)",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the ingestion. Returns 0 when clean, 1 when anything failed."""
    args = _parse_args(argv)
    ensure_db(args.db)

    load_errors: list[str] = []
    failures: list[str] = []
    stored = 0
    flagged = 0
    total_seconds = 0.0

    for doc in find_documents(args.pdf_dir, args.db, load_errors):
        started = time.perf_counter()
        try:
            pages = ingest_document(doc, args.db, args.lang)
        except Exception as exc:
            failures.append(f"{doc.rel_path.as_posix()}: {exc}")
            print(f"FAILED {doc.rel_path.as_posix()}: {exc}", file=sys.stderr)
            continue
        elapsed = time.perf_counter() - started
        doc_flags = sum(1 for page in pages if page["flag_reason"])
        stored += 1
        flagged += doc_flags
        total_seconds += elapsed
        print(
            f"{doc.rel_path.as_posix()}: {len(pages)} pages, "
            f"{doc_flags} flagged, {elapsed:.1f}s"
        )

    print(
        f"Done: {stored} document(s) stored, {flagged} page(s) flagged "
        f"in {total_seconds:.1f}s"
    )
    if load_errors:
        print(f"{len(load_errors)} load error(s):", file=sys.stderr)
        for message in load_errors:
            print(f"  {message}", file=sys.stderr)
    if failures:
        print(f"{len(failures)} failed file(s):", file=sys.stderr)
        for message in failures:
            print(f"  {message}", file=sys.stderr)
    return 1 if (load_errors or failures) else 0


if __name__ == "__main__":
    sys.exit(main())