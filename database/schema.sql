-- WIS+ database schema (SQLite only).
--
-- No migrations framework: the database holds no real data yet, so schema
-- changes are applied by rebuilding the file. To rebuild an old wis.db,
-- delete it and run:  python database/init_db.py
-- Nothing deletes an old database file automatically.
--
-- Tables:
--   documents      one row per ingested source file
--   pages          one row per document page: main text, text source, flags
--   pages_fts      FTS5 index over pages.text and pages.native_text,
--                  kept in step by triggers
--   entries        one row per documented procedure
--   entry_sources  other documents and page ranges that hold the same procedure
--   torque_stages  per-component torque and angle stages for an entry
--
-- Deleting a document (connection.delete_document) promotes entries that
-- have another source onto that source and deletes the rest, all in one
-- transaction. entries.document_id is NOT NULL with no ON DELETE action,
-- so a raw DELETE FROM documents that still has entries fails instead of
-- leaving entries without a document.
--
-- Re-ingesting a changed file must not delete procedures by accident:
-- delete the document's pages (DELETE FROM pages WHERE document_id = ?),
-- insert the new pages, then re-point the entries that belonged to the old
-- document at the new page numbers and set needs_review = 1 on them.
-- Never delete those entries in that flow: a procedure that also exists in
-- another document must survive. Use connection.delete_document() only
-- when the file is really gone.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS documents (
    id          INTEGER PRIMARY KEY,

    file_path   TEXT NOT NULL UNIQUE,     -- one row per source file
    file_hash   TEXT NOT NULL,             -- sha256 of the file contents
    source      TEXT NOT NULL CHECK (source IN ('WIS', 'supplement', 'Haynes')),
    page_count  INTEGER NOT NULL CHECK (page_count >= 1),
    ingested_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- One row per document page. text is the main text; text_source says
-- whether it came from native extraction or OCR. native_text and
-- flag_reason are only filled for flagged pages.
CREATE TABLE IF NOT EXISTS pages (
    id          INTEGER PRIMARY KEY,

    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL CHECK (page_number >= 1),

    text        TEXT NOT NULL DEFAULT '',  -- main text for this page
    text_source TEXT NOT NULL CHECK (text_source IN ('native', 'ocr')),
    native_text TEXT,                      -- native text for flagged pages
    flag_reason TEXT,                       -- why the page is flagged

    UNIQUE (document_id, page_number)
);

-- FTS5 index over the page text: both the main text and, for flagged
-- pages, the native extraction. External-content table mirroring pages.id;
-- the triggers below keep it in step on insert, update and delete.
-- native_text is nullable, indexed as '' when absent so the delete and
-- integrity paths always match the stored value.
CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
    text,
    native_text,
    content='pages',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS pages_fts_insert AFTER INSERT ON pages BEGIN
    INSERT INTO pages_fts(rowid, text, native_text)
    VALUES (new.id, new.text, COALESCE(new.native_text, ''));
END;

CREATE TRIGGER IF NOT EXISTS pages_fts_update AFTER UPDATE ON pages BEGIN
    INSERT INTO pages_fts(pages_fts, rowid, text, native_text)
    VALUES ('delete', old.id, old.text, COALESCE(old.native_text, ''));
    INSERT INTO pages_fts(rowid, text, native_text)
    VALUES (new.id, new.text, COALESCE(new.native_text, ''));
END;

CREATE TRIGGER IF NOT EXISTS pages_fts_delete AFTER DELETE ON pages BEGIN
    INSERT INTO pages_fts(pages_fts, rowid, text, native_text)
    VALUES ('delete', old.id, old.text, COALESCE(old.native_text, ''));
END;

CREATE TABLE IF NOT EXISTS entries (
    id               INTEGER PRIMARY KEY,

    document_id      INTEGER NOT NULL REFERENCES documents(id),
                   -- No ON DELETE action on purpose: deleting a document
                   -- that still has entries must fail, so entries can
                   -- never be left without a document.

    source           TEXT    NOT NULL,   -- WIS, forum, supplement, owner's manual, ...
    topic            TEXT    NOT NULL,   -- chassis, diesel engine, automatic gearbox, manual transmission, ...
    procedure_type   TEXT CHECK (procedure_type IN ('installation', 'removal', 'procedure', 'reference', 'diagnostic')),

    applies_to       TEXT,               -- e.g. "190E 2.3/2.6", "190D 2.5 turbo", "201.034"
    notes            TEXT,               -- part numbers, summaries, anything worth keeping without opening the PDF

    page_start       INTEGER,
    page_end         INTEGER,
    page_label       TEXT,               -- printed page label from the document, NULL if none
    label_inferred   INTEGER NOT NULL DEFAULT 0 CHECK (label_inferred IN (0, 1)),
    needs_review     INTEGER NOT NULL DEFAULT 0 CHECK (needs_review IN (0, 1)),
    defers_to_dealer INTEGER NOT NULL DEFAULT 0 CHECK (defers_to_dealer IN (0, 1)),

    tools            TEXT,               -- plain text list, NULL if not specified

    orientation      TEXT CHECK (orientation IN ('landscape', 'portrait')),

    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now')),

    CHECK (page_end IS NULL OR page_start IS NULL OR page_end >= page_start)
);

-- The two values users will filter/search on most.
CREATE INDEX IF NOT EXISTS idx_entries_source ON entries (source);
CREATE INDEX IF NOT EXISTS idx_entries_topic  ON entries (topic);
CREATE INDEX IF NOT EXISTS idx_entries_applies_to ON entries (applies_to);

-- Other documents that hold the same procedure, with the page ranges
-- where they hold it. Cascade on both sides: the row dies with its
-- entry, and with its document (a document that is only a secondary
-- source leaves the entry itself unchanged).
CREATE TABLE IF NOT EXISTS entry_sources (
    id          INTEGER PRIMARY KEY,

    entry_id    INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_start  INTEGER,
    page_end    INTEGER,

    UNIQUE (entry_id, document_id, page_start, page_end),
    CHECK (page_end IS NULL OR page_start IS NULL OR page_end >= page_start)
);

-- Torque specs, one row per bolt or fitting stage. Replaces the old
-- entries.torque_nm / torque_angle_deg columns. Limits mirror
-- data/torque_limits.json: nm 1.0..500.0, angle 0..720, max 6 stages.
CREATE TABLE IF NOT EXISTS torque_stages (
    id        INTEGER PRIMARY KEY,

    entry_id  INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
    component TEXT    NOT NULL DEFAULT '',   -- which bolt or fitting; '' when unnamed
    stage_no  INTEGER NOT NULL CHECK (stage_no >= 1 AND stage_no <= 6),

    nm        REAL CHECK (nm IS NULL OR (nm >= 1.0 AND nm <= 500.0)),
    angle_deg INTEGER CHECK (angle_deg IS NULL OR (angle_deg >= 0 AND angle_deg <= 720)),

    CHECK (nm IS NOT NULL OR angle_deg IS NOT NULL),  -- a stage needs a torque, an angle or both
    UNIQUE (entry_id, component, stage_no)
);