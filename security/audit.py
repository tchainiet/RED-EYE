"""Audit logging. The audit_logs table is append-only (enforced by database triggers).

Never pass passwords, tokens, credentials or ID-document contents as `details`.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from database.database import Database, utcnow

EVENT_TYPES = {
    "member_joined", "application_submitted", "application_approved", "application_rejected",
    "information_requested", "application_flagged", "rules_agreed", "rules_disagreed",
    "id_generated", "member_suspended", "member_reinstated", "member_revoked", "member_left",
    "profile_modified", "settings_changed", "backup_created", "backup_restored",
    "sync_completed", "sync_failed", "setup_run", "document_deleted", "roles_overridden",
    "application_cancelled", "application_resubmitted", "id_viewed", "rules_published",
    "profile_change_requested", "profile_change_resolved", "export_created",
}


def log_event(
    conn: sqlite3.Connection,
    event_type: str,
    *,
    actor_id: int | None = None,
    student_id: int | None = None,
    application_id: int | None = None,
    previous_status: str | None = None,
    new_status: str | None = None,
    details: str | None = None,
    reason: str | None = None,
) -> int:
    """Write an audit entry inside an existing transaction (so it commits or rolls back with the action)."""
    if event_type not in EVENT_TYPES:
        raise ValueError(f"Unknown audit event type: {event_type}")
    cur = conn.execute(
        "INSERT INTO audit_logs(event_type, actor_discord_id, target_student_id, target_application_id,"
        " previous_status, new_status, details, reason, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (event_type, actor_id, student_id, application_id, previous_status, new_status,
         details, reason, utcnow()),
    )
    return int(cur.lastrowid)


def log_standalone(db: Database, event_type: str, **kwargs: Any) -> int:
    """Write an audit entry in its own transaction."""
    with db.transaction() as conn:
        return log_event(conn, event_type, **kwargs)
