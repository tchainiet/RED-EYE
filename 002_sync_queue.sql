-- Retry queue for Google Sheets synchronization (used in Phase 5).
-- Added as its own migration to prove the upgrade path works on an existing database.
CREATE TABLE sheets_sync_queue (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL REFERENCES students(id),
    reason     TEXT,
    attempts   INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (student_id)
);
