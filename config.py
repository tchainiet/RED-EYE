"""Configuration loaded from environment variables. Secrets never live in code."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # python-dotenv is optional on hosts that inject env vars
    pass


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


def _int_or_none(name: str, env: dict) -> int | None:
    raw = (env.get(name) or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number (got a non-numeric value).") from exc


@dataclass(frozen=True)
class Config:
    discord_token: str
    discord_guild_id: int
    discord_client_id: int | None
    database_path: Path
    google_service_account_json: str | None
    google_drive_folder_id: str | None
    google_sheets_id: str | None
    admin_role_id: int | None
    verification_channel_id: int | None
    review_channel_id: int | None
    id_photo_grace_hours: int
    id_encryption_key: str | None
    school_email_domain: str | None
    log_level: str
    on_railway: bool = False
    volume_mount: Path | None = None
    allow_ephemeral: bool = False

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_service_account_json and self.google_drive_folder_id)

    @property
    def data_dir(self) -> Path:
        return self.database_path.parent

    def hosting_problem(self) -> str | None:
        """On a cloud host, refuse to run without a saved disk: the student registry would vanish on redeploy."""
        if not self.on_railway or self.allow_ephemeral:
            return None
        if self.volume_mount is None:
            return ("No Volume is attached to this service, so the student records would be deleted at every redeploy. "
                    "Attach a Volume mounted at /data (see DEPLOY.md), then redeploy.")
        try:
            self.database_path.resolve().relative_to(self.volume_mount.resolve())
        except ValueError:
            return (f"DATABASE_PATH points outside the Volume ({self.volume_mount}), so records would not be saved. "
                    "Remove the DATABASE_PATH variable, or point it inside the Volume.")
        return None

    def secrets(self) -> list[str]:
        """Values that must never appear in logs."""
        return [s for s in (self.discord_token, self.google_service_account_json, self.id_encryption_key) if s]


def _database_path(env: dict) -> Path:
    """Explicit DATABASE_PATH wins; on Railway with a Volume the database lives on the Volume automatically."""
    explicit = (env.get("DATABASE_PATH") or "").strip()
    if explicit:
        return Path(explicit)
    mount = (env.get("RAILWAY_VOLUME_MOUNT_PATH") or "").strip()
    return Path(mount) / "redeye.db" if mount else Path("data/redeye.db")


def load_config(env: dict | None = None) -> Config:
    env = dict(os.environ) if env is None else env

    token = (env.get("DISCORD_TOKEN") or "").strip()
    if not token:
        raise ConfigError("DISCORD_TOKEN is missing. Set it in your hosting provider's secret settings.")
    guild_id = _int_or_none("DISCORD_GUILD_ID", env)
    if guild_id is None:
        raise ConfigError("DISCORD_GUILD_ID is missing. It is your Discord server's ID.")

    grace_raw = (env.get("ID_PHOTO_GRACE_HOURS") or "24").strip()
    try:
        grace = int(grace_raw)
    except ValueError as exc:
        raise ConfigError("ID_PHOTO_GRACE_HOURS must be a whole number.") from exc
    if grace < 0:
        raise ConfigError("ID_PHOTO_GRACE_HOURS cannot be negative.")

    return Config(
        discord_token=token,
        discord_guild_id=guild_id,
        discord_client_id=_int_or_none("DISCORD_CLIENT_ID", env),
        database_path=_database_path(env),
        google_service_account_json=(env.get("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip() or None,
        google_drive_folder_id=(env.get("GOOGLE_DRIVE_FOLDER_ID") or "").strip() or None,
        google_sheets_id=(env.get("GOOGLE_SHEETS_ID") or "").strip() or None,
        admin_role_id=_int_or_none("ADMIN_ROLE_ID", env),
        verification_channel_id=_int_or_none("VERIFICATION_CHANNEL_ID", env),
        review_channel_id=_int_or_none("REVIEW_CHANNEL_ID", env),
        id_photo_grace_hours=grace,
        id_encryption_key=(env.get("ID_ENCRYPTION_KEY") or "").strip() or None,
        school_email_domain=((env.get("SCHOOL_EMAIL_DOMAIN") or "").strip().lstrip("@").lower() or None),
        log_level=(env.get("LOG_LEVEL") or "INFO").strip().upper(),
        on_railway=bool((env.get("RAILWAY_PROJECT_ID") or env.get("RAILWAY_SERVICE_ID") or "").strip()),
        volume_mount=Path(env["RAILWAY_VOLUME_MOUNT_PATH"]) if (env.get("RAILWAY_VOLUME_MOUNT_PATH") or "").strip() else None,
        allow_ephemeral=(env.get("ALLOW_EPHEMERAL_STORAGE") or "").strip() == "1",
    )
