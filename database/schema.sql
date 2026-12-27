-- WIS+ database schema (SQLite only).
-- One table for now: one row per documented procedure.
-- Extend later with: ALTER TABLE entries ADD COLUMN ...; no migrations framework needed yet.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS entries (
    id               INTEGER PRIMARY KEY,

    source           TEXT    NOT NULL,   -- WIS, forum, supplement, owner's manual, ...
    topic            TEXT    NOT NULL,   -- chassis, diesel engine, automatic gearbox, manual transmission, ...
    procedure_type   TEXT CHECK (procedure_type IN ('installation', 'removal', 'procedure', 'reference', 'diagnostic')),

    applies_to       TEXT,               -- e.g. "190E 2.3/2.6", "190D 2.5 turbo", "201.034"
    notes            TEXT,               -- part numbers, summaries, anything worth keeping without opening the PDF

    page_start       INTEGER,
    page_end         INTEGER,

    tools            TEXT,               -- plain text list, NULL if not specified
    torque_nm        REAL,               -- NULL when the procedure has no torque spec
    torque_angle_deg INTEGER,            -- NULL when no angle spec

    orientation      TEXT CHECK (orientation IN ('landscape', 'portrait')),

    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now')),

    CHECK (page_end IS NULL OR page_start IS NULL OR page_end >= page_start)
);

-- The two values users will filter/search on most.
CREATE INDEX IF NOT EXISTS idx_entries_source ON entries (source);
CREATE INDEX IF NOT EXISTS idx_entries_topic  ON entries (topic);
CREATE INDEX IF NOT EXISTS idx_entries_applies_to ON entries (applies_to);