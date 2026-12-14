import csv
import io

import pytest

from services import application_service as svc
from services import identification_service as isvc
from services import member_service as msvc
from services import settings_service as ssvc
from services.application_service import ConflictError, ServiceError
from tests.test_verification import GOOD, submitted

B = {**GOOD, "full_name": "Ben Lim", "student_number": "2024-0002", "school_email": "ben@school.edu"}


def member(db, user=111, values=None, path="a.enc"):
    app = submitted(db, user, values, path=path).application
    svc.approve(db, app["id"], 900)
    isvc.complete_admission(db, app["id"], user)
    return db.fetchone("SELECT id FROM students WHERE student_number=?", ((values or GOOD)["student_number"],))["id"]


# ---------- overview and search ----------
def test_overview_counts(db):
    member(db); member(db, 222, B, "b.enc")
    submitted(db, 333, {**GOOD, "student_number": "2024-0003", "school_email": "c@school.edu"}, "c.enc")
    o = msvc.overview(db)
    assert o["students"] == 2 and o["active"] == 2 and o["pending"] == 1 and o["approved"] == 2


def test_search_by_every_supported_field(db):
    sid = member(db)
    red = db.fetchone("SELECT red_eye_id FROM red_eye_ids")["red_eye_id"]
    for q in ("ana", "Cruz", "2024-0001", red, red.lower(), "user111", "111"):
        rows, total = msvc.search_students(db, q)
        assert total == 1 and rows[0]["id"] == sid, q
    assert msvc.search_students(db, "nobody")[1] == 0
    assert msvc.search_students(db, "")[1] == 0


def test_search_treats_wildcards_literally(db):
    member(db)
    assert msvc.search_students(db, "%")[1] == 0
    assert msvc.search_students(db, "_")[1] == 0


def test_resolve_student_needs_exactly_one(db):
    member(db); member(db, 222, B, "b.enc")
    assert msvc.resolve_student(db, "2024-0001")["full_name"] == "Ana Cruz"
    assert msvc.resolve_student(db, user_id=222)["full_name"] == "Ben Lim"
    with pytest.raises(ServiceError):
        msvc.resolve_student(db, "2024")  # matches both
    with pytest.raises(ServiceError):
        msvc.resolve_student(db, "zzz")
    with pytest.raises(ServiceError):
        msvc.resolve_student(db, "  ")


def test_student_record_collects_history(db):
    sid = member(db)
    rec = msvc.student_record(db, sid)
    assert rec["student"]["red_eye_id"].startswith("RE-")
    assert rec["applications"] and rec["history"] and rec["rules"]
    assert msvc.student_record(db, 9999) is None


# ---------- suspension / reinstatement / removal ----------
def test_suspend_then_reinstate_keeps_id_and_data(db):
    sid = member(db)
    red = db.fetchone("SELECT red_eye_id FROM red_eye_ids")["red_eye_id"]
    msvc.suspend_member(db, sid, 900, "Harassment report")
    row = db.fetchone("SELECT * FROM students")
    assert row["membership_status"] == "suspended" and row["full_name"] == "Ana Cruz"
    s = db.fetchone("SELECT * FROM suspensions")
    assert (s["action"], s["reason"], s["admin_id"]) == ("suspend", "Harassment report", 900) and s["created_at"]
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='member_suspended' AND actor_discord_id=900")
    msvc.reinstate_member(db, sid, 901, "Resolved")
    assert db.fetchone("SELECT membership_status FROM students")["membership_status"] == "active"
    assert db.fetchone("SELECT red_eye_id FROM red_eye_ids")["red_eye_id"] == red
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='member_reinstated' AND actor_discord_id=901")
    assert db.fetchone("SELECT COUNT(*) n FROM member_status_history WHERE changed_by IS NOT NULL")["n"] == 2


def test_suspend_requires_reason_and_active_status(db):
    sid = member(db)
    with pytest.raises(ServiceError):
        msvc.suspend_member(db, sid, 900, "  ")
    msvc.suspend_member(db, sid, 900, "x")
    with pytest.raises(ServiceError):
        msvc.suspend_member(db, sid, 900, "again")
    msvc.reinstate_member(db, sid, 900)
    with pytest.raises(ServiceError):
        msvc.reinstate_member(db, sid, 900)


def test_revoke_marks_inactive_but_preserves_everything(db):
    sid = member(db)
    red = db.fetchone("SELECT red_eye_id FROM red_eye_ids")["red_eye_id"]
    msvc.revoke_member(db, sid, 900, "Left school")
    assert db.fetchone("SELECT membership_status FROM students")["membership_status"] == "inactive"
    assert db.fetchone("SELECT red_eye_id FROM red_eye_ids")["red_eye_id"] == red
    assert db.fetchone("SELECT COUNT(*) n FROM applications")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM audit_logs WHERE event_type='member_revoked'")["n"] == 1
    with pytest.raises(ServiceError):
        msvc.revoke_member(db, sid, 900, "twice")


def test_revoked_student_can_return_and_keeps_original_id(db):
    sid = member(db)
    red = db.fetchone("SELECT red_eye_id FROM red_eye_ids")["red_eye_id"]
    msvc.revoke_member(db, sid, 900, "Removed")
    again = submitted(db, 111, path="n.enc").application
    svc.approve(db, again["id"], 900)
    assert isvc.complete_admission(db, again["id"], 111).red_eye_id == red


# ---------- corrections ----------
def test_edit_student_validates_audits_and_blocks_conflicts(db):
    sid = member(db); member(db, 222, B, "b.enc")
    msvc.edit_student(db, sid, 900, {"section": "St. Peter", "full_name": "Ana M. Cruz"}, "Typo on form")
    row = db.fetchone("SELECT * FROM students WHERE id=?", (sid,))
    assert row["section"] == "St. Peter" and row["full_name"] == "Ana M. Cruz"
    audit = db.fetchone("SELECT * FROM audit_logs WHERE event_type='profile_modified'")
    assert "St. Dominic -> St. Peter" in audit["details"] and audit["reason"] == "Typo on form" and audit["actor_discord_id"] == 900
    with pytest.raises(ConflictError):
        msvc.edit_student(db, sid, 900, {"student_number": "2024-0002"}, "clash")
    with pytest.raises(ServiceError):
        msvc.edit_student(db, sid, 900, {"school_email": "nope"}, "bad")
    with pytest.raises(ServiceError):
        msvc.edit_student(db, sid, 900, {"section": "St. Peter"}, "no change")
    with pytest.raises(ServiceError):
        msvc.edit_student(db, sid, 900, {"section": "X"}, "")
    with pytest.raises(ServiceError):
        msvc.edit_student(db, sid, 900, {"membership_status": "active"}, "sneaky")


def test_edit_respects_email_domain(db):
    sid = member(db)
    with pytest.raises(ServiceError):
        msvc.edit_student(db, sid, 900, {"school_email": "a@gmail.com"}, "x", "school.edu")


def test_correction_request_flow(db):
    sid = member(db)
    req = msvc.create_change_request(db, 111, "section", "St. Paul")
    assert req["status"] == "pending" and req["old_value"] == "St. Dominic"
    assert db.fetchone("SELECT section FROM students")["section"] == "St. Dominic"  # nothing changes until approved
    done = msvc.resolve_change_request(db, req["id"], 900, True)
    assert done["status"] == "approved" and db.fetchone("SELECT section FROM students")["section"] == "St. Paul"
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='profile_modified'")
    with pytest.raises(ServiceError):
        msvc.resolve_change_request(db, req["id"], 900, False)  # already resolved


def test_correction_request_denied_and_limits(db):
    member(db)
    req = msvc.create_change_request(db, 111, "grade_level", "Grade 11")
    msvc.resolve_change_request(db, req["id"], 900, False, "Not verified")
    assert db.fetchone("SELECT grade_level FROM students")["grade_level"] == "Grade 10"
    msvc.create_change_request(db, 111, "section", "A"); msvc.create_change_request(db, 111, "section", "B")
    msvc.create_change_request(db, 111, "section", "C")
    with pytest.raises(ServiceError):
        msvc.create_change_request(db, 111, "section", "D")  # 3 pending max
    with pytest.raises(ServiceError):
        msvc.create_change_request(db, 999, "section", "A")  # not a registered student
    with pytest.raises(ServiceError):
        msvc.create_change_request(db, 111, "membership_status", "active")


# ---------- listings ----------
def test_registry_audit_and_application_paging(db):
    for i in range(12):
        member(db, 1000 + i, {**GOOD, "student_number": f"2024-1{i:03d}", "school_email": f"s{i}@school.edu", "full_name": f"Student {chr(65+i)}"}, f"{i}.enc")
    rows, total = msvc.registry_page(db, 0)
    assert total == 12 and len(rows) == 10 and len(msvc.registry_page(db, 1)[0]) == 2
    assert msvc.registry_page(db, 0, status="suspended")[1] == 0
    assert msvc.registry_page(db, 0, query="Student C")[1] == 1
    ev, n = msvc.audit_page(db, 0, event_types=("id_generated",))
    assert n == 12 and all(r["event_type"] == "id_generated" for r in ev)
    assert msvc.audit_page(db, 0)[1] > 12
    apps, n = msvc.applications_page(db, ("completed",), 0)
    assert n == 12 and msvc.applications_page(db, None, 0)[1] == 12


def test_audit_log_listing_cannot_modify_logs(db):
    member(db)
    with pytest.raises(Exception):
        db.execute("DELETE FROM audit_logs")


# ---------- export ----------
def test_export_basic_hides_sensitive_columns_and_detailed_has_all_fourteen(db):
    member(db)
    basic, n = msvc.export_csv(db, detailed=False)
    header = next(csv.reader(io.StringIO(basic)))
    assert n == 1 and "School Email" not in header and "Student ID Number" not in header and "Discord User ID" not in header
    assert "ana@school.edu" not in basic and "2024-0001" not in basic
    detailed, _ = msvc.export_csv(db, detailed=True)
    rows = list(csv.reader(io.StringIO(detailed)))
    assert len(rows[0]) == 14 and rows[0][0] == "RED EYE ID" and rows[0][-1] == "Rules Version Accepted"
    assert "ana@school.edu" in detailed and rows[1][12] == "active" and rows[1][13] == "v1.0"


def test_export_blocks_formula_injection(db):
    member(db)
    with db.transaction() as c:
        c.execute("UPDATE students SET full_name='=HYPERLINK(\"http://evil\")'")
    text, _ = msvc.export_csv(db, detailed=True)
    assert "'=HYPERLINK" in text and ",=HYPERLINK" not in text


# ---------- settings ----------
@pytest.mark.parametrize("name,value,expected", [
    ("photo_grace_hours", "48", "48"), ("email_domain", "@School.edu.ph", "school.edu.ph"), ("email_domain", "none", "none"),
    ("notify_join", "OFF", "off"), ("google_sheets_id", "1AbC-dEf_ghIjKlMnOp", "1AbC-dEf_ghIjKlMnOp"), ("google_sheets_id", "none", ""),
])
def test_option_normalization(name, value, expected):
    assert ssvc.normalize_option(name, value) == expected


@pytest.mark.parametrize("name,value", [("photo_grace_hours", "-1"), ("photo_grace_hours", "9999"), ("photo_grace_hours", "abc"),
                                        ("email_domain", "not a domain"), ("notify_join", "maybe"), ("google_drive_folder", "bad id!"),
                                        ("nonsense", "x")])
def test_bad_options_rejected(name, value):
    with pytest.raises(ServiceError):
        ssvc.normalize_option(name, value)


def test_settings_are_saved_and_audited(db):
    ssvc.set_option(db, 900, "photo_grace_hours", "72")
    assert db.get_config("setting.photo_grace_hours") == "72"
    ssvc.set_channel(db, 900, "review", 555)
    ssvc.set_role(db, 900, "member", 777)
    assert db.get_config("channel.review") == "555" and db.get_config("role.member") == "777"
    assert ssvc.set_reddie_image(db, 900, "welcome", "https://example.com/reddie.png") == "https://example.com/reddie.png"
    for bad in ("http://insecure.com/a.png", "javascript:alert(1)", "https://a b.com/x.png"):
        with pytest.raises(ServiceError):
            ssvc.set_reddie_image(db, 900, "welcome", bad)
    with pytest.raises(ServiceError):
        ssvc.set_reddie_image(db, 900, "angry", "https://example.com/a.png")
    assert db.fetchone("SELECT COUNT(*) n FROM audit_logs WHERE event_type='settings_changed'")["n"] == 4
