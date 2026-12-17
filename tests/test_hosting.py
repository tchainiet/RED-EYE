import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import load_config

ROOT = Path(__file__).resolve().parent.parent
BASE = {"DISCORD_TOKEN": "t", "DISCORD_GUILD_ID": "1"}


# ---------- where the data lives ----------
def test_database_defaults_to_the_railway_volume():
    c = load_config({**BASE, "RAILWAY_VOLUME_MOUNT_PATH": "/data"})
    assert c.database_path == Path("/data/redeye.db") and c.data_dir == Path("/data")


def test_explicit_database_path_wins_and_local_default_is_unchanged():
    assert load_config({**BASE, "DATABASE_PATH": "/x/y.db", "RAILWAY_VOLUME_MOUNT_PATH": "/data"}).database_path == Path("/x/y.db")
    assert load_config(BASE).database_path == Path("data/redeye.db")


# ---------- refusing to run where records would be lost ----------
RAIL = {**BASE, "RAILWAY_PROJECT_ID": "p1"}


def test_railway_without_a_volume_refuses_to_start():
    problem = load_config(RAIL).hosting_problem()
    assert problem and "Volume" in problem


def test_railway_with_a_volume_is_fine():
    assert load_config({**RAIL, "RAILWAY_VOLUME_MOUNT_PATH": "/data"}).hosting_problem() is None


def test_database_path_outside_the_volume_is_refused():
    problem = load_config({**RAIL, "RAILWAY_VOLUME_MOUNT_PATH": "/data", "DATABASE_PATH": "/app/data/redeye.db"}).hosting_problem()
    assert problem and "outside" in problem


def test_ephemeral_override_and_local_runs_are_allowed():
    assert load_config({**RAIL, "ALLOW_EPHEMERAL_STORAGE": "1"}).hosting_problem() is None
    assert load_config(BASE).hosting_problem() is None  # Codespaces / laptop


# ---------- automatic backups ----------
def test_backup_runs_only_when_due_and_keeps_recent_ones(db):
    first = db.backup_if_due()
    assert first and first.exists()
    assert db.backup_if_due() is None  # a restart right after must not create (or rotate out) backups
    old = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat(timespec="seconds")
    with db.transaction() as c:
        c.execute("UPDATE backup_history SET created_at = ?", (old,))
    assert db.backup_if_due() is not None
    assert len(db.list_backups()) == 2


def test_old_backups_are_pruned(db):
    for _ in range(20):
        db.backup()
    db.backup_if_due(keep=5)  # nothing due, so nothing pruned
    assert len(db.list_backups()) == 20
    with db.transaction() as c:
        c.execute("UPDATE backup_history SET created_at = '2000-01-01T00:00:00+00:00'")
    db.backup_if_due(keep=5)
    assert len(db.list_backups()) == 5


# ---------- deployment files ----------
def test_deployment_files_are_valid_and_safe():
    cfg = json.loads((ROOT / "railway.json").read_text())
    assert cfg["build"]["builder"] == "DOCKERFILE" and cfg["deploy"]["restartPolicyType"] == "ON_FAILURE"
    docker = (ROOT / "Dockerfile").read_text()
    assert "requirements.txt" in docker and 'CMD ["python", "bot.py"]' in docker
    ignore = (ROOT / ".dockerignore").read_text().split()
    assert {".env", "data/", ".git"} <= set(ignore)  # secrets and local data never go into the image
    assert ".env" in (ROOT / ".gitignore").read_text().split()


def test_every_third_party_library_is_in_requirements():
    needed = {"discord", "dotenv", "cryptography", "pillow", "barcode", "tzdata"}
    listed = {line.split(">")[0].split("=")[0].split(".py")[0].strip().lower().replace("python-", "")
              for line in (ROOT / "requirements.txt").read_text().splitlines() if line.strip()}
    assert needed <= listed, needed - listed


# ---------- restoring ----------
def test_describe_backup_reports_contents_and_rejects_bad_files(db, tmp_path):
    import pytest
    from database.database import DatabaseError, describe_backup
    from services import application_service as svc
    from tests.test_verification import submitted
    submitted(db)
    path = db.backup()
    info = describe_backup(path)
    assert info["applications"] == 1 and info["students"] == 0 and info["events"] >= 1 and info["schema"].startswith("00")
    bad = tmp_path / "junk.db"
    bad.write_bytes(b"not a database" * 100)
    with pytest.raises(DatabaseError):
        describe_backup(bad)
    import sqlite3
    other = tmp_path / "other.db"
    c = sqlite3.connect(other); c.execute("CREATE TABLE x(a)"); c.commit(); c.close()
    with pytest.raises(DatabaseError, match="not a RED EYE backup"):
        describe_backup(other)
    with pytest.raises(DatabaseError):
        describe_backup(tmp_path / "missing.db")
