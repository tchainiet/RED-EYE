import json

import pytest

from security.validation import validate_registration, sniff_image
from services import application_service as svc
from services.application_service import AlreadyDecided, ConflictError, NotReady, ServiceError

GOOD = {"full_name": "Ana Cruz", "student_number": "2024-0001", "grade_level": "Grade 10",
        "section": "St. Dominic", "school_email": "ana@school.edu"}


def make_app(db, user=111, values=None, with_photo=True, path="a.enc"):
    app = svc.save_details(db, user, f"user{user}", values or GOOD)
    if with_photo:
        svc.attach_document(db, app["id"], user, path, "id.jpg", "image/jpeg")
    return app


def submitted(db, user=111, values=None, path="a.enc"):
    app = make_app(db, user, values, path=path)
    return svc.submit_application(db, app["id"], user)


# ---------- validation ----------
def test_valid_registration_passes_and_lowercases_email():
    cleaned, errors = validate_registration({**GOOD, "school_email": "  Ana@School.EDU "})
    assert errors == {} and cleaned["school_email"] == "ana@school.edu"


@pytest.mark.parametrize("field,value", [
    ("full_name", ""), ("full_name", "A"), ("full_name", "Ana123"), ("full_name", "=HYPERLINK(1)"),
    ("student_number", "12"), ("student_number", "bad number!"), ("school_email", "not-an-email"),
    ("section", "x" * 31), ("grade_level", "   "),
])
def test_invalid_fields_rejected(field, value):
    _, errors = validate_registration({**GOOD, field: value})
    assert field in errors


def test_email_domain_enforced():
    _, errors = validate_registration(GOOD, "dbtc.edu.ph")
    assert "school_email" in errors
    _, errors = validate_registration({**GOOD, "school_email": "a@dbtc.edu.ph"}, "dbtc.edu.ph")
    assert errors == {}


def test_image_sniffing_uses_content_not_filename():
    assert sniff_image(b"\xff\xd8\xff\xe0" + b"0" * 20) == "image/jpeg"
    assert sniff_image(b"\x89PNG\r\n\x1a\n" + b"0" * 20) == "image/png"
    assert sniff_image(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert sniff_image(b"\x00\x00\x00\x18ftypheic" + b"0" * 8) == "image/heic"
    assert sniff_image(b"MZ\x90\x00 this is an exe") is None
    assert sniff_image(b"<html>not an image</html>") is None


# ---------- registration flow ----------
def test_draft_created_with_unique_reference(db):
    a, b = make_app(db, 1, with_photo=False), make_app(db, 2, {**GOOD, "student_number": "2024-0002", "school_email": "b@school.edu"}, with_photo=False)
    assert a["status"] == "draft" and a["reference_number"].startswith("APP-")
    assert a["reference_number"] != b["reference_number"]


def test_saving_again_updates_same_draft(db):
    first = make_app(db, with_photo=False)
    again = svc.save_details(db, 111, "user111", {**GOOD, "section": "New"})
    assert again["id"] == first["id"] and again["section"] == "New"


def test_submitting_needs_no_photo(db):
    app = make_app(db, with_photo=False)
    result = svc.submit_application(db, app["id"], 111)
    assert result.application["status"] == "pending"


def test_submit_records_everything(db):
    result = submitted(db)
    app = result.application
    assert app["status"] == "pending" and app["submitted_at"] and not result.flag_reason
    row = db.fetchone("SELECT * FROM audit_logs WHERE event_type='application_submitted'")
    assert row["actor_discord_id"] == 111 and row["new_status"] == "pending"


def test_cannot_submit_someone_elses_application_or_twice(db):
    app = make_app(db)
    with pytest.raises(ServiceError):
        svc.submit_application(db, app["id"], 999)
    svc.submit_application(db, app["id"], 111)
    with pytest.raises(ServiceError):
        svc.submit_application(db, app["id"], 111)


def test_one_application_at_a_time(db):
    make_app(db, with_photo=False)
    again = svc.save_details(db, 111, "x", GOOD)
    assert db.fetchone("SELECT COUNT(*) n FROM applications WHERE discord_user_id=111")["n"] == 1
    assert again["status"] == "draft"


# ---------- decisions ----------
def test_approve_creates_student_links_account_and_audits(db):
    app = submitted(db).application
    approved, returning = svc.approve(db, app["id"], 900)
    assert approved["status"] == "approved" and approved["decided_by"] == 900 and not returning
    student = db.fetchone("SELECT * FROM students")
    assert student["student_number"] == "2024-0001"
    acct = db.fetchone("SELECT * FROM discord_accounts WHERE discord_user_id=111")
    assert acct["student_id"] == student["id"]
    assert db.fetchone("SELECT * FROM audit_logs WHERE event_type='application_approved'")["actor_discord_id"] == 900


def test_double_approval_is_blocked(db):
    app = submitted(db).application
    svc.approve(db, app["id"], 900)
    with pytest.raises(AlreadyDecided):
        svc.approve(db, app["id"], 901)
    assert db.fetchone("SELECT COUNT(*) n FROM audit_logs WHERE event_type='application_approved'")["n"] == 1


def test_approve_then_reject_not_possible(db):
    app = submitted(db).application
    svc.approve(db, app["id"], 900)
    with pytest.raises(AlreadyDecided):
        svc.reject(db, app["id"], 901, "changed my mind")


def test_reject_requires_reason_and_allows_reapplying(db):
    app = submitted(db).application
    with pytest.raises(ServiceError):
        svc.reject(db, app["id"], 900, "   ")
    rejected = svc.reject(db, app["id"], 900, "ID not readable")
    assert rejected["status"] == "rejected" and rejected["decision_reason"] == "ID not readable"
    fresh = svc.save_details(db, 111, "user111", GOOD)  # can apply again
    assert fresh["id"] != app["id"] and fresh["status"] == "draft"
    assert db.fetchone("SELECT * FROM audit_logs WHERE event_type='application_rejected'")["reason"] == "ID not readable"


def test_request_information_preserves_history_and_resubmits(db):
    app = submitted(db).application
    asked = svc.request_information(db, app["id"], 900, "Section looks wrong")
    assert asked["status"] == "info_requested" and asked["info_request"] == "Section looks wrong"
    fixed = svc.save_details(db, 111, "user111", {**GOOD, "section": "St. Peter"})
    assert fixed["section"] == "St. Peter"
    revisions = db.fetchall("SELECT snapshot FROM application_revisions")
    assert any(json.loads(r["snapshot"])["section"] == "St. Dominic" for r in revisions)  # old value kept
    result = svc.submit_application(db, app["id"], 111)
    assert result.resubmission and result.application["status"] == "pending"
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='application_resubmitted'")
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='information_requested'")


def test_flag_does_not_reject_and_keeps_photo(db):
    app = submitted(db).application
    flagged = svc.flag(db, app["id"], 900, "Photo looks edited")
    assert flagged["status"] == "flagged"
    assert db.fetchone("SELECT delete_after FROM application_documents")["delete_after"] is None  # still under review
    approved, _ = svc.approve(db, app["id"], 901)  # an admin can still decide later
    assert approved["status"] == "approved"


def test_flag_requires_reason(db):
    app = submitted(db).application
    with pytest.raises(ServiceError):
        svc.flag(db, app["id"], 900, "")


# ---------- duplicates ----------
def test_same_student_number_on_two_open_applications_is_flagged(db):
    submitted(db, 111)
    second = submitted(db, 222, {**GOOD, "school_email": "other@school.edu"}, path="b.enc")
    assert second.application["status"] == "flagged" and "same student ID" in second.flag_reason
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='application_flagged' AND actor_discord_id IS NULL")


def test_same_email_on_two_open_applications_is_flagged(db):
    submitted(db, 111)
    second = submitted(db, 222, {**GOOD, "student_number": "2099-9999"}, path="b.enc")
    assert second.application["status"] == "flagged"


def test_active_member_identity_used_by_another_account_is_flagged(db):
    app = submitted(db, 111).application
    svc.approve(db, app["id"], 900)
    sid = db.fetchone("SELECT id FROM students")["id"]
    with db.transaction() as c:
        c.execute("INSERT INTO red_eye_ids(red_eye_id, student_id, issued_at) VALUES('RE-123456', ?, '2026-01-01')", (sid,))
        c.execute("UPDATE students SET membership_status='active' WHERE id=?", (sid,))
    impostor = submitted(db, 333, path="c.enc")
    assert impostor.application["status"] == "flagged"


def test_email_clash_blocks_approval_and_rolls_back(db):
    first = submitted(db, 111).application
    svc.approve(db, first["id"], 900)
    other = submitted(db, 222, {**GOOD, "student_number": "2024-0002"}, path="b.enc").application  # same email, new number
    with pytest.raises(ConflictError):
        svc.approve(db, other["id"], 900)
    assert svc.get_application(db, other["id"])["status"] in ("pending", "flagged")  # nothing half-done
    assert db.fetchone("SELECT COUNT(*) n FROM students")["n"] == 1


def test_returning_student_is_linked_to_existing_record(db):
    first = submitted(db, 111).application
    svc.approve(db, first["id"], 900)
    svc.cancel_application(db, first["id"], 111, "left")
    again = submitted(db, 111, {**GOOD, "grade_level": "Grade 11"}, path="b.enc").application
    approved, returning = svc.approve(db, again["id"], 900)
    assert returning and db.fetchone("SELECT COUNT(*) n FROM students")["n"] == 1
    assert db.fetchone("SELECT grade_level FROM students")["grade_level"] == "Grade 11"


# ---------- joins and leaves ----------
def test_join_and_leave_are_recorded(db):
    svc.record_join(db, 555, "newbie")
    assert db.fetchone("SELECT * FROM discord_accounts WHERE discord_user_id=555")["left_at"] is None
    assert svc.record_leave(db, 555) is None
    assert db.fetchone("SELECT left_at FROM discord_accounts WHERE discord_user_id=555")["left_at"]
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='member_joined'")
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='member_left'")


def test_leaving_cancels_open_application(db):
    app = submitted(db, 111).application
    cancelled = svc.record_leave(db, 111)
    assert cancelled["id"] == app["id"] and cancelled["status"] == "cancelled"
    assert svc.get_open_application(db, 111) is None


def test_active_member_leaving_becomes_inactive_but_keeps_data(db):
    app = submitted(db, 111).application
    svc.approve(db, app["id"], 900)
    sid = db.fetchone("SELECT id FROM students")["id"]
    with db.transaction() as c:
        c.execute("UPDATE students SET membership_status='active' WHERE id=?", (sid,))
    svc.record_leave(db, 111)
    row = db.fetchone("SELECT * FROM students")
    assert row["membership_status"] == "inactive" and row["full_name"] == "Ana Cruz"
    assert db.fetchone("SELECT new_status FROM member_status_history")["new_status"] == "inactive"


# ---------- ID photo retention ----------
class FakeVault:
    def __init__(self, fail=False):
        self.deleted, self.fail = [], fail

    def delete(self, name):
        if self.fail:
            raise OSError("disk error")
        self.deleted.append(name)


def test_photo_deleted_only_after_decision_and_grace_window(db):
    app = submitted(db, path="keep.enc").application
    vault = FakeVault()
    assert svc.sweep_expired_documents(db, vault, "2099-01-01T00:00:00+00:00") == 0  # still under review
    svc.reject(db, app["id"], 900, "unclear", grace_hours=24)
    assert svc.sweep_expired_documents(db, vault) == 0  # inside the grace window
    assert svc.sweep_expired_documents(db, vault, "2099-01-01T00:00:00+00:00") == 1
    assert vault.deleted == ["keep.enc"]
    doc = db.fetchone("SELECT * FROM application_documents")
    assert doc["status"] == "deleted" and doc["deleted_at"]
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='document_deleted'")
    assert svc.get_stored_document(db, app["id"]) is None


def test_failed_deletion_is_retried(db):
    app = submitted(db, path="x.enc").application
    svc.reject(db, app["id"], 900, "unclear", grace_hours=0)
    assert svc.sweep_expired_documents(db, FakeVault(fail=True), "2099-01-01T00:00:00+00:00") == 0
    assert db.fetchone("SELECT status FROM application_documents")["status"] == "delete_failed"
    assert svc.sweep_expired_documents(db, FakeVault(), "2099-01-01T00:00:00+00:00") == 1


def test_replacing_photo_queues_old_one_for_deletion(db):
    app = make_app(db, path="old.enc")
    svc.attach_document(db, app["id"], 111, "new.enc", "id.png", "image/png")
    vault = FakeVault()
    svc.sweep_expired_documents(db, vault, "2099-01-01T00:00:00+00:00")
    assert vault.deleted == ["old.enc"]
    assert svc.get_stored_document(db, app["id"])["local_path"] == "new.enc"
    assert svc.submit_application(db, app["id"], 111).application["status"] == "pending"


def test_cannot_change_photo_after_submission(db):
    app = submitted(db).application
    with pytest.raises(ServiceError):
        svc.attach_document(db, app["id"], 111, "z.enc", "id.jpg", "image/jpeg")
