import re
import sqlite3

import pytest

from services import application_service as svc
from services import identification_service as isvc
from services.application_service import AlreadyDecided, ServiceError
from tests.test_verification import GOOD, submitted


def approved(db, user=111, values=None, path="a.enc"):
    app = submitted(db, user, values, path=path).application
    return svc.approve(db, app["id"], 900)[0]


def ids(db):
    return [r["red_eye_id"] for r in db.fetchall("SELECT red_eye_id FROM red_eye_ids")]


# ---------- rules versions ----------
def test_default_rules_seeded_once_and_current(db):
    assert isvc.get_current_rules(db)["version"] == "v1.0"
    isvc.get_current_rules(db)
    assert db.fetchone("SELECT COUNT(*) n FROM rules_versions")["n"] == 1


def test_publish_new_version_replaces_current_and_audits(db):
    isvc.get_current_rules(db)
    new = isvc.publish_rules(db, 900, "v1.1", "x" * 50, requires_acceptance=True)
    assert new["version"] == "v1.1" and new["requires_acceptance"] == 1
    assert isvc.get_current_rules(db)["version"] == "v1.1"
    assert db.fetchone("SELECT COUNT(*) n FROM rules_versions WHERE is_current=1")["n"] == 1
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='rules_published' AND actor_discord_id=900")


@pytest.mark.parametrize("version,content", [("1.1", "x" * 50), ("v1.x", "x" * 50), ("v1.1", "short"), ("v1.1", "x" * 4000)])
def test_publish_validation(db, version, content):
    with pytest.raises(ServiceError):
        isvc.publish_rules(db, 900, version, content, False)


def test_cannot_republish_same_version(db):
    isvc.publish_rules(db, 900, "v2.0", "x" * 50, False)
    with pytest.raises(ServiceError):
        isvc.publish_rules(db, 900, "v2.0", "y" * 50, False)


# ---------- admission and ID ----------
def test_agreeing_issues_id_and_records_everything(db):
    app = approved(db)
    result = isvc.complete_admission(db, app["id"], 111, "v1.0")
    assert re.fullmatch(r"RE-[1-9]\d{7}", result.red_eye_id) and result.new_id
    acc = db.fetchone("SELECT * FROM rules_acceptances")
    assert (acc["discord_user_id"], acc["rules_version"], acc["decision"]) == (111, "v1.0", "agreed") and acc["decided_at"]
    assert svc.get_application(db, app["id"])["status"] == "completed"
    student = db.fetchone("SELECT * FROM students")
    assert student["membership_status"] == "active"
    assert db.fetchone("SELECT new_status FROM member_status_history")["new_status"] == "active"
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='rules_agreed'")
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='id_generated'")


def test_no_id_before_approval_or_agreement(db):
    pending = submitted(db).application
    with pytest.raises(ServiceError):
        isvc.complete_admission(db, pending["id"], 111)
    approved_app = svc.approve(db, pending["id"], 900)[0]
    assert ids(db) == []  # approval alone issues nothing
    isvc.decline_rules(db, approved_app["id"], 111)
    assert ids(db) == []


def test_only_the_applicant_can_agree(db):
    app = approved(db)
    with pytest.raises(ServiceError):
        isvc.complete_admission(db, app["id"], 999)
    assert ids(db) == []


def test_double_click_issues_exactly_one_id(db):
    app = approved(db)
    isvc.complete_admission(db, app["id"], 111)
    with pytest.raises(AlreadyDecided):
        isvc.complete_admission(db, app["id"], 111)
    assert len(ids(db)) == 1


def test_duplicate_candidate_is_skipped(db):
    first = approved(db, 111)
    isvc.complete_admission(db, first["id"], 111, generator=lambda: "RE-11111111")
    second = approved(db, 222, {**GOOD, "student_number": "2024-0002", "school_email": "b@school.edu"}, path="b.enc")
    queue = iter(["RE-11111111", "RE-11111111", "RE-22222222"])  # collides twice, then succeeds
    result = isvc.complete_admission(db, second["id"], 222, generator=lambda: next(queue))
    assert result.red_eye_id == "RE-22222222" and sorted(ids(db)) == ["RE-11111111", "RE-22222222"]


def test_database_itself_refuses_duplicate_ids(db):
    app = approved(db)
    isvc.complete_admission(db, app["id"], 111, generator=lambda: "RE-12345678")
    with db.transaction() as conn:
        sid = conn.execute("INSERT INTO students(full_name,student_number,grade_level,section,school_email,created_at,updated_at)"
                           " VALUES('B','9','1','A','z@s.edu','t','t')").lastrowid
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as conn:
            conn.execute("INSERT INTO red_eye_ids(red_eye_id, student_id, issued_at) VALUES('RE-12345678', ?, 't')", (sid,))


def test_generated_ids_are_unique_unpredictable_and_well_formed():
    batch = [isvc._random_candidate() for _ in range(2000)]
    # With 90 million possible IDs, a chance repeat in 2000 draws is normal; the real issuing code checks the database first.
    assert len(set(batch)) >= 1990
    assert all(re.fullmatch(r"RE-[1-9]\d{7}", i) for i in batch)
    numbers = [int(i[3:]) for i in batch]
    assert numbers != sorted(numbers) and numbers != sorted(numbers, reverse=True)  # not sequential


def test_returning_student_gets_original_id_back(db):
    app = approved(db)
    first = isvc.complete_admission(db, app["id"], 111)
    svc.record_leave(db, 111)
    assert db.fetchone("SELECT membership_status FROM students")["membership_status"] == "inactive"
    again = approved(db, 111, path="b.enc")  # new application, new review
    second = isvc.complete_admission(db, again["id"], 111)
    assert second.red_eye_id == first.red_eye_id and not second.new_id
    assert len(ids(db)) == 1 and db.fetchone("SELECT COUNT(*) n FROM students")["n"] == 1
    assert db.fetchone("SELECT membership_status FROM students")["membership_status"] == "active"
    assert db.fetchone("SELECT COUNT(*) n FROM applications WHERE discord_user_id=111")["n"] == 2  # history kept


def test_disagreeing_cancels_admission_and_allows_reapplying(db):
    app = approved(db)
    declined = isvc.decline_rules(db, app["id"], 111)
    assert declined["status"] == "rules_declined"
    assert db.fetchone("SELECT decision FROM rules_acceptances")["decision"] == "disagreed"
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='rules_disagreed'")
    assert svc.get_open_application(db, 111) is None
    assert svc.save_details(db, 111, "u", GOOD)["status"] == "draft"


def test_stale_rules_version_must_be_reread(db):
    app = approved(db)
    isvc.publish_rules(db, 900, "v1.1", "x" * 50, False)
    with pytest.raises(isvc.RulesChanged):
        isvc.complete_admission(db, app["id"], 111, shown_version="v1.0")
    assert ids(db) == [] and svc.get_application(db, app["id"])["status"] == "approved"
    assert isvc.complete_admission(db, app["id"], 111, shown_version="v1.1").rules_version == "v1.1"


def test_suspended_student_cannot_complete_admission(db):
    app = approved(db)
    with db.transaction() as conn:
        conn.execute("UPDATE students SET membership_status='suspended'")
    with pytest.raises(ServiceError):
        isvc.complete_admission(db, app["id"], 111)
    assert ids(db) == []


# ---------- existing members and new versions ----------
def active_member(db, user=111, values=None, path="a.enc"):
    app = approved(db, user, values, path)
    isvc.complete_admission(db, app["id"], user)


def test_optional_new_version_does_not_restrict_anyone(db):
    active_member(db)
    isvc.publish_rules(db, 900, "v1.1", "x" * 50, requires_acceptance=False)
    assert isvc.members_needing_acceptance(db) == [] and not isvc.needs_acceptance(db, 111)


def test_required_version_restricts_until_accepted(db):
    active_member(db)
    active_member(db, 222, {**GOOD, "student_number": "2024-0002", "school_email": "b@school.edu"}, "b.enc")
    isvc.publish_rules(db, 900, "v1.1", "x" * 50, requires_acceptance=True)
    assert sorted(isvc.members_needing_acceptance(db)) == [111, 222]
    assert isvc.accept_current_rules(db, 111, "v1.1") == "v1.1"
    assert isvc.members_needing_acceptance(db) == [222] and not isvc.needs_acceptance(db, 111)
    assert db.fetchone("SELECT 1 FROM audit_logs WHERE event_type='rules_agreed' AND actor_discord_id=111 AND details LIKE '%v1.1%'")


def test_requirement_survives_a_later_optional_version(db):
    active_member(db)
    isvc.publish_rules(db, 900, "v1.1", "x" * 50, requires_acceptance=True)
    isvc.publish_rules(db, 900, "v1.2", "y" * 50, requires_acceptance=False)
    assert isvc.needs_acceptance(db, 111)  # still owes acceptance of v1.1 or later
    isvc.accept_current_rules(db, 111)
    assert not isvc.needs_acceptance(db, 111)


def test_departed_and_suspended_members_are_not_chased(db):
    active_member(db)
    isvc.publish_rules(db, 900, "v1.1", "x" * 50, requires_acceptance=True)
    svc.record_leave(db, 111)
    assert isvc.members_needing_acceptance(db) == []


def test_nothing_to_accept_raises(db):
    active_member(db)
    with pytest.raises(ServiceError):
        isvc.accept_current_rules(db, 111)


def test_declining_new_version_is_recorded(db):
    active_member(db)
    isvc.publish_rules(db, 900, "v1.1", "x" * 50, requires_acceptance=True)
    isvc.decline_current_rules(db, 111)
    assert isvc.needs_acceptance(db, 111)  # still restricted
    assert db.fetchone("SELECT 1 FROM rules_acceptances WHERE decision='disagreed' AND rules_version='v1.1'")


# ---------- privacy ----------
def test_profile_only_reflects_that_user(db):
    active_member(db, 111)
    active_member(db, 222, {**GOOD, "student_number": "2024-0002", "school_email": "b@school.edu", "full_name": "Ben Lim"}, "b.enc")
    mine, theirs = isvc.get_profile(db, 111), isvc.get_profile(db, 222)
    assert mine["full_name"] == "Ana Cruz" and theirs["full_name"] == "Ben Lim"
    assert mine["red_eye_id"] != theirs["red_eye_id"] and mine["rules_version"] == "v1.0"
    assert isvc.get_profile(db, 999) is None
