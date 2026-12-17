"""Rules and Regulations, RED EYE ID generation and final admission.

A RED EYE ID is only ever issued by `complete_admission`, which requires an approved application
AND an explicit "I agree" to the current rules, all inside one database transaction.
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass

from database.database import Database, utcnow
from security.audit import log_event
from services.application_service import AlreadyDecided, ServiceError, _get

ID_DIGITS = 8  # 90 million possible IDs; plenty for a school club, and random so it reveals no order
VERSION_RE = re.compile(r"^v\d{1,3}(\.\d{1,3}){0,2}$")
MAX_RULES_CHARS = 3800  # keeps the whole document inside one Discord message

DEFAULT_RULES = (
    "**Placeholder rules.** These are temporary Rules and Regulations so RED EYE can be tested.\n\n"
    "An administrator must replace them with the club's official rules using **/rules publish** "
    "before real students are admitted.\n\n"
    "1. Be respectful to every member.\n2. Use the correct channels.\n3. Follow the school's code of conduct."
)


class RulesChanged(ServiceError):
    """The person read an older version; they must be shown the current one."""


@dataclass
class AdmissionResult:
    student_id: int
    red_eye_id: str
    new_id: bool
    rules_version: str
    reference: str


def _random_candidate() -> str:
    low = 10 ** (ID_DIGITS - 1)
    return "RE-" + str(low + secrets.randbelow(9 * low))  # cryptographically secure, no leading zero


# ---------- rules versions ----------
def ensure_default_rules(db: Database) -> None:
    with db.transaction() as conn:
        if conn.execute("SELECT 1 FROM rules_versions").fetchone() is None:
            conn.execute("INSERT INTO rules_versions(version, content, is_current, requires_acceptance, created_by, created_at)"
                         " VALUES('v1.0', ?, 1, 0, NULL, ?)", (DEFAULT_RULES, utcnow()))


def get_current_rules(db: Database):
    ensure_default_rules(db)
    return db.fetchone("SELECT * FROM rules_versions WHERE is_current = 1")


def publish_rules(db: Database, admin_id: int, version: str, content: str, requires_acceptance: bool):
    version = (version or "").strip().lower()
    content = (content or "").strip()
    if not VERSION_RE.match(version):
        raise ServiceError("The version must look like v1.1 or v2.0.")
    if len(content) < 20:
        raise ServiceError("The rules text is too short.")
    if len(content) > MAX_RULES_CHARS:
        raise ServiceError(f"The rules are too long ({len(content)} characters). Keep them under {MAX_RULES_CHARS}.")
    with db.transaction() as conn:
        if conn.execute("SELECT 1 FROM rules_versions WHERE version=?", (version,)).fetchone():
            raise ServiceError(f"Version {version} already exists. Choose a new version number.")
        previous = conn.execute("SELECT version FROM rules_versions WHERE is_current=1").fetchone()
        conn.execute("UPDATE rules_versions SET is_current=0 WHERE is_current=1")
        conn.execute("INSERT INTO rules_versions(version, content, is_current, requires_acceptance, created_by, created_at)"
                     " VALUES(?,?,1,?,?,?)", (version, content, int(requires_acceptance), admin_id, utcnow()))
        log_event(conn, "rules_published", actor_id=admin_id, previous_status=previous["version"] if previous else None,
                  new_status=version, details="existing members must re-accept" if requires_acceptance else "new members only")
        return conn.execute("SELECT * FROM rules_versions WHERE version=?", (version,)).fetchone()


# ---------- ID generation ----------
def _issue_id(conn, student_id: int, application_id: int, now: str, generator) -> tuple[str, bool]:
    """Every student keeps one permanent ID. Returns (id, newly_created)."""
    existing = conn.execute("SELECT red_eye_id FROM red_eye_ids WHERE student_id=?", (student_id,)).fetchone()
    if existing:
        return existing["red_eye_id"], False
    for _ in range(200):
        candidate = generator()
        if conn.execute("SELECT 1 FROM red_eye_ids WHERE red_eye_id=?", (candidate,)).fetchone() is None:
            conn.execute("INSERT INTO red_eye_ids(red_eye_id, student_id, application_id, issued_at) VALUES(?,?,?,?)",
                         (candidate, student_id, application_id, now))
            return candidate, True
    raise ServiceError("Could not generate a unique RED EYE ID. Please try again.")


# ---------- admission ----------
def complete_admission(db: Database, app_id: int, user_id: int, shown_version: str | None = None,
                       generator=None) -> AdmissionResult:
    generator = generator or _random_candidate
    ensure_default_rules(db)
    with db.transaction() as conn:
        app = _get(conn, app_id)
        if app["discord_user_id"] != user_id:
            raise ServiceError("This application belongs to another account.")
        if app["status"] != "approved":
            raise AlreadyDecided(app["status"])
        rules = conn.execute("SELECT * FROM rules_versions WHERE is_current=1").fetchone()
        if shown_version and shown_version != rules["version"]:
            raise RulesChanged("The rules were updated while you were reading.")
        student = conn.execute("SELECT * FROM students WHERE id=?", (app["student_id"],)).fetchone()
        if student is None:
            raise ServiceError("Your student record is missing. Please contact an administrator.")
        if student["membership_status"] == "suspended":
            raise ServiceError("Your membership is currently suspended. Please contact an administrator.")
        now = utcnow()
        red_id, new = _issue_id(conn, student["id"], app_id, now, generator)
        conn.execute("INSERT INTO rules_acceptances(student_id, application_id, discord_user_id, rules_version, decision, decided_at)"
                     " VALUES(?,?,?,?, 'agreed', ?)", (student["id"], app_id, user_id, rules["version"], now))
        conn.execute("UPDATE applications SET status='completed', updated_at=? WHERE id=?", (now, app_id))
        if student["membership_status"] != "active":
            conn.execute("UPDATE students SET membership_status='active', updated_at=? WHERE id=?", (now, student["id"]))
            conn.execute("INSERT INTO member_status_history(student_id, previous_status, new_status, reason, changed_at)"
                         " VALUES(?,?,?,?,?)", (student["id"], student["membership_status"], "active", "Admission completed", now))
        log_event(conn, "rules_agreed", actor_id=user_id, student_id=student["id"], application_id=app_id,
                  details=f"accepted rules {rules['version']}")
        log_event(conn, "id_generated", student_id=student["id"], application_id=app_id, previous_status="approved",
                  new_status="completed", details=("new RED EYE ID issued: " if new else "existing RED EYE ID restored: ") + red_id)
        return AdmissionResult(student["id"], red_id, new, rules["version"], app["reference_number"])


def decline_rules(db: Database, app_id: int, user_id: int, shown_version: str | None = None):
    ensure_default_rules(db)
    with db.transaction() as conn:
        app = _get(conn, app_id)
        if app["discord_user_id"] != user_id:
            raise ServiceError("This application belongs to another account.")
        if app["status"] != "approved":
            raise AlreadyDecided(app["status"])
        rules = conn.execute("SELECT * FROM rules_versions WHERE is_current=1").fetchone()
        if shown_version and shown_version != rules["version"]:
            raise RulesChanged("The rules were updated while you were reading.")
        now = utcnow()
        conn.execute("UPDATE applications SET status='rules_declined', decided_at=?, decision_reason=?, updated_at=? WHERE id=?",
                     (now, "Did not agree to the Rules and Regulations", now, app_id))
        conn.execute("INSERT INTO rules_acceptances(student_id, application_id, discord_user_id, rules_version, decision, decided_at)"
                     " VALUES(?,?,?,?, 'disagreed', ?)", (app["student_id"], app_id, user_id, rules["version"], now))
        log_event(conn, "rules_disagreed", actor_id=user_id, student_id=app["student_id"], application_id=app_id,
                  previous_status="approved", new_status="rules_declined", details=f"declined rules {rules['version']}")
        return _get(conn, app_id)


# ---------- existing members and new rule versions ----------
_NEEDS_SQL = (
    "SELECT DISTINCT da.discord_user_id AS uid, s.id AS sid FROM students s JOIN discord_accounts da ON da.student_id = s.id "
    "WHERE s.membership_status='active' AND da.left_at IS NULL {extra} "
    "AND NOT EXISTS (SELECT 1 FROM rules_acceptances ra JOIN rules_versions rv ON rv.version = ra.rules_version "
    "WHERE ra.student_id = s.id AND ra.decision='agreed' AND rv.rowid >= ?)"
)


def _required_rowid(db: Database) -> int | None:
    row = db.fetchone("SELECT rowid AS rid FROM rules_versions WHERE requires_acceptance=1 ORDER BY rowid DESC LIMIT 1")
    return row["rid"] if row else None


def members_needing_acceptance(db: Database) -> list[int]:
    rid = _required_rowid(db)
    if rid is None:
        return []
    return [r["uid"] for r in db.fetchall(_NEEDS_SQL.format(extra=""), (rid,))]


def needs_acceptance(db: Database, user_id: int) -> bool:
    rid = _required_rowid(db)
    if rid is None:
        return False
    return db.fetchone(_NEEDS_SQL.format(extra="AND da.discord_user_id = ?"), (user_id, rid)) is not None


def _record_reacceptance(db: Database, user_id: int, shown_version: str | None, agreed: bool) -> str:
    ensure_default_rules(db)
    rid = _required_rowid(db)
    with db.transaction() as conn:
        rules = conn.execute("SELECT * FROM rules_versions WHERE is_current=1").fetchone()
        row = None
        if rid is not None:
            row = conn.execute(_NEEDS_SQL.format(extra="AND da.discord_user_id = ?"), (user_id, rid)).fetchone()
        if row is None:
            raise ServiceError("You don't have any rules waiting to be accepted.")
        if shown_version and shown_version != rules["version"]:
            raise RulesChanged("The rules were updated while you were reading.")
        now = utcnow()
        conn.execute("INSERT INTO rules_acceptances(student_id, discord_user_id, rules_version, decision, decided_at)"
                     " VALUES(?,?,?,?,?)", (row["sid"], user_id, rules["version"], "agreed" if agreed else "disagreed", now))
        log_event(conn, "rules_agreed" if agreed else "rules_disagreed", actor_id=user_id, student_id=row["sid"],
                  details=f"{'accepted' if agreed else 'declined'} rules {rules['version']} (existing member)")
        return rules["version"]


def accept_current_rules(db: Database, user_id: int, shown_version: str | None = None) -> str:
    return _record_reacceptance(db, user_id, shown_version, True)


def decline_current_rules(db: Database, user_id: int, shown_version: str | None = None) -> str:
    return _record_reacceptance(db, user_id, shown_version, False)


# ---------- student's own record ----------
def get_profile(db: Database, user_id: int):
    """Only ever called with the requesting person's own Discord ID."""
    return db.fetchone(
        "SELECT s.id AS student_id, s.full_name, s.student_number, s.grade_level, s.section, s.school_email, s.membership_status, "
        "r.red_eye_id, r.issued_at, "
        "(SELECT ra.rules_version FROM rules_acceptances ra WHERE ra.student_id = s.id AND ra.decision='agreed' "
        " ORDER BY ra.id DESC LIMIT 1) AS rules_version "
        "FROM discord_accounts da JOIN students s ON s.id = da.student_id "
        "LEFT JOIN red_eye_ids r ON r.student_id = s.id WHERE da.discord_user_id = ?", (user_id,))
