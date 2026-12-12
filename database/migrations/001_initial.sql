-- RED EYE initial schema. All timestamps are ISO-8601 UTC text.

-- 1. Students: one row per real student identity (never deleted, never duplicated)
CREATE TABLE students (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name       TEXT NOT NULL,
    student_number  TEXT NOT NULL UNIQUE COLLATE NOCASE,
    grade_level     TEXT NOT NULL,
    section         TEXT NOT NULL,
    school_email    TEXT NOT NULL UNIQUE COLLATE NOCASE,
    membership_status TEXT NOT NULL DEFAULT 'none'
        CHECK (membership_status IN ('none','active','suspended','inactive')),
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

-- 2. Discord accounts
CREATE TABLE discord_accounts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    discord_user_id INTEGER NOT NULL UNIQUE,
    username        TEXT NOT NULL,
    student_id      INTEGER REFERENCES students(id),
    first_seen_at   TEXT NOT NULL,
    last_joined_at  TEXT,
    left_at         TEXT
);

-- 3. Applications (history is kept; one open application per Discord account)
CREATE TABLE applications (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    reference_number TEXT NOT NULL UNIQUE,
    discord_user_id  INTEGER NOT NULL,
    student_id       INTEGER REFERENCES students(id),
    full_name        TEXT,
    student_number   TEXT,
    grade_level      TEXT,
    section          TEXT,
    school_email     TEXT,
    discord_username TEXT,
    status           TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft','pending','info_requested','flagged','approved',
                          'rejected','cancelled','rules_declined','completed')),
    submitted_at     TEXT,
    decided_by       INTEGER,
    decided_at       TEXT,
    decision_reason  TEXT,
    flag_reason      TEXT,
    info_request     TEXT,
    review_message_id INTEGER,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
-- Prevents multiple simultaneous applications from one Discord account
CREATE UNIQUE INDEX idx_one_open_application
    ON applications(discord_user_id)
    WHERE status IN ('draft','pending','info_requested','flagged','approved');
CREATE INDEX idx_applications_status ON applications(status);
CREATE INDEX idx_applications_student ON applications(student_id);

-- 4. RED EYE identification records (permanent, never reassigned)
CREATE TABLE red_eye_ids (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    red_eye_id     TEXT NOT NULL UNIQUE CHECK (red_eye_id GLOB 'RE-[0-9]*'),
    student_id     INTEGER NOT NULL UNIQUE REFERENCES students(id),
    application_id INTEGER REFERENCES applications(id),
    issued_at      TEXT NOT NULL
);

-- 5a. Versioned rules and regulations
CREATE TABLE rules_versions (
    version             TEXT PRIMARY KEY,
    content             TEXT NOT NULL,
    is_current          INTEGER NOT NULL DEFAULT 0 CHECK (is_current IN (0,1)),
    requires_acceptance INTEGER NOT NULL DEFAULT 0 CHECK (requires_acceptance IN (0,1)),
    created_by          INTEGER,
    created_at          TEXT NOT NULL
);
CREATE UNIQUE INDEX idx_one_current_rules ON rules_versions(is_current) WHERE is_current = 1;

-- 5b. Rules acceptance records
CREATE TABLE rules_acceptances (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id      INTEGER REFERENCES students(id),
    application_id  INTEGER REFERENCES applications(id),
    discord_user_id INTEGER NOT NULL,
    rules_version   TEXT NOT NULL REFERENCES rules_versions(version),
    decision        TEXT NOT NULL CHECK (decision IN ('agreed','disagreed')),
    decided_at      TEXT NOT NULL
);

-- 6. Administrative / audit log (append-only, enforced by triggers below)
CREATE TABLE audit_logs (
    event_id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type            TEXT NOT NULL,
    actor_discord_id      INTEGER,
    target_student_id     INTEGER,
    target_application_id INTEGER,
    previous_status       TEXT,
    new_status            TEXT,
    details               TEXT,
    reason                TEXT,
    created_at            TEXT NOT NULL
);
CREATE INDEX idx_audit_created ON audit_logs(created_at);
CREATE INDEX idx_audit_type ON audit_logs(event_type);

CREATE TRIGGER audit_logs_no_update BEFORE UPDATE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;
CREATE TRIGGER audit_logs_no_delete BEFORE DELETE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;

-- 7. Member status history
CREATE TABLE member_status_history (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id      INTEGER NOT NULL REFERENCES students(id),
    previous_status TEXT,
    new_status      TEXT NOT NULL,
    changed_by      INTEGER,
    reason          TEXT,
    changed_at      TEXT NOT NULL
);

-- 8. Profile change requests
CREATE TABLE profile_change_requests (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id      INTEGER NOT NULL REFERENCES students(id),
    field_name      TEXT NOT NULL,
    old_value       TEXT,
    requested_value TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','approved','rejected')),
    requested_at    TEXT NOT NULL,
    reviewed_by     INTEGER,
    reviewed_at     TEXT,
    review_note     TEXT
);

-- 9. Suspensions and reinstatements
CREATE TABLE suspensions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id  INTEGER NOT NULL REFERENCES students(id),
    action      TEXT NOT NULL CHECK (action IN ('suspend','reinstate','revoke')),
    reason      TEXT,
    admin_id    INTEGER NOT NULL,
    created_at  TEXT NOT NULL
);

-- 10. System configuration (key/value)
CREATE TABLE system_config (
    key        TEXT PRIMARY KEY,
    value      TEXT,
    updated_by INTEGER,
    updated_at TEXT NOT NULL
);

-- 11. Application documents (school ID photos; file deleted after final decision)
CREATE TABLE application_documents (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    drive_file_id  TEXT,
    original_name  TEXT,
    mime_type      TEXT,
    uploaded_at    TEXT NOT NULL,
    delete_after   TEXT,
    deleted_at     TEXT,
    status         TEXT NOT NULL DEFAULT 'stored'
        CHECK (status IN ('stored','deleted','delete_failed','missing'))
);
CREATE INDEX idx_documents_application ON application_documents(application_id);

-- 12. Backup history
CREATE TABLE backup_history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    file_name  TEXT NOT NULL,
    size_bytes INTEGER,
    reason     TEXT,
    status     TEXT NOT NULL CHECK (status IN ('ok','failed')),
    detail     TEXT,
    created_by INTEGER,
    created_at TEXT NOT NULL
);
