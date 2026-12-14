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
        for ext in ("cogs.setup", "cogs.verification", "cogs.applications", "cogs.identification"):
            await bot.load_extension(ext)
        names = {c.name for c in bot.tree.get_commands()}
        await bot.close()
        return names
    assert {"setup", "status", "verify", "submitid", "applicationstatus", "postpanel", "myid", "myprofile",
            "acceptrules", "rules"} <= asyncio.run(run())


def test_token_is_redacted_from_logs():
    rec = logging.LogRecord("x", logging.INFO, "", 0, "login with SECRET-TOKEN-123 ok", (), None)
    RedactingFilter(["SECRET-TOKEN-123"]).filter(rec)
    assert "SECRET" not in rec.getMessage() and "[REDACTED]" in rec.getMessage()


def test_forms_and_buttons_build_without_errors(tmp_path):
    """Constructing every modal/view catches wrong custom IDs, labels or field limits before Discord does."""
    async def run():
        from cogs.applications import DecidedView, ReasonModal, ReviewView
        from cogs.verification import EditDetailsView, RegistrationModal, StartView, SubmitView
        cfg = load_config({"DISCORD_TOKEN": "t", "DISCORD_GUILD_ID": "1", "DATABASE_PATH": str(tmp_path / "c.db")})
        db = Database(cfg.database_path, backup_dir=tmp_path / "bk")
        db.connect(); db.migrate()
        bot = RedEyeBot(cfg, db)
        await bot.load_extension("cogs.verification")
        await bot.load_extension("cogs.identification")
        cog = bot.get_cog("Verification")
        modal = RegistrationModal(cog, {"full_name": "Ana Cruz"})
        assert len(modal.children) == 5  # Discord allows at most 5 inputs
        from cogs.identification import PublishRulesModal, RulesView
        modal2 = PublishRulesModal(bot.get_cog("Identification"), False, "v1.1") if bot.get_cog("Identification") else None
        ids = {c.custom_id for v in (StartView(), ReviewView(), DecidedView(), RulesView()) for c in v.children}
        assert {"redeye:rules:agree", "redeye:rules:disagree"} <= ids
        assert {"redeye:start", "redeye:rv:approve", "redeye:rv:reject", "redeye:rv:info",
                "redeye:rv:flag", "redeye:rv:viewid"} <= ids
        EditDetailsView(cog, {}, "Update application"); SubmitView(cog, 1, {})
        ReasonModal("t", "label", "hint", None)
        await bot.close()
    asyncio.run(run())
