"""Store one ingested document (documents + pages) in the database.

save_document() is the only write path for ingestion:

- documents.file_path holds doc.rel_path.as_posix(), the path relative to
  pdf_dir, which is how an existing document is found.
- Page numbers must be exactly 1 to doc.page_count. Anything else raises
  ValueError before a single row is written.
- Everything happens in one transaction() block with plain SQL, so a
  failure part way through leaves the database exactly as it was.
- A changed file keeps its document id: the hash, page count and ingest
  date are updated and its pages are replaced. Entries that point at the
  document, directly or through entry_sources, are kept and flagged with
  needs_review = 1; their page numbers are left as they are.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Mapping, Any

from database import connection

# Columns of pages that callers provide, without document_id, which
# save_document() fills in itself.
_PAGE_FIELDS = ("page_number", "text", "text_source", "native_text", "flag_reason")


def _check_page_numbers(doc, pages: list) -> None:
    """Raise unless the page numbers are exactly 1 to doc.page_count."""
    if doc.page_count < 1:
        raise ValueError(f"page_count must be at least 1, got {doc.page_count}")
    numbers = sorted(page["page_number"] for page in pages)
    if numbers != list(range(1, doc.page_count + 1)):
        raise ValueError(
            f"pages for {doc.rel_path.as_posix()} must number exactly "
            f"1 to {doc.page_count}, got {numbers}"
        )


def save_document(doc, pages: Iterable[Mapping[str, Any]], db_path: Path) -> int:
    """Write one document and its pages, in a single transaction.

    doc is a Document from ingestion.load. pages are dicts with the
    columns of the pages table except document_id: page_number, text,
    text_source, native_text, flag_reason.

    Returns the documents.id for the stored document: an existing id when
    the file path is already stored (a changed file), a new id otherwise.

    Raises ValueError if the page numbers are not exactly 1 to
    doc.page_count, or any other database error, before or during the
    write. Nothing is written when anything fails.
    """
    pages = list(pages)
    _check_page_numbers(doc, pages)
    file_path = doc.rel_path.as_posix()

    with connection.transaction(db_path) as conn:
        row = conn.execute(
            "SELECT id FROM documents WHERE file_path = ?", (file_path,)
        ).fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO documents (file_path, file_hash, source, page_count) "
                "VALUES (?, ?, ?, ?)",
                (file_path, doc.file_hash, doc.source, doc.page_count),
            )
            doc_id = cur.lastrowid
        else:
            doc_id = row["id"]
            conn.execute(
                "UPDATE documents SET file_hash = ?, page_count = ?, "
                "ingested_at = datetime('now') WHERE id = ?",
                (doc.file_hash, doc.page_count, doc_id),
            )
            conn.execute("DELETE FROM pages WHERE document_id = ?", (doc_id,))

        for page in pages:
            conn.execute(
                "INSERT INTO pages (document_id, page_number, text, text_source, "
                "native_text, flag_reason) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    doc_id,
                    page["page_number"],
                    page.get("text", ""),
                    page["text_source"],
                    page.get("native_text"),
                    page.get("flag_reason"),
                ),
            )

        # Entries that use this document now describe stale page numbers.
        # They are kept, never deleted, and flagged for review. That
        # covers entries that point at it directly and entries that point
        # at it through entry_sources. Page numbers stay as they are.
        conn.execute(
            "UPDATE entries SET needs_review = 1, updated_at = datetime('now') "
            "WHERE needs_review = 0 AND (document_id = ? OR id IN "
            "(SELECT entry_id FROM entry_sources WHERE document_id = ?))",
            (doc_id, doc_id),
        )

    return doc_id