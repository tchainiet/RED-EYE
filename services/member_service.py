"""Membership management, searching, registry/audit listings, profile corrections and CSV export."""
from __future__ import annotations

import csv
import io
import sqlite3

from database.database import Database, utcnow
from security.audit import log_event
from security.validation import FIELDS, LABELS, validate_registration
from services.application_service import ConflictError, ServiceError

PAGE_SIZE = 10
STATUS_NAMES = ("none", "active", "suspended", "inactive")


# ---------- overview ----------
def overview(db: Database) -> dict:
    by_member = {r["membership_status"]: r["n"] for r in db.fetchall("SELECT membership_status, COUNT(*) n FROM students GROUP BY 1")}
    by_app = {r["status"]: r["n"] for r in db.fetchall("SELECT status, COUNT(*) n FROM applications GROUP BY 1")}
    return {
        "students": sum(by_member.values()), "active": by_member.get("active", 0),
        "suspended": by_member.get("suspended", 0), "inactive": by_member.get("inactive", 0),
        "pending": by_app.get("pending", 0), "approved": by_app.get("approved", 0) + by_app.get("completed", 0),
        "rejected": by_app.get("rejected", 0), "info_requested": by_app.get("info_requested", 0),
        "flagged": by_app.get("flagged", 0),
    }


# ---------- searching ----------
def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


_STUDENT_SELECT = (
    "SELECT s.id, s.full_name, s.student_number, s.membership_status, s.created_at, r.red_eye_id, "
    "(SELECT da2.username FROM discord_accounts da2 WHERE da2.student_id = s.id ORDER BY da2.id DESC LIMIT 1) AS username, "
    "(SELECT da2.discord_user_id FROM discord_accounts da2 WHERE da2.student_id = s.id ORDER BY da2.id DESC LIMIT 1) AS discord_user_id "
    "FROM students s LEFT JOIN red_eye_ids r ON r.student_id = s.id LEFT JOIN discord_accounts da ON da.student_id = s.id "
)
_MATCH = ("(s.full_name LIKE :like ESCAPE '\\' OR s.student_number LIKE :like ESCAPE '\\' OR r.red_eye_id LIKE :like ESCAPE '\\' "
          "OR da.username LIKE :like ESCAPE '\\' OR CAST(da.discord_user_id AS TEXT) = :exact)")


def search_students(db: Database, query: str, limit: int = PAGE_SIZE, offset: int = 0):
    q = (query or "").strip()
    if not q:
        return [], 0
    args = {"like": _like(q), "exact": q}
    total = db.fetchone("SELECT COUNT(DISTINCT s.id) n FROM students s LEFT JOIN red_eye_ids r ON r.student_id = s.id "
                        "LEFT JOIN discord_accounts da ON da.student_id = s.id WHERE " + _MATCH, args)["n"]
    rows = db.fetchall(_STUDENT_SELECT + "WHERE " + _MATCH + " GROUP BY s.id ORDER BY s.full_name LIMIT :limit OFFSET :offset",
                       {**args, "limit": limit, "offset": offset})
    return rows, total


def resolve_student(db: Database, query: str | None = None, user_id: int | None = None) -> sqlite3.Row:
    """Find exactly one student, or explain why that wasn't possible."""
    if user_id is not None:
        row = db.fetchone(_STUDENT_SELECT + "WHERE da.discord_user_id = ? GROUP BY s.id", (user_id,))
        if row is None:
            raise ServiceError("That person has no student record.")
        return row
    q = (query or "").strip()
    if not q:
        raise ServiceError("Tell me who: a RED EYE ID, student ID number, Discord user ID, name or username.")
    exact = db.fetchall(
        _STUDENT_SELECT + "WHERE upper(r.red_eye_id) = upper(:q) OR s.student_number = :q COLLATE NOCASE "
        "OR CAST(da.discord_user_id AS TEXT) = :q GROUP BY s.id", {"q": q})
    if len(exact) == 1:
        return exact[0]
    rows, total = search_students(db, q, limit=2)
    if total == 0:
        raise ServiceError("No student matches that.")
    if total > 1:
        raise ServiceError(f"{total} students match that. Be more specific (use the RED EYE ID or student ID number).")
    return rows[0]


def student_record(db: Database, student_id: int) -> dict | None:
    student = db.fetchone(_STUDENT_SELECT + "WHERE s.id = ? GROUP BY s.id", (student_id,))
    if student is None:
        return None
    full = db.fetchone("SELECT * FROM students WHERE id = ?", (student_id,))
    return {
        "student": student, "full": full,
        "accounts": db.fetchall("SELECT * FROM discord_accounts WHERE student_id = ? ORDER BY id", (student_id,)),
        "applications": db.fetchall("SELECT reference_number, status, submitted_at, decided_by FROM applications "
                                    "WHERE student_id = ? OR (student_id IS NULL AND 0) ORDER BY id DESC LIMIT 10", (student_id,)),
        "history": db.fetchall("SELECT * FROM member_status_history WHERE student_id = ? ORDER BY id DESC LIMIT 8", (student_id,)),
        "suspensions": db.fetchall("SELECT * FROM suspensions WHERE student_id = ? ORDER BY id DESC LIMIT 5", (student_id,)),
        "rules": db.fetchall("SELECT rules_version, decision, decided_at FROM rules_acceptances WHERE student_id = ? ORDER BY id DESC LIMIT 5",
                             (student_id,)),
    }


def discord_ids(db: Database, student_id: int) -> list[int]:
    return [r["discord_user_id"] for r in db.fetchall(
        "SELECT discord_user_id FROM discord_accounts WHERE student_id = ? AND left_at IS NULL", (student_id,))]


# ---------- listings (all paged) ----------
def applications_page(db: Database, statuses: tuple[str, ...] | None, page: int, per_page: int = PAGE_SIZE):
    where, args = "", []
    if statuses:
        where = "WHERE status IN (" + ",".join("?" * len(statuses)) + ")"
        args = list(statuses)
    total = db.fetchone(f"SELECT COUNT(*) n FROM applications {where}", args)["n"]
    rows = db.fetchall(f"SELECT * FROM applications {where} ORDER BY COALESCE(submitted_at, created_at) DESC LIMIT ? OFFSET ?",
                       args + [per_page, page * per_page])
    return rows, total


def registry_page(db: Database, page: int, status: str | None = None, query: str | None = None, per_page: int = PAGE_SIZE):
    """Students who hold a RED EYE ID."""
    where, args = "WHERE r.red_eye_id IS NOT NULL", {}
    if status and status in STATUS_NAMES:
        where += " AND s.membership_status = :status"
        args["status"] = status
    if query:
        where += " AND (" + _MATCH + ")"
        args.update(like=_like(query.strip()), exact=query.strip())
    base = " FROM students s JOIN red_eye_ids r ON r.student_id = s.id LEFT JOIN discord_accounts da ON da.student_id = s.id " + where
    total = db.fetchone("SELECT COUNT(DISTINCT s.id) n" + base, args)["n"]
    rows = db.fetchall(_STUDENT_SELECT.replace("LEFT JOIN red_eye_ids r", "JOIN red_eye_ids r") + where
                       + " GROUP BY s.id ORDER BY r.issued_at DESC LIMIT :limit OFFSET :offset",
                       {**args, "limit": per_page, "offset": page * per_page})
    return rows, total


def audit_page(db: Database, page: int, event_types: tuple[str, ...] | None = None,
               application_id: int | None = None, student_id: int | None = None, per_page: int = PAGE_SIZE):
    clauses, args = [], []
    if event_types:
        clauses.append("event_type IN (" + ",".join("?" * len(event_types)) + ")")
        args += list(event_types)
    if application_id is not None:
        clauses.append("target_application_id = ?")
        args.append(application_id)
    if student_id is not None:
        clauses.append("target_student_id = ?")
        args.append(student_id)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    total = db.fetchone(f"SELECT COUNT(*) n FROM audit_logs {where}", args)["n"]
    rows = db.fetchall(f"SELECT * FROM audit_logs {where} ORDER BY event_id DESC LIMIT ? OFFSET ?", args + [per_page, page * per_page])
    return rows, total


# ---------- membership actions ----------
def _need_reason(reason: str | None) -> str:
    reason = (reason or "").strip()
    if not reason:
        raise ServiceError("A reason is required.")
    return reason[:500]


def _get_student(conn, student_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    if row is None:
        raise ServiceError("Student record not found.")
    return row


def _change_status(conn, student, new_status: str, admin_id: int, reason: str, action: str | None, event: str) -> None:
    now = utcnow()
    conn.execute("UPDATE students SET membership_status=?, updated_at=? WHERE id=?", (new_status, now, student["id"]))
    conn.execute("INSERT INTO member_status_history(student_id, previous_status, new_status, changed_by, reason, changed_at)"
                 " VALUES(?,?,?,?,?,?)", (student["id"], student["membership_status"], new_status, admin_id, reason, now))
    if action:
        conn.execute("INSERT INTO suspensions(student_id, action, reason, admin_id, created_at) VALUES(?,?,?,?,?)",
                     (student["id"], action, reason, admin_id, now))
    log_event(conn, event, actor_id=admin_id, student_id=student["id"], previous_status=student["membership_status"],
              new_status=new_status, reason=reason)


def suspend_member(db: Database, student_id: int, admin_id: int, reason: str) -> sqlite3.Row:
    reason = _need_reason(reason)
    with db.transaction() as conn:
        student = _get_student(conn, student_id)
        if student["membership_status"] != "active":
            raise ServiceError(f"Only active members can be suspended (this one is {student['membership_status']}).")
        _change_status(conn, student, "suspended", admin_id, reason, "suspend", "member_suspended")
        return _get_student(conn, student_id)


def reinstate_member(db: Database, student_id: int, admin_id: int, reason: str | None = None) -> sqlite3.Row:
    reason = (reason or "Reinstated by an administrator").strip()[:500]
    with db.transaction() as conn:
        student = _get_student(conn, student_id)
        if student["membership_status"] != "suspended":
            raise ServiceError(f"Only suspended members can be reinstated (this one is {student['membership_status']}).")
        _change_status(conn, student, "active", admin_id, reason, "reinstate", "member_reinstated")
        return _get_student(conn, student_id)


def revoke_member(db: Database, student_id: int, admin_id: int, reason: str) -> sqlite3.Row:
    """Marks membership inactive. The RED EYE ID, records, applications and audit trail all stay."""
    reason = _need_reason(reason)
    with db.transaction() as conn:
        student = _get_student(conn, student_id)
        if student["membership_status"] not in ("active", "suspended"):
            raise ServiceError(f"Only active or suspended members can be removed (this one is {student['membership_status']}).")
        _change_status(conn, student, "inactive", admin_id, reason, "revoke", "member_revoked")
        return _get_student(conn, student_id)


# ---------- correcting student information ----------
def _apply_edit(conn, student_id: int, admin_id: int, changes: dict, reason: str, email_domain: str | None) -> sqlite3.Row:
    student = _get_student(conn, student_id)
    unknown = set(changes) - set(FIELDS)
    if unknown:
        raise ServiceError("That field can't be edited.")
    merged = {f: student[f] for f in FIELDS}
    merged.update(changes)
    cleaned, errors = validate_registration(merged, email_domain)
    if errors:
        raise ServiceError(" ".join(errors.values()))
    diff = {f: (student[f], cleaned[f]) for f in FIELDS if f in changes and cleaned[f] != student[f]}
    if not diff:
        raise ServiceError("That's already the current value; nothing to change.")
    sets = ", ".join(f"{f} = ?" for f in diff)
    try:
        conn.execute(f"UPDATE students SET {sets}, updated_at = ? WHERE id = ?", [v[1] for v in diff.values()] + [utcnow(), student_id])
    except sqlite3.IntegrityError as exc:
        raise ConflictError("Another student already uses that student ID number or school email.") from exc
    detail = "; ".join(f"{LABELS[f]}: {old} -> {new}" for f, (old, new) in diff.items())[:480]
    log_event(conn, "profile_modified", actor_id=admin_id, student_id=student_id, details=detail, reason=reason)
    return _get_student(conn, student_id)


def edit_student(db: Database, student_id: int, admin_id: int, changes: dict, reason: str, email_domain: str | None = None):
    reason = _need_reason(reason)
    with db.transaction() as conn:
        return _apply_edit(conn, student_id, admin_id, changes, reason, email_domain)


def create_change_request(db: Database, user_id: int, field: str, value: str, email_domain: str | None = None) -> sqlite3.Row:
    if field not in FIELDS:
        raise ServiceError("That field can't be changed this way.")
    with db.transaction() as conn:
        student = conn.execute("SELECT s.* FROM students s JOIN discord_accounts da ON da.student_id = s.id "
                               "WHERE da.discord_user_id = ?", (user_id,)).fetchone()
        if student is None:
            raise ServiceError("You don't have a registered profile yet.")
        merged = {f: student[f] for f in FIELDS}
        merged[field] = value
        cleaned, errors = validate_registration(merged, email_domain)
        if errors:
            raise ServiceError(" ".join(errors.values()))
        if cleaned[field] == student[field]:
            raise ServiceError("That's already what's on file.")
        pending = conn.execute("SELECT COUNT(*) n FROM profile_change_requests WHERE student_id=? AND status='pending'",
                               (student["id"],)).fetchone()["n"]
        if pending >= 3:
            raise ServiceError("You already have 3 correction requests waiting. Please wait for an administrator.")
        cur = conn.execute("INSERT INTO profile_change_requests(student_id, field_name, old_value, requested_value, status, requested_at)"
                           " VALUES(?,?,?,?, 'pending', ?)", (student["id"], field, student[field], cleaned[field], utcnow()))
        log_event(conn, "profile_change_requested", actor_id=user_id, student_id=student["id"], details=f"field: {LABELS[field]}")
        return conn.execute("SELECT * FROM profile_change_requests WHERE id=?", (cur.lastrowid,)).fetchone()


def get_change_request(db: Database, request_id: int):
    return db.fetchone("SELECT * FROM profile_change_requests WHERE id = ?", (request_id,))


def get_change_by_message(db: Database, message_id: int):
    return db.fetchone("SELECT * FROM profile_change_requests WHERE review_message_id = ?", (message_id,))


def set_change_message(db: Database, request_id: int, message_id: int) -> None:
    with db.transaction() as conn:
        conn.execute("UPDATE profile_change_requests SET review_message_id=? WHERE id=?", (message_id, request_id))


def resolve_change_request(db: Database, request_id: int, admin_id: int, approve: bool, note: str | None = None,
                           email_domain: str | None = None) -> sqlite3.Row:
    with db.transaction() as conn:
        req = conn.execute("SELECT * FROM profile_change_requests WHERE id=?", (request_id,)).fetchone()
        if req is None:
            raise ServiceError("Request not found.")
        if req["status"] != "pending":
            raise ServiceError(f"This request was already {req['status']}.")
        if approve:
            _apply_edit(conn, req["student_id"], admin_id, {req["field_name"]: req["requested_value"]},
                        "Approved student correction request", email_domain)
        conn.execute("UPDATE profile_change_requests SET status=?, reviewed_by=?, reviewed_at=?, review_note=? WHERE id=?",
                     ("approved" if approve else "rejected", admin_id, utcnow(), (note or "")[:300], request_id))
        log_event(conn, "profile_change_resolved", actor_id=admin_id, student_id=req["student_id"],
                  new_status="approved" if approve else "rejected", details=f"field: {LABELS[req['field_name']]}", reason=note)
        return conn.execute("SELECT * FROM profile_change_requests WHERE id=?", (request_id,)).fetchone()


# ---------- CSV export ----------
BASIC_COLUMNS = ["RED EYE ID", "Full Legal Name", "Grade Level", "Section", "Membership Status", "Registration Date"]
DETAILED_COLUMNS = ["RED EYE ID", "Full Legal Name", "Student ID Number", "Grade Level", "Section", "School Email",
                    "Discord Username", "Discord User ID", "Application Status", "Registration Date", "Approval Date",
                    "Approving Administrator", "Membership Status", "Rules Version Accepted"]


def _safe(value) -> str:
    """Stop spreadsheet programs from running a cell as a formula."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def export_csv(db: Database, detailed: bool = False) -> tuple[str, int]:
    rows = db.fetchall(
        "SELECT s.*, r.red_eye_id, "
        "(SELECT da.username FROM discord_accounts da WHERE da.student_id = s.id ORDER BY da.id DESC LIMIT 1) AS username, "
        "(SELECT da.discord_user_id FROM discord_accounts da WHERE da.student_id = s.id ORDER BY da.id DESC LIMIT 1) AS duid, "
        "(SELECT a.status FROM applications a WHERE a.student_id = s.id ORDER BY a.id DESC LIMIT 1) AS app_status, "
        "(SELECT a.decided_at FROM applications a WHERE a.student_id = s.id AND a.decided_by IS NOT NULL ORDER BY a.id ASC LIMIT 1) AS approved_at, "
        "(SELECT a.decided_by FROM applications a WHERE a.student_id = s.id AND a.decided_by IS NOT NULL ORDER BY a.id ASC LIMIT 1) AS approved_by, "
        "(SELECT ra.rules_version FROM rules_acceptances ra WHERE ra.student_id = s.id AND ra.decision='agreed' ORDER BY ra.id DESC LIMIT 1) AS rules_version "
        "FROM students s LEFT JOIN red_eye_ids r ON r.student_id = s.id ORDER BY s.full_name")
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(DETAILED_COLUMNS if detailed else BASIC_COLUMNS)
    for s in rows:
        if detailed:
            values = [s["red_eye_id"], s["full_name"], s["student_number"], s["grade_level"], s["section"], s["school_email"],
                      s["username"], s["duid"], s["app_status"], s["created_at"], s["approved_at"], s["approved_by"],
                      s["membership_status"], s["rules_version"]]
        else:
            values = [s["red_eye_id"], s["full_name"], s["grade_level"], s["section"], s["membership_status"], s["created_at"]]
        writer.writerow([_safe(v) for v in values])
    return out.getvalue(), len(rows)
