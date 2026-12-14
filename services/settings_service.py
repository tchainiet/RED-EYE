"""Validated system settings stored in the database."""
from __future__ import annotations

import re

from database.database import Database, utcnow
from security.audit import log_event
from services.application_service import ServiceError

CHANNEL_KEYS = ("verification", "review", "welcome")
ROLE_KEYS = ("pending", "approved", "rejected", "member", "administrator")
REDDIE_EXPRESSIONS = ("default", "welcome", "upload", "review", "submitted", "request", "approved", "rejected",
                      "rules", "admitted", "error", "status")
_DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9\-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9\-]*[a-z0-9])?)+$")
_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{10,120}$")

OPTIONS = {
    "photo_grace_hours": "Hours an ID photo is kept after a final decision (0-720)",
    "email_domain": "Required school email domain, or 'none'",
    "notify_join": "Tell administrators when someone joins (on/off)",
    "ping_admins": "Ping the Administrator role for new applications (on/off)",
    "google_drive_folder": "Google Drive folder ID (used from the Google phase)",
    "google_sheets_id": "Google Sheets document ID (used from the Google phase)",
}


def normalize_option(name: str, value: str) -> str:
    value = (value or "").strip()
    if name not in OPTIONS:
        raise ServiceError("Unknown setting.")
    if name == "photo_grace_hours":
        if not value.isdigit() or not 0 <= int(value) <= 720:
            raise ServiceError("Enter a whole number of hours from 0 to 720.")
        return str(int(value))
    if name == "email_domain":
        value = value.lstrip("@").lower()
        if value in ("none", ""):
            return "none"
        if not _DOMAIN_RE.match(value):
            raise ServiceError("Enter a domain like school.edu.ph, or 'none'.")
        return value
    if name in ("notify_join", "ping_admins"):
        if value.lower() not in ("on", "off"):
            raise ServiceError("Use 'on' or 'off'.")
        return value.lower()
    if value.lower() == "none":
        return ""
    if not _ID_RE.match(value):
        raise ServiceError("That doesn't look like a Google ID (letters, numbers, - and _ only). Use 'none' to clear it.")
    return value


def _store(db: Database, admin_id: int, key: str, value: str, label: str) -> str | None:
    with db.transaction() as conn:
        row = conn.execute("SELECT value FROM system_config WHERE key=?", (key,)).fetchone()
        old = row["value"] if row else None
        conn.execute("INSERT INTO system_config(key, value, updated_by, updated_at) VALUES(?,?,?,?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                     (key, value, admin_id, utcnow()))
        log_event(conn, "settings_changed", actor_id=admin_id, details=f"{label} changed", previous_status=old, new_status=value)
        return old


def set_option(db: Database, admin_id: int, name: str, value: str) -> str:
    normalized = normalize_option(name, value)
    _store(db, admin_id, f"setting.{name}", normalized, name)
    return normalized


def set_channel(db: Database, admin_id: int, which: str, channel_id: int) -> None:
    if which not in CHANNEL_KEYS:
        raise ServiceError("Unknown channel setting.")
    _store(db, admin_id, f"channel.{which}", str(channel_id), f"{which} channel")


def set_role(db: Database, admin_id: int, which: str, role_id: int) -> None:
    if which not in ROLE_KEYS:
        raise ServiceError("Unknown role setting.")
    _store(db, admin_id, f"role.{which}", str(role_id), f"{which} role")


def set_reddie_image(db: Database, admin_id: int, expression: str, url: str) -> str:
    if expression not in REDDIE_EXPRESSIONS:
        raise ServiceError("Unknown Reddie expression.")
    url = (url or "").strip()
    if url.lower() == "none":
        url = ""
    elif not (url.startswith("https://") and len(url) <= 500 and " " not in url):
        raise ServiceError("Use a direct https:// link to an image, or 'none' to remove it.")
    _store(db, admin_id, f"reddie.{expression}", url, f"Reddie image '{expression}'")
    return url
