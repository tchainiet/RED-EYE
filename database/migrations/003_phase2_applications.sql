-- Phase 2: where uploaded ID photos live (until the Google Drive phase) and revision history.
ALTER TABLE application_documents ADD COLUMN storage TEXT NOT NULL DEFAULT 'local';
ALTER TABLE application_documents ADD COLUMN local_path TEXT;

-- Every time an applicant edits details after an information request, the previous version is kept here.
CREATE TABLE application_revisions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    snapshot       TEXT NOT NULL,
    note           TEXT,
    created_at     TEXT NOT NULL
);
CREATE INDEX idx_revisions_application ON application_revisions(application_id);
