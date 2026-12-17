"""Member profile photos (used only for the ID card). Kept while the person is a member, deleted after removal."""
from __future__ import annotations

import logging

from database.database import Database, utcnow
from security.audit import log_event

log = logging.getLogger("redeye.photos")


def get_photo(db: Database, student_id: int):
    return db.fetchone("SELECT * FROM member_photos WHERE student_id = ? AND status = 'stored'", (student_id,))


def save_photo(db: Database, student_id: int, local_path: str, mime: str, actor_id: int | None) -> str | None:
    """Stores the new photo record and returns the previous file name (the caller deletes that file)."""
    now = utcnow()
    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM member_photos WHERE student_id = ?", (student_id,)).fetchone()
        old = row["local_path"] if row and row["status"] == "stored" else None
        if row:
            conn.execute("UPDATE member_photos SET local_path=?, mime_type=?, uploaded_at=?, deleted_at=NULL, status='stored' WHERE id=?",
                         (local_path, mime, now, row["id"]))
        else:
            conn.execute("INSERT INTO member_photos(student_id, local_path, mime_type, uploaded_at) VALUES(?,?,?,?)",
                         (student_id, local_path, mime, now))
        log_event(conn, "profile_modified", actor_id=actor_id, student_id=student_id, details="profile photo updated")
    return old


def sweep_member_photos(db: Database, vault) -> int:
    """Delete the photos of people whose membership has ended. Failed deletions are retried next time."""
    rows = db.fetchall("SELECT p.* FROM member_photos p JOIN students s ON s.id = p.student_id "
                       "WHERE p.status = 'stored' AND s.membership_status = 'inactive'")
    removed = 0
    for row in rows:
        try:
            if row["local_path"]:
                vault.delete(row["local_path"])
        except Exception:  # noqa: BLE001
            log.exception("Could not delete profile photo %s", row["id"])
            continue
        with db.transaction() as conn:
            conn.execute("UPDATE member_photos SET status='deleted', deleted_at=? WHERE id=?", (utcnow(), row["id"]))
            log_event(conn, "document_deleted", student_id=row["student_id"], details="profile photo deleted after membership ended")
        removed += 1
    return removed
