"""Club name, ID card wording and welcome message. Administrators can change all of these at any time."""
from __future__ import annotations

from database.database import Database
from services.application_service import ServiceError
from services.settings_service import _store

DEFAULT_CLUB = "The Red Pin Club"
DEFAULT_WELCOME_TITLE = "Welcome to {club}"
DEFAULT_WELCOME_MESSAGE = (
    "Before you can enter {club}, RED EYE needs to confirm that you are a student. It takes about five minutes.\n\n"
    "**1.** Register your details\n**2.** An administrator reviews them\n**3.** Agree to the Rules and Regulations\n"
    "**4.** Receive your RED EYE ID and member card\n\n"
    "**Privacy:** your details are visible only to RED EYE administrators and are used only to verify your membership."
)
# key: (what it is, max length, may span several lines)
TEXTS = {
    "club_name": ("Club name", 60, False),
    "card_title": ("Title printed on the ID card", 50, False),
    "card_role_label": ("Role line on the ID card", 24, False),
    "welcome_title": ("Welcome message title", 100, False),
    "welcome_message": ("Welcome message", 1800, True),
}


def _raw(db: Database, key: str) -> str | None:
    return db.get_config(f"text.{key}")


def club_name(db: Database | None) -> str:
    return (_raw(db, "club_name") if db is not None else None) or DEFAULT_CLUB


def get(db: Database | None, key: str) -> str:
    raw = _raw(db, key) if db is not None else None
    if raw:
        return raw
    return {
        "club_name": DEFAULT_CLUB, "card_title": club_name(db).upper(), "card_role_label": "Member",
        "welcome_title": DEFAULT_WELCOME_TITLE, "welcome_message": DEFAULT_WELCOME_MESSAGE,
    }[key]


def render(db: Database | None, text: str) -> str:
    return text.replace("{club}", club_name(db))


def normalize(key: str, value: str) -> str:
    """Returns the text to store, or '' to go back to the default."""
    if key not in TEXTS:
        raise ServiceError("Unknown text setting.")
    label, limit, multiline = TEXTS[key]
    value = (value or "").strip()
    if value.lower() in ("default", "reset"):
        return ""
    cleaned = "".join(ch for ch in value if ch.isprintable() or (multiline and ch == "\n"))
    if not multiline and "\n" in value:
        raise ServiceError(f"{label} must be a single line.")
    cleaned = cleaned.strip()
    if not cleaned:
        raise ServiceError(f"{label} can't be empty. Type 'default' to go back to the original.")
    if len(cleaned) > limit:
        raise ServiceError(f"{label} is too long ({len(cleaned)} characters; the limit is {limit}).")
    return cleaned


def set_text(db: Database, admin_id: int, key: str, value: str) -> str:
    stored = normalize(key, value)
    _store(db, admin_id, f"text.{key}", stored, TEXTS[key][0])
    return stored
