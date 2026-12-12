"""Checks the bot and cogs load and register the expected commands (no Discord connection needed)."""
import asyncio
import logging

from bot import RedactingFilter, RedEyeBot
from config import load_config
from database.database import Database
from cogs.setup import ROLES


def test_exactly_five_roles_defined():
    assert len(ROLES) == 5
    assert [n for n, _ in ROLES.values()] == [
        "Pending Member", "Approved Member", "Rejected Member", "Red Pin Club Member", "Administrator"]


def test_cog_loads_and_registers_commands(tmp_path):
    async def run():
        cfg = load_config({"DISCORD_TOKEN": "t", "DISCORD_GUILD_ID": "1", "DATABASE_PATH": str(tmp_path / "b.db")})
        db = Database(cfg.database_path, backup_dir=tmp_path / "bk")
        db.connect(); db.migrate()
        bot = RedEyeBot(cfg, db)
        await bot.load_extension("cogs.setup")
        names = {c.name for c in bot.tree.get_commands()}
        await bot.close()
        return names
    assert {"setup", "status"} <= asyncio.run(run())


def test_token_is_redacted_from_logs():
    rec = logging.LogRecord("x", logging.INFO, "", 0, "login with SECRET-TOKEN-123 ok", (), None)
    RedactingFilter(["SECRET-TOKEN-123"]).filter(rec)
    assert "SECRET" not in rec.getMessage() and "[REDACTED]" in rec.getMessage()
