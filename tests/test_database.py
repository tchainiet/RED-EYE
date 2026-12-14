import sqlite3

import pytest

from database.database import Database, DatabaseError, utcnow
from security.audit import log_event, log_standalone

NOW = utcnow()


def add_student(conn, number="2024-0001", email="a@school.edu", name="Ana Cruz"):
    cur = conn.execute(
        "INSERT INTO students(full_name,student_number,grade_level,section,school_email,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?)", (name, number, "10", "A", email, NOW, NOW))
    return cur.lastrowid


def add_app(conn, user_id, ref, status="draft"):
    return conn.execute(
        "INSERT INTO applications(reference_number,discord_user_id,status,created_at,updated_at) VALUES(?,?,?,?,?)",
        (ref, user_id, status, NOW, NOW)).lastrowid


def test_all_twelve_required_tables_exist(db):
    names = {r["name"] for r in db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")}
    required = {"students", "discord_accounts", "applications", "red_eye_ids", "rules_acceptances",
                "audit_logs", "member_status_history", "profile_change_requests", "suspensions",
                "system_config", "application_documents", "backup_history"}
    assert required <= names
    assert "rules_versions" in names and "sheets_sync_queue" in names


def test_migrations_are_idempotent_and_versioned(db):
    assert db.migrate() == []
    from database.database import MIGRATIONS_DIR
    assert db.schema_version() == sorted(f.name for f in MIGRATIONS_DIR.glob("*.sql"))[-1]


def test_migration_upgrades_existing_database(tmp_path):
    only_first = tmp_path / "m"
    only_first.mkdir()
    src = Database(tmp_path / "x.db")
    src.connect()
    from database.database import MIGRATIONS_DIR
    (only_first / "001_initial.sql").write_text((MIGRATIONS_DIR / "001_initial.sql").read_text())
    assert src.migrate(only_first) == ["001_initial.sql"]
    with src.transaction() as c:
        add_student(c)
    assert src.migrate() == sorted(f.name for f in MIGRATIONS_DIR.glob("*.sql"))[1:]  # upgrade keeps data
    assert src.fetchone("SELECT COUNT(*) n FROM students")["n"] == 1
    src.close()


def test_failed_migration_rolls_back(tmp_path):
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "001_bad.sql").write_text("CREATE TABLE ok_table(x); CREATE TABLE ok_table(x);")
    d = Database(tmp_path / "y.db")
    d.connect()
    with pytest.raises(Exception):
        d.migrate(bad)
    assert d.fetchone("SELECT name FROM sqlite_master WHERE name='ok_table'") is None
    assert d.fetchall("SELECT * FROM schema_migrations") == []
    d.close()


def test_duplicate_student_number_and_email_rejected(db):
    with db.transaction() as c:
        add_student(c)
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            add_student(c, number="2024-0001", email="other@school.edu")
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            add_student(c, number="2024-0002", email="A@SCHOOL.EDU")  # case-insensitive


def test_only_one_open_application_per_discord_user(db):
    with db.transaction() as c:
        add_app(c, 111, "RE-APP-1", "pending")
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            add_app(c, 111, "RE-APP-2", "draft")
    with db.transaction() as c:  # a different user is fine
        add_app(c, 222, "RE-APP-3", "pending")


def test_new_application_allowed_after_rejection_or_cancel(db):
    for i, final in enumerate(("rejected", "cancelled", "rules_declined")):
        with db.transaction() as c:
            add_app(c, 333, f"R-OLD-{i}", final)
    with db.transaction() as c:
        add_app(c, 333, "R-NEW", "draft")
    assert db.fetchone("SELECT COUNT(*) n FROM applications WHERE discord_user_id=333")["n"] == 4


def test_red_eye_id_unique_format_and_one_per_student(db):
    with db.transaction() as c:
        s1, s2 = add_student(c), add_student(c, "2024-0002", "b@school.edu", "Ben Lim")
        c.execute("INSERT INTO red_eye_ids(red_eye_id,student_id,issued_at) VALUES('RE-583729',?,?)", (s1, NOW))
    with pytest.raises(sqlite3.IntegrityError):  # same ID twice
        with db.transaction() as c:
            c.execute("INSERT INTO red_eye_ids(red_eye_id,student_id,issued_at) VALUES('RE-583729',?,?)", (s2, NOW))
    with pytest.raises(sqlite3.IntegrityError):  # second ID for same student
        with db.transaction() as c:
            c.execute("INSERT INTO red_eye_ids(red_eye_id,student_id,issued_at) VALUES('RE-111111',?,?)", (s1, NOW))
    with pytest.raises(sqlite3.IntegrityError):  # bad format
        with db.transaction() as c:
            c.execute("INSERT INTO red_eye_ids(red_eye_id,student_id,issued_at) VALUES('XX-1',?,?)", (s2, NOW))


def test_transaction_rolls_back_on_error(db):
    with pytest.raises(RuntimeError):
        with db.transaction() as c:
            add_student(c)
            raise RuntimeError("boom")
    assert db.fetchone("SELECT COUNT(*) n FROM students")["n"] == 0


def test_foreign_keys_enforced(db):
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as c:
            c.execute("INSERT INTO red_eye_ids(red_eye_id,student_id,issued_at) VALUES('RE-1',999,?)", (NOW,))


def test_audit_log_is_append_only(db):
    eid = log_standalone(db, "application_submitted", actor_id=1, details="x")
    assert eid >= 1
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("UPDATE audit_logs SET reason='tampered'")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("DELETE FROM audit_logs")
    assert db.fetchone("SELECT COUNT(*) n FROM audit_logs")["n"] == 1


def test_audit_rolls_back_with_action_and_rejects_unknown_types(db):
    with pytest.raises(RuntimeError):
        with db.transaction() as c:
            log_event(c, "application_approved", actor_id=1)
            raise RuntimeError("fail after logging")
    assert db.fetchone("SELECT COUNT(*) n FROM audit_logs")["n"] == 0
    with pytest.raises(ValueError):
        with db.transaction() as c:
            log_event(c, "made_up_event")


def test_system_config_roundtrip(db):
    assert db.get_config("role.member") is None
    db.set_config("role.member", "123", 9)
    db.set_config("role.member", "456", 9)
    assert db.get_config("role.member") == "456"


def test_backup_and_restore_preserves_records(db, tmp_path):
    with db.transaction() as c:
        add_student(c)
    snap = db.backup(reason="test")
    assert snap.exists()
    assert db.fetchone("SELECT status FROM backup_history")["status"] == "ok"
    with db.transaction() as c:  # data added after backup
        add_student(c, "2024-0002", "b@school.edu", "Ben Lim")
    safety = db.restore(snap)
    assert safety.exists()
    assert db.fetchone("SELECT COUNT(*) n FROM students")["n"] == 1
    assert db.integrity_check()


def test_restore_rejects_corrupt_backup_and_leaves_live_db_alone(db, tmp_path):
    with db.transaction() as c:
        add_student(c)
    bad = tmp_path / "corrupt.db"
    bad.write_bytes(b"this is not a database at all" * 50)
    with pytest.raises(DatabaseError):
        db.restore(bad)
    with pytest.raises(DatabaseError):
        db.restore(tmp_path / "missing.db")
    assert db.fetchone("SELECT COUNT(*) n FROM students")["n"] == 1


def test_data_survives_close_and_reopen(tmp_path):
    p = tmp_path / "persist.db"
    d = Database(p)
    d.connect(); d.migrate()
    with d.transaction() as c:
        add_student(c)
    d.close()
    d2 = Database(p)
    d2.connect()
    assert d2.fetchone("SELECT COUNT(*) n FROM students")["n"] == 1
    d2.close()


def test_prune_backups_keeps_newest(db):
    for _ in range(4):
        db.backup()
    assert db.prune_backups(keep=2) == 2
    assert len(db.list_backups()) == 2
