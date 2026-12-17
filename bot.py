"""RED EYE - Student Verification and Membership Administration System (The Red Pin Club)."""
from __future__ import annotations

import logging
import sys
import time

import discord
from discord import app_commands
from discord.ext import commands

from config import Config, ConfigError, load_config
from database.database import Database
from integrations.id_vault import IdVault, load_or_create_key
from ui import embeds

COGS = ["cogs.setup", "cogs.verification", "cogs.applications", "cogs.identification", "cogs.members",
        "cogs.dashboard", "cogs.administration", "cogs.idcard", "cogs.help"]


class RedactingFilter(logging.Filter):
    """Removes secrets (bot token, Google credentials) from every log line."""

    def __init__(self, secrets: list[str]):
        super().__init__()
        self.secrets = [s for s in secrets if s]

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        for s in self.secrets:
            msg = msg.replace(s, "[REDACTED]")
        record.msg, record.args = msg, ()
        return True


class RedEyeBot(commands.Bot):
    def __init__(self, config: Config, db: Database):
        intents = discord.Intents.default()
        intents.members = True  # needed to detect joins/leaves (enable in Developer Portal)
        super().__init__(command_prefix=commands.when_mentioned, intents=intents, help_command=None)
        self.config = config
        self.db = db
        self.started_at = time.time()
        embeds.configure(db)  # messages read the club name from the settings
        data_dir = config.database_path.parent
        key, generated = load_or_create_key(config.id_encryption_key, data_dir / ".id_key")
        if generated:
            logging.getLogger("redeye").warning(
                "ID_ENCRYPTION_KEY is not set; using a locally generated key file. Set the secret for real use.")
        self.vault = IdVault(data_dir / "id_uploads", key)
        self.tree.on_error = self.on_app_command_error

    # Settings an administrator can change with /systemsettings override the environment defaults.
    def grace_hours(self) -> int:
        raw = self.db.get_config("setting.photo_grace_hours")
        return int(raw) if raw and raw.isdigit() else self.config.id_photo_grace_hours

    def email_domain(self) -> str | None:
        raw = self.db.get_config("setting.email_domain")
        if raw is None:
            return self.config.school_email_domain
        return None if raw in ("", "none") else raw

    def setting_on(self, name: str, default: bool = True) -> bool:
        raw = self.db.get_config(f"setting.{name}")
        return default if raw is None else raw == "on"

    async def setup_hook(self) -> None:
        applied = await self.db.arun(self.db.migrate)
        if applied:
            logging.getLogger("redeye").info("Database migrated: %s", ", ".join(applied))
        for cog in COGS:
            await self.load_extension(cog)
        guild = discord.Object(id=self.config.discord_guild_id)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    async def on_ready(self) -> None:
        logging.getLogger("redeye").info("RED EYE online as %s", self.user)

    async def on_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.CommandOnCooldown):
            text = f"Slow down a little. Try again in {error.retry_after:.0f} seconds."
        elif isinstance(error, app_commands.CheckFailure):
            text = str(error) or "You are not authorized to use this command."
        else:
            logging.getLogger("redeye").exception("Command error", exc_info=error)
            text = "Something went wrong on our side. Please try again, or contact an administrator."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.response.send_message(text, ephemeral=True)
        except discord.HTTPException:
            pass

    async def close(self) -> None:
        await super().close()
        self.db.close()


def main() -> int:
    try:
        config = load_config()
    except ConfigError as exc:
        print(f"RED EYE cannot start: {exc}", file=sys.stderr)
        return 1

    logging.basicConfig(level=config.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for handler in logging.getLogger().handlers:
        handler.addFilter(RedactingFilter(config.secrets()))

    problem = config.hosting_problem()
    if problem:
        print(f"RED EYE will not start: {problem}", file=sys.stderr)
        return 1

    db = Database(config.database_path, backup_dir=config.data_dir / "backups")  # backups live on the same saved disk
    db.connect()
    logging.getLogger("redeye").info("Database: %s (backups in %s)", config.database_path, config.data_dir / "backups")
    bot = RedEyeBot(config, db)
    bot.run(config.discord_token, log_handler=None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
