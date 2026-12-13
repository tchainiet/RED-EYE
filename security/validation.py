"""Input validation for registration forms and uploaded images."""
from __future__ import annotations

import re

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
STUDENT_NUMBER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_/]{2,19}$")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
FIELDS = ("full_name", "student_number", "grade_level", "section", "school_email")
LABELS = {
    "full_name": "Full legal name", "student_number": "Student ID number", "grade_level": "Grade level",
    "section": "Section", "school_email": "School email",
}
_HEIC_BRANDS = {b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1"}


def clean(value: str | None) -> str:
    return " ".join((value or "").split())


def validate_registration(values: dict, email_domain: str | None = None) -> tuple[dict, dict]:
    """Returns (cleaned_values, errors). errors maps field -> message and is empty when valid."""
    cleaned = {f: clean(values.get(f)) for f in FIELDS}
    errors: dict[str, str] = {}

    for field, value in cleaned.items():
        if not value:
            errors[field] = f"{LABELS[field]} is required."
        elif value[0] in "=+-@":  # blocks spreadsheet-formula injection in exports/Sheets
            errors[field] = f"{LABELS[field]} cannot start with '{value[0]}'."
    name = cleaned["full_name"]
    if "full_name" not in errors:
        if len(name) < 2 or len(name) > 100:
            errors["full_name"] = "Full legal name must be 2 to 100 characters."
        elif not all(ch.isalpha() or ch in " .'-," for ch in name):
            errors["full_name"] = "Full legal name can only contain letters, spaces and . ' - ,"
    if "student_number" not in errors and not STUDENT_NUMBER_RE.match(cleaned["student_number"]):
        errors["student_number"] = "Student ID number must be 3 to 20 letters, numbers, dashes or slashes."
    for field in ("grade_level", "section"):
        if field not in errors and len(cleaned[field]) > 30:
            errors[field] = f"{LABELS[field]} is too long (30 characters max)."
    if "school_email" not in errors:
        email = cleaned["school_email"].lower()
        cleaned["school_email"] = email
        if len(email) > 254 or not EMAIL_RE.match(email):
            errors["school_email"] = "Enter a valid school email address."
        elif email_domain and not email.endswith("@" + email_domain.lower()):
            errors["school_email"] = f"School email must end with @{email_domain}."
    return cleaned, errors


def sniff_image(data: bytes) -> str | None:
    """Identify an image by its first bytes (never trust the filename). Returns a mime type or None."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp" and data[8:12] in _HEIC_BRANDS:
        return "image/heic"
    return None


EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/heic": "heic"}
