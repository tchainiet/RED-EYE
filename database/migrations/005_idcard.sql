-- Member profile photos (used only to build the member's ID card) and a one-time purge of school ID photos,
-- which RED EYE no longer collects.
CREATE TABLE member_photos (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id  INTEGER NOT NULL UNIQUE REFERENCES students(id),
    local_path  TEXT,
    mime_type   TEXT,
    uploaded_at TEXT NOT NULL,
    deleted_at  TEXT,
    status      TEXT NOT NULL DEFAULT 'stored' CHECK (status IN ('stored','deleted'))
);

UPDATE application_documents SET delete_after = '2000-01-01T00:00:00+00:00'
 WHERE status = 'stored' AND (delete_after IS NULL OR delete_after > '2000-01-01T00:00:00+00:00');
