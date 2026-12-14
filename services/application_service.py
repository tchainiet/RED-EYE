"""Application workflow: all state changes happen here, inside database transactions,
with an audit entry for every decision. No Discord code lives in this file.
"""
from __future__ import annotations

import json
import logging
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from database.database import Database, utcnow
from security.audit import log_event

log = logging.getLogger("redeye.applications")

OPEN_STATUSES = ("draft", "pending", "info_requested", "flagged", "approved")
_OPEN_SQL = ",".join(f"'{s}'" for s in OPEN_STATUSES)
FIELDS = ("full_name", "student_number", "grade_level", "section", "school_email")
_REF_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class ServiceError(Exception):
    """A problem the user/admin should be told about in plain words."""


class NotReady(ServiceError):
    def __init__(self, missing: str):
        super().__init__(f"Application is missing: {missing}.")
        self.missing = missing


class AlreadyDecided(ServiceError):
    def __init__(self, status: str):
        super().__init__(f"This application is already **{status.replace('_', ' ')}**, so that action isn't available.")
        self.status = status


class ConflictError(ServiceError):
    pass


@dataclass
class SubmitResult:
    application: sqlite3.Row
    flag_reason: str | None
    resubmission: bool


# ---------- helpers ----------
def _get(conn: sqlite3.Connection, app_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
    if row is None:
        raise ServiceError("Application not found.")
    return row


def _require(conn, app_id: int, allowed: tuple[str, ...]) -> sqlite3.Row:
    app = _get(conn, app_id)
    if app["status"] not in allowed:
        raise AlreadyDecided(app["status"])
    return app


def _new_reference(conn) -> str:
    for _ in range(50):
        ref = "APP-" + "".join(secrets.choice(_REF_ALPHABET) for _ in range(8))
        if conn.execute("SELECT 1 FROM applications WHERE reference_number=?", (ref,)).fetchone() is None:
            return ref
    raise ServiceError("Could not generate a reference number. Please try again.")


def _snapshot(conn, app: sqlite3.Row, note: str) -> None:
    data = {f: app[f] for f in FIELDS}
    data.update(status=app["status"], submitted_at=app["submitted_at"], info_request=app["info_request"])
    conn.execute(
        "INSERT INTO application_revisions(application_id, snapshot, note, created_at) VALUES(?,?,?,?)",
        (app["id"], json.dumps(data), note, utcnow()),
    )


def _schedule_documents(conn, app_id: int, grace_hours: int, now: str) -> None:
    """After a final decision the ID photo is deleted once the grace window passes."""
    when = (datetime.fromisoformat(now) + timedelta(hours=grace_hours)).isoformat(timespec="seconds")
    conn.execute(
        "UPDATE application_documents SET delete_after=? WHERE application_id=? AND status='stored' AND delete_after IS NULL",
        (when, app_id),
    )


def _duplicate_reason(conn, app: sqlite3.Row) -> str | None:
    number, email, uid = app["student_number"], app["school_email"], app["discord_user_id"]
    row = conn.execute(
        "SELECT s.id FROM students s JOIN red_eye_ids r ON r.student_id = s.id "
        "WHERE (s.student_number = ? OR s.school_email = ?) AND s.membership_status IN ('active','suspended') "
        "AND NOT EXISTS (SELECT 1 FROM discord_accounts da WHERE da.student_id = s.id AND da.discord_user_id = ?)",
        (number, email, uid),
    ).fetchone()
    if row:
        return "This student ID number or email already belongs to an active member using a different Discord account."
    other = conn.execute(
        "SELECT reference_number FROM applications WHERE id != ? AND discord_user_id != ? "
        "AND status IN ('pending','flagged','info_requested','approved') "
        "AND (student_number = ? COLLATE NOCASE OR school_email = ? COLLATE NOCASE)",
        (app["id"], uid, number, email),
    ).fetchone()
    if other:
        return f"Another open application ({other['reference_number']}) uses the same student ID number or email."
    return None


def _link_student(conn, app: sqlite3.Row, now: str) -> tuple[int, bool]:
    """Find the existing student record or create one. Returns (student_id, returning)."""
    student = conn.execute("SELECT * FROM students WHERE student_number = ?", (app["student_number"],)).fetchone()
    if student:
        clash = conn.execute(
            "SELECT id FROM students WHERE school_email = ? AND id != ?", (app["school_email"], student["id"])
        ).fetchone()
        if clash:
            raise ConflictError("This school email already belongs to a different student record. "
                                "Request corrections or flag the application.")
        conn.execute("UPDATE students SET grade_level=?, section=?, updated_at=? WHERE id=?",
                     (app["grade_level"], app["section"], now, student["id"]))
        return student["id"], True
    clash = conn.execute("SELECT id FROM students WHERE school_email = ?", (app["school_email"],)).fetchone()
    if clash:
        raise ConflictError("This school email already belongs to a student with a different ID number. "
                            "Request corrections or flag the application.")
    cur = conn.execute(
        "INSERT INTO students(full_name, student_number, grade_level, section, school_email, created_at, updated_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (app["full_name"], app["student_number"], app["grade_level"], app["section"], app["school_email"], now, now),
    )
    return int(cur.lastrowid), False


def _upsert_account(conn, user_id: int, username: str | None, student_id: int | None, now: str) -> None:
    row = conn.execute("SELECT id FROM discord_accounts WHERE discord_user_id=?", (user_id,)).fetchone()
    if row:
        conn.execute("UPDATE discord_accounts SET username=COALESCE(?, username), student_id=COALESCE(?, student_id) WHERE id=?",
                     (username, student_id, row["id"]))
    else:
        conn.execute("INSERT INTO discord_accounts(discord_user_id, username, student_id, first_seen_at) VALUES(?,?,?,?)",
                     (user_id, username or "unknown", student_id, now))


# ---------- reads ----------
def get_application(db: Database, app_id: int) -> sqlite3.Row | None:
    return db.fetchone("SELECT * FROM applications WHERE id = ?", (app_id,))


def get_by_review_message(db: Database, message_id: int) -> sqlite3.Row | None:
    return db.fetchone("SELECT * FROM applications WHERE review_message_id = ?", (message_id,))


def get_by_reference(db: Database, reference: str) -> sqlite3.Row | None:
    return db.fetchone("SELECT * FROM applications WHERE reference_number = ?", (reference,))


def get_open_application(db: Database, user_id: int) -> sqlite3.Row | None:
    return db.fetchone(f"SELECT * FROM applications WHERE discord_user_id=? AND status IN ({_OPEN_SQL})", (user_id,))


def get_latest_application(db: Database, user_id: int) -> sqlite3.Row | None:
    return db.fetchone("SELECT * FROM applications WHERE discord_user_id=? ORDER BY id DESC LIMIT 1", (user_id,))


def get_document(db: Database, app_id: int) -> sqlite3.Row | None:
    return db.fetchone(
        "SELECT * FROM application_documents WHERE application_id=? ORDER BY id DESC LIMIT 1", (app_id,))


def get_stored_document(db: Database, app_id: int) -> sqlite3.Row | None:
    return db.fetchone(
        "SELECT * FROM application_documents WHERE application_id=? AND status='stored' ORDER BY id DESC LIMIT 1", (app_id,))


def revision_count(db: Database, app_id: int) -> int:
    return db.fetchone("SELECT COUNT(*) n FROM application_revisions WHERE application_id=?", (app_id,))["n"]


def list_unposted_reviews(db: Database) -> list[sqlite3.Row]:
    return db.fetchall("SELECT * FROM applications WHERE status IN ('pending','flagged','info_requested') "
                       "AND review_message_id IS NULL")


def set_review_message(db: Database, app_id: int, message_id: int) -> None:
    with db.transaction() as conn:
        conn.execute("UPDATE applications SET review_message_id=? WHERE id=?", (message_id, app_id))


# ---------- applicant actions ----------
def save_details(db: Database, user_id: int, username: str, values: dict) -> sqlite3.Row:
    """Create the draft (or update it / correct it after an information request)."""
    now = utcnow()
    with db.transaction() as conn:
        app = conn.execute(f"SELECT * FROM applications WHERE discord_user_id=? AND status IN ({_OPEN_SQL})",
                           (user_id,)).fetchone()
        if app is None:
            cur = conn.execute(
                "INSERT INTO applications(reference_number, discord_user_id, discord_username, full_name, student_number,"
                " grade_level, section, school_email, status, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?, 'draft', ?, ?)",
                (_new_reference(conn), user_id, username, *(values[f] for f in FIELDS), now, now),
            )
            app_id = int(cur.lastrowid)
        else:
            if app["status"] not in ("draft", "info_requested"):
                raise ServiceError("This application can no longer be edited.")
            if app["status"] == "info_requested":
                _snapshot(conn, app, "Details replaced after an information request")
            conn.execute(
                "UPDATE applications SET full_name=?, student_number=?, grade_level=?, section=?, school_email=?,"
                " discord_username=?, updated_at=? WHERE id=?",
                (*(values[f] for f in FIELDS), username, now, app["id"]),
            )
            app_id = app["id"]
        return _get(conn, app_id)


def attach_document(db: Database, app_id: int, user_id: int, local_path: str, original_name: str, mime: str) -> None:
    now = utcnow()
    with db.transaction() as conn:
        app = _get(conn, app_id)
        if app["discord_user_id"] != user_id:
            raise ServiceError("This application belongs to another account.")
        if app["status"] not in ("draft", "info_requested"):
            raise ServiceError("You can't change the ID photo at this stage.")
        # Replaced photos are removed by the cleanup sweep right away.
        conn.execute("UPDATE application_documents SET delete_after=? WHERE application_id=? AND status='stored' "
                     "AND delete_after IS NULL", (now, app_id))
        conn.execute(
            "INSERT INTO application_documents(application_id, original_name, mime_type, uploaded_at, status, storage, local_path)"
            " VALUES(?,?,?,?, 'stored', 'local', ?)", (app_id, original_name[:120], mime, now, local_path))


def submit_application(db: Database, app_id: int, user_id: int) -> SubmitResult:
    with db.transaction() as conn:
        app = _get(conn, app_id)
        if app["discord_user_id"] != user_id:
            raise ServiceError("This application belongs to another account.")
        if app["status"] not in ("draft", "info_requested"):
            raise ServiceError("This application has already been submitted.")
        if any(not app[f] for f in FIELDS):
            raise NotReady("your details")
        doc = conn.execute("SELECT id FROM application_documents WHERE application_id=? AND status='stored' "
                           "AND delete_after IS NULL", (app_id,)).fetchone()
        if doc is None:
            raise NotReady("your school ID photo")
        resubmission = app["status"] == "info_requested"
        reason = _duplicate_reason(conn, app)
        new_status = "flagged" if reason else "pending"
        now = utcnow()
        conn.execute(
            "UPDATE applications SET status=?, submitted_at=COALESCE(submitted_at, ?), flag_reason=COALESCE(?, flag_reason),"
            " updated_at=? WHERE id=?", (new_status, now, reason, now, app_id))
        log_event(conn, "application_resubmitted" if resubmission else "application_submitted", actor_id=user_id,
                  application_id=app_id, previous_status=app["status"], new_status=new_status,
                  details=f"reference {app['reference_number']}")
        if reason:
            log_event(conn, "application_flagged", application_id=app_id, previous_status=app["status"],
                      new_status="flagged", details="automatic duplicate check", reason=reason)
        return SubmitResult(_get(conn, app_id), reason, resubmission)


def cancel_application(db: Database, app_id: int, actor_id: int | None, reason: str, grace_hours: int = 24) -> sqlite3.Row:
    with db.transaction() as conn:
        app = _require(conn, app_id, OPEN_STATUSES)
        _cancel(conn, app, actor_id, reason, grace_hours)
        return _get(conn, app_id)


def _cancel(conn, app: sqlite3.Row, actor_id: int | None, reason: str, grace_hours: int) -> None:
    now = utcnow()
    conn.execute("UPDATE applications SET status='cancelled', decided_at=?, decision_reason=?, updated_at=? WHERE id=?",
                 (now, reason, now, app["id"]))
    _schedule_documents(conn, app["id"], grace_hours, now)
    log_event(conn, "application_cancelled", actor_id=actor_id, student_id=app["student_id"], application_id=app["id"],
              previous_status=app["status"], new_status="cancelled", reason=reason)


# ---------- administrator decisions ----------
def approve(db: Database, app_id: int, admin_id: int, grace_hours: int = 24) -> tuple[sqlite3.Row, bool]:
    """Returns (application, returning_student)."""
    with db.transaction() as conn:
        app = _require(conn, app_id, ("pending", "flagged"))
        now = utcnow()
        student_id, returning = _link_student(conn, app, now)
        conn.execute("UPDATE applications SET status='approved', decided_by=?, decided_at=?, student_id=?, updated_at=? WHERE id=?",
                     (admin_id, now, student_id, now, app_id))
        _upsert_account(conn, app["discord_user_id"], app["discord_username"], student_id, now)
        _schedule_documents(conn, app_id, grace_hours, now)
        log_event(conn, "application_approved", actor_id=admin_id, student_id=student_id, application_id=app_id,
                  previous_status=app["status"], new_status="approved",
                  details="returning student (existing record)" if returning else "new student record created")
        return _get(conn, app_id), returning


def reject(db: Database, app_id: int, admin_id: int, reason: str, grace_hours: int = 24) -> sqlite3.Row:
    reason = (reason or "").strip()
    if not reason:
        raise ServiceError("A rejection reason is required.")
    with db.transaction() as conn:
        app = _require(conn, app_id, ("pending", "flagged"))
        now = utcnow()
        conn.execute("UPDATE applications SET status='rejected', decided_by=?, decided_at=?, decision_reason=?, updated_at=? WHERE id=?",
                     (admin_id, now, reason, now, app_id))
        _schedule_documents(conn, app_id, grace_hours, now)
        log_event(conn, "application_rejected", actor_id=admin_id, application_id=app_id,
                  previous_status=app["status"], new_status="rejected", reason=reason)
        return _get(conn, app_id)


def request_information(db: Database, app_id: int, admin_id: int, message: str) -> sqlite3.Row:
    message = (message or "").strip()
    if not message:
        raise ServiceError("Say what information is missing or incorrect.")
    with db.transaction() as conn:
        app = _require(conn, app_id, ("pending", "flagged"))
        now = utcnow()
        _snapshot(conn, app, "Snapshot at the time information was requested")
        conn.execute("UPDATE applications SET status='info_requested', info_request=?, updated_at=? WHERE id=?",
                     (message, now, app_id))
        log_event(conn, "information_requested", actor_id=admin_id, application_id=app_id,
                  previous_status=app["status"], new_status="info_requested", reason=message)
        return _get(conn, app_id)


def flag(db: Database, app_id: int, admin_id: int, reason: str) -> sqlite3.Row:
    reason = (reason or "").strip()
    if not reason:
        raise ServiceError("A reason for flagging is required.")
    with db.transaction() as conn:
        app = _require(conn, app_id, ("pending", "info_requested"))
        now = utcnow()
        conn.execute("UPDATE applications SET status='flagged', flag_reason=?, updated_at=? WHERE id=?", (reason, now, app_id))
        log_event(conn, "application_flagged", actor_id=admin_id, application_id=app_id,
                  previous_status=app["status"], new_status="flagged", reason=reason)
        return _get(conn, app_id)


# ---------- joins / leaves ----------
def record_join(db: Database, user_id: int, username: str) -> None:
    now = utcnow()
    with db.transaction() as conn:
        row = conn.execute("SELECT id FROM discord_accounts WHERE discord_user_id=?", (user_id,)).fetchone()
        if row:
            conn.execute("UPDATE discord_accounts SET username=?, last_joined_at=?, left_at=NULL WHERE id=?",
                         (username, now, row["id"]))
        else:
            conn.execute("INSERT INTO discord_accounts(discord_user_id, username, first_seen_at, last_joined_at) VALUES(?,?,?,?)",
                         (user_id, username, now, now))
        log_event(conn, "member_joined", actor_id=user_id, details="joined the server")


def record_leave(db: Database, user_id: int, grace_hours: int = 24) -> sqlite3.Row | None:
    """Returns the application that was cancelled because the person left, if any."""
    now = utcnow()
    cancelled = None
    with db.transaction() as conn:
        acct = conn.execute("SELECT * FROM discord_accounts WHERE discord_user_id=?", (user_id,)).fetchone()
        if acct:
            conn.execute("UPDATE discord_accounts SET left_at=? WHERE id=?", (now, acct["id"]))
        student_id = acct["student_id"] if acct else None
        app = conn.execute(f"SELECT * FROM applications WHERE discord_user_id=? AND status IN ({_OPEN_SQL})", (user_id,)).fetchone()
        if app:
            _cancel(conn, app, None, "Applicant left the server", grace_hours)
            cancelled = _get(conn, app["id"])
            student_id = student_id or app["student_id"]
        if student_id:
            student = conn.execute("SELECT * FROM students WHERE id=?", (student_id,)).fetchone()
            if student and student["membership_status"] in ("active", "suspended"):
                conn.execute("UPDATE students SET membership_status='inactive', updated_at=? WHERE id=?", (now, student_id))
                conn.execute("INSERT INTO member_status_history(student_id, previous_status, new_status, reason, changed_at)"
                             " VALUES(?,?,?,?,?)", (student_id, student["membership_status"], "inactive", "Left the server", now))
        log_event(conn, "member_left", actor_id=user_id, student_id=student_id, details="left the server")
    return cancelled


# ---------- ID photo retention ----------
def sweep_expired_documents(db: Database, vault, now: str | None = None) -> int:
    """Delete ID photos whose retention window has passed. Failed deletions are retried next time."""
    now = now or utcnow()
    rows = db.fetchall("SELECT * FROM application_documents WHERE status IN ('stored','delete_failed') "
                       "AND delete_after IS NOT NULL AND delete_after <= ?", (now,))
    deleted = 0
    for row in rows:
        ok = True
        try:
            if row["local_path"]:
                vault.delete(row["local_path"])
        except Exception:  # noqa: BLE001 - keep going, retry later
            ok = False
            log.exception("Could not delete ID photo for document %s", row["id"])
        with db.transaction() as conn:
            if ok:
                conn.execute("UPDATE application_documents SET status='deleted', deleted_at=? WHERE id=?", (utcnow(), row["id"]))
                log_event(conn, "document_deleted", application_id=row["application_id"],
                          details=f"ID photo (document {row['id']}) deleted per retention rule")
                deleted += 1
            else:
                conn.execute("UPDATE application_documents SET status='delete_failed' WHERE id=?", (row["id"],))
    return deleted
