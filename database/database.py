"""SQLite access layer: connection, transactions, migrations, backups, restore.

SQLite is the authoritative source of truth for RED EYE.
Calls are synchronous and protected by a lock; the bot runs them with
`await db.arun(db.method, ...)` so the Discord event loop is never blocked.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

log = logging.getLogger("redeye.db")

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
DEFAULT_BACKUP_DIR = Path(__file__).parent / "backups"


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DatabaseError(RuntimeError):
    pass


class Database:
    def __init__(self, path: str | Path, backup_dir: str | Path | None = None):
        self.path = Path(path)
        self.backup_dir = Path(backup_dir) if backup_dir else DEFAULT_BACKUP_DIR
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    # ---------- connection ----------
    def connect(self) -> None:
        with self._lock:
            if self._conn is not None:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute("PRAGMA busy_timeout = 5000")
            self._conn = conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise DatabaseError("Database is not connected.")
        return self._conn

    async def arun(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run a blocking database method off the event loop."""
        return await asyncio.to_thread(func, *args, **kwargs)

    # ---------- queries ----------
    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """All-or-nothing unit of work. Any exception rolls everything back."""
        with self._lock:
            conn = self.conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.execute(sql, params)

    def fetchone(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(sql, params).fetchone()

    def fetchall(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    # ---------- migrations ----------
    def migrate(self, migrations_dir: Path | None = None) -> list[str]:
        """Apply any unapplied migrations in filename order. Returns the ones applied."""
        directory = migrations_dir or MIGRATIONS_DIR
        with self._lock:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            done = {r["name"] for r in self.fetchall("SELECT name FROM schema_migrations")}
            applied: list[str] = []
            for sql_file in sorted(directory.glob("*.sql")):
                if sql_file.name in done:
                    continue
                script = sql_file.read_text(encoding="utf-8")
                try:
                    self.conn.executescript(
                        "BEGIN IMMEDIATE;\n" + script + "\n"
                        f"INSERT INTO schema_migrations(name, applied_at) VALUES('{sql_file.name}', '{utcnow()}');\n"
                        "COMMIT;"
                    )
                except Exception:
                    if self.conn.in_transaction:
                        self.conn.execute("ROLLBACK")
                    log.exception("Migration %s failed and was rolled back", sql_file.name)
                    raise
                applied.append(sql_file.name)
                log.info("Applied migration %s", sql_file.name)
            return applied

    def schema_version(self) -> str | None:
        row = self.fetchone("SELECT name FROM schema_migrations ORDER BY name DESC LIMIT 1")
        return row["name"] if row else None

    # ---------- system config ----------
    def get_config(self, key: str, default: str | None = None) -> str | None:
        row = self.fetchone("SELECT value FROM system_config WHERE key = ?", (key,))
        return row["value"] if row and row["value"] is not None else default

    def set_config(self, key: str, value: str | None, updated_by: int | None = None) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO system_config(key, value, updated_by, updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                (key, value, updated_by, utcnow()),
            )

    # ---------- health ----------
    def integrity_check(self) -> bool:
        row = self.fetchone("PRAGMA integrity_check")
        return bool(row) and row[0] == "ok"

    # ---------- backup / restore ----------
    def backup(self, reason: str = "manual", created_by: int | None = None) -> Path:
        """Create a consistent snapshot using SQLite's online backup API."""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        dest = self.backup_dir / f"redeye-{stamp}.db"
        counter = 1
        while dest.exists():
            dest = self.backup_dir / f"redeye-{stamp}-{counter}.db"
            counter += 1
        try:
            with self._lock:
                target = sqlite3.connect(dest)
                try:
                    self.conn.backup(target)
                finally:
                    target.close()
            if not _backup_is_valid(dest):
                raise DatabaseError("Backup file failed its integrity check.")
        except Exception as exc:
            dest.unlink(missing_ok=True)
            self._record_backup(dest.name, None, reason, "failed", str(exc)[:300], created_by)
            raise
        self._record_backup(dest.name, dest.stat().st_size, reason, "ok", None, created_by)
        return dest

    def _record_backup(self, name, size, reason, status, detail, created_by) -> None:
        try:
            with self.transaction() as conn:
                conn.execute(
                    "INSERT INTO backup_history(file_name,size_bytes,reason,status,detail,created_by,created_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (name, size, reason, status, detail, created_by, utcnow()),
                )
        except Exception:
            log.exception("Could not record backup history")

    def last_backup_at(self) -> str | None:
        row = self.fetchone("SELECT created_at FROM backup_history WHERE status='ok' ORDER BY id DESC LIMIT 1")
        return row["created_at"] if row else None

    def backup_if_due(self, reason: str = "automatic backup", max_age_hours: int = 20, keep: int = 14) -> Path | None:
        """Back up unless a good backup already exists from the last few hours (so restarts never churn old backups)."""
        last = self.last_backup_at()
        if last:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(last)
            if age.total_seconds() < max_age_hours * 3600:
                return None
        path = self.backup(reason=reason)
        self.prune_backups(keep)
        return path

    def list_backups(self) -> list[Path]:
        if not self.backup_dir.exists():
            return []
        return sorted(self.backup_dir.glob("redeye-*.db"), reverse=True)

    def prune_backups(self, keep: int = 14) -> int:
        removed = 0
        for old in self.list_backups()[keep:]:
            old.unlink(missing_ok=True)
            removed += 1
        return removed

    def restore(self, backup_path: str | Path) -> Path:
        """Replace the live database with a backup. Returns the safety copy of the old DB.

        The backup is verified first; the current database is saved before anything changes.
        """
        backup_path = Path(backup_path)
        if not backup_path.exists():
            raise DatabaseError("Backup file not found.")
        if not _backup_is_valid(backup_path):
            raise DatabaseError("Backup failed its integrity check; the live database was not touched.")
        with self._lock:
            safety = self.backup(reason="pre-restore safety copy")
            self.close()
            try:
                for suffix in ("-wal", "-shm"):
                    Path(str(self.path) + suffix).unlink(missing_ok=True)
                shutil.copy2(backup_path, self.path)
            finally:
                self.connect()
            self.migrate()  # bring an older backup up to the current schema
            return safety


REQUIRED_TABLES = ("students", "applications", "audit_logs", "schema_migrations", "system_config")


def describe_backup(path: Path) -> dict:
    """Open a backup read-only and report what's in it; refuses anything that isn't a healthy RED EYE database."""
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise DatabaseError("That file is damaged (it failed its integrity check).")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not set(REQUIRED_TABLES) <= tables:
                raise DatabaseError("That file is a database, but not a RED EYE backup.")
            one = lambda q: conn.execute(q).fetchone()[0]  # noqa: E731
            return {"students": one("SELECT COUNT(*) FROM students"), "applications": one("SELECT COUNT(*) FROM applications"),
                    "events": one("SELECT COUNT(*) FROM audit_logs"), "last_event": one("SELECT MAX(created_at) FROM audit_logs"),
                    "schema": one("SELECT MAX(name) FROM schema_migrations")}
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise DatabaseError("That file is not a readable RED EYE backup.") from exc


def _backup_is_valid(path: Path) -> bool:
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            return bool(row) and row[0] == "ok"
        finally:
            conn.close()
    except sqlite3.Error:
        return False
