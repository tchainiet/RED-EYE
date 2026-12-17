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
        from bot import COGS
        for ext in COGS:
            await bot.load_extension(ext)
        names = {c.name for c in bot.tree.get_commands()}
        await bot.close()
        return names
    assert {"setup", "status", "verify", "idcard", "applicationstatus", "postpanel", "myid", "myprofile",
            "acceptrules", "rules", "approve", "reject", "requestinformation", "flag", "suspend", "reinstate", "revoke",
            "memberinfo", "lookup", "editmember", "export", "updateprofile", "auditlogs", "dashboard", "systemsettings",
            "backup", "restore", "help"} <= asyncio.run(run())


def test_token_is_redacted_from_logs():
    rec = logging.LogRecord("x", logging.INFO, "", 0, "login with SECRET-TOKEN-123 ok", (), None)
    RedactingFilter(["SECRET-TOKEN-123"]).filter(rec)
    assert "SECRET" not in rec.getMessage() and "[REDACTED]" in rec.getMessage()


def test_forms_and_buttons_build_without_errors(tmp_path):
    """Constructing every modal/view catches wrong custom IDs, labels or field limits before Discord does."""
    async def run():
        from cogs.applications import LegacyIdView, ReasonModal, ReviewView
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
        ids = {c.custom_id for v in (StartView(), ReviewView(), LegacyIdView(), RulesView()) for c in v.children}
        assert {"redeye:rules:agree", "redeye:rules:disagree"} <= ids
        assert {"redeye:start", "redeye:rv:approve", "redeye:rv:reject", "redeye:rv:info",
                "redeye:rv:flag", "redeye:rv:viewid"} <= ids
        EditDetailsView(cog, {}, "Update application"); SubmitView(cog, 1, {})
        ReasonModal("t", "label", "hint", None)
        await bot.close()
    asyncio.run(run())


def test_every_dashboard_screen_renders(tmp_path):
    """Builds all six sections (list and detail views) against real data to catch broken components."""
    async def run():
        from types import SimpleNamespace
        from cogs.dashboard import APP_FILTERS, AUDIT_FILTERS, DState
        from services import application_service as svc
        from services import identification_service as isvc
        from tests.test_verification import GOOD, submitted
        cfg = load_config({"DISCORD_TOKEN": "t", "DISCORD_GUILD_ID": "1", "DATABASE_PATH": str(tmp_path / "d.db")})
        db = Database(cfg.database_path, backup_dir=tmp_path / "bk")
        db.connect(); db.migrate()
        bot = RedEyeBot(cfg, db)
        from bot import COGS
        for ext in COGS:
            await bot.load_extension(ext)
        app = submitted(db, 111).application
        svc.approve(db, app["id"], 900); isvc.complete_admission(db, app["id"], 111)
        submitted(db, 222, {**GOOD, "student_number": "2024-0002", "school_email": "b@school.edu"}, "b.enc")
        sid = db.fetchone("SELECT id FROM students")["id"]
        dash = bot.get_cog("Dashboard")
        source = SimpleNamespace(guild=None)
        states = [DState(1, "overview"), DState(1, "settings"), DState(1, "applications"), DState(1, "members"),
                  DState(1, "members", query="ana"), DState(1, "members", query="zzz"), DState(1, "members", student_id=sid),
                  DState(1, "registry"), DState(1, "registry", reg_filter="active", query="ana"), DState(1, "audit"),
                  DState(1, "applications", app_id=app["id"]), DState(1, "applications", app_id=2)]
        states += [DState(1, "applications", app_filter=k) for k in APP_FILTERS]
        states += [DState(1, "audit", audit_filter=k) for k in AUDIT_FILTERS]
        for st in states:
            embed, view = await dash.build(st, source)
            assert embed.title and len(view.children) >= 1 and len(view.children) <= 25
            assert all(c.row is None or c.row <= 4 for c in view.children)
            view.stop()
        await bot.close()
    asyncio.run(run())
