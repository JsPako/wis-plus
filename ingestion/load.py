"""Find PDFs that are new or changed since they were last ingested.

find_documents() walks a directory tree of PDFs and yields one Document
for each file whose contents differ from the sha256 stored in
documents.file_hash for that file. documents.file_path holds the path
relative to pdf_dir in POSIX form (e.g. WIS/chassis.pdf), so a file
counts as unchanged when the stored row for its rel_path has the same
file_hash.

Rules:

- Hashing reads the file in chunks, so large PDFs are never loaded whole.
- rel_path is the file's path relative to pdf_dir.
- source comes from the top level folder under pdf_dir, ignoring case:
  WIS, supplement or Haynes are recognised. A file in any other folder,
  or loose at the top of pdf_dir, is reported and skipped.
- Files that cannot be read, or that pypdfium2 cannot parse as a PDF,
  are reported through the errors list and never stop the walk.

This module never writes to the database. It opens the database
read-only when it exists. A missing database file, or one with no
documents table yet, means "nothing stored yet", so every PDF is new.
Any other database problem, such as a locked or corrupt file, is
raised.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, List, Optional
from urllib.parse import quote

import pypdfium2 as pdfium

# Canonical source name for each recognised top level folder, lower case.
SOURCE_BY_FOLDER = {"wis": "WIS", "supplement": "supplement", "haynes": "Haynes"}

# How much of a file to read at a time while hashing.
READ_CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True)
class Document:
    """One PDF that is new or changed and ready to ingest.

    path:       absolute path of the PDF on disk.
    rel_path:   the path relative to pdf_dir, e.g. wis/chassis.pdf.
    file_hash:  sha256 hex digest of the file contents.
    source:     canonical source name: WIS, supplement or Haynes.
    page_count: number of pages in the PDF, at least 1.
    """

    path: Path
    rel_path: Path
    file_hash: str
    source: str
    page_count: int


def _sha256_file(path: Path) -> str:
    """sha256 hex digest of the file, read in chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(READ_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _page_count(path: Path) -> int:
    """Number of pages in the PDF, or raises if it is not a valid PDF."""
    with pdfium.PdfDocument(str(path)) as pdf:
        return len(pdf)


def _stored_hashes(db_path: Path) -> dict:
    """Map stored file_path (relative POSIX form) to file_hash, read-only.

    Returns an empty dict when the database file does not exist or has no
    documents table yet, so every PDF counts as new. Any other database
    problem (locked, corrupt) is raised.
    """
    if not db_path.exists():
        return {}
    url = "file:" + quote(str(db_path), safe="/") + "?mode=ro"
    conn = sqlite3.connect(url, uri=True)
    try:
        try:
            rows = conn.execute("SELECT file_path, file_hash FROM documents").fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return {}
            raise
        return {row[0]: row[1] for row in rows}
    finally:
        conn.close()


def _iter_pdfs(pdf_dir: Path) -> Iterator[Path]:
    """Every file ending in .pdf (any case) under pdf_dir, in order."""
    found = (p for p in pdf_dir.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf")
    yield from sorted(found, key=lambda p: str(p))


def find_documents(pdf_dir, db_path, errors: Optional[List[str]] = None) -> Iterator[Document]:
    """Yield one Document for each new or changed PDF under pdf_dir.

    A file is skipped when the documents table already stores the same
    sha256 for its rel_path (POSIX form, relative to pdf_dir). Problems
    (unreadable file, corrupt PDF, unknown source folder) are appended
    to errors as one message per file and never stop the walk. Pass a
    list as errors to collect them; without one, problem files are
    skipped silently.
    Nothing is ever written to db_path.
    """
    if errors is None:
        errors = []
    pdf_dir = Path(pdf_dir).resolve()
    db_path = Path(db_path)
    stored = _stored_hashes(db_path)
    if not pdf_dir.is_dir():
        errors.append(f"{pdf_dir}: not a directory")
        return

    for pdf in _iter_pdfs(pdf_dir):
        rel_path = pdf.relative_to(pdf_dir)
        parts = rel_path.parts

        source = None
        if len(parts) > 1:
            source = SOURCE_BY_FOLDER.get(parts[0].lower())
        if source is None:
            where = f"in folder {parts[0]!r}" if len(parts) > 1 else "outside any source folder"
            errors.append(f"{pdf}: unknown source {where}")
            continue

        try:
            file_hash = _sha256_file(pdf)
        except OSError as exc:
            errors.append(f"{pdf}: cannot read: {exc}")
            continue

        if stored.get(rel_path.as_posix()) == file_hash:
            continue

        try:
            count = _page_count(pdf)
        except Exception as exc:
            errors.append(f"{pdf}: cannot parse as a PDF: {exc}")
            continue
        if count < 1:
            errors.append(f"{pdf}: PDF has no pages")
            continue

        yield Document(path=pdf, rel_path=rel_path, file_hash=file_hash, source=source, page_count=count)