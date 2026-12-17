"""System settings and database backups."""
from __future__ import annotations

import asyncio
import io
import logging

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.members import ConfirmView
from database.database import DatabaseError, describe_backup
from security.audit import log_standalone
from security.permissions import admin_only, resolve_admin_role_id
from services import application_service as svc
from services import discord_helpers as dh
from services import identification_service as isvc
from services import settings_service as ssvc
from services import branding as bsvc
from services import idcard
from ui import embeds

log = logging.getLogger("redeye.admin")

CHANNEL_CHOICES = [app_commands.Choice(name=k.title(), value=k) for k in ssvc.CHANNEL_KEYS]
ROLE_CHOICES = [app_commands.Choice(name=k.title(), value=k) for k in ssvc.ROLE_KEYS]
OPTION_CHOICES = [app_commands.Choice(name=k, value=k) for k in ssvc.OPTIONS]
TEXT_CHOICES = [app_commands.Choice(name=v[0], value=k) for k, v in bsvc.TEXTS.items() if k not in ("welcome_title", "welcome_message")]


async def settings_embed(bot, guild: discord.Guild | None) -> discord.Embed:
    db = bot.db

    def chan(key):
        c = dh.get_channel(guild, db, key) if guild else None
        return c.mention if c else "not set"

    def role(key):
        r = dh.get_role(guild, db, key) if guild else None
        return r.mention if r else "not set"

    rules = await db.arun(isvc.get_current_rules, db)
    domain = bot.email_domain()
    e = embeds.base("System settings", "Change these with **/systemsettings**.", colour=embeds.DARK)
    e.add_field(name="Channels", value=f"Verification: {chan('verification')}\nReview: {chan('review')}\nWelcome: {chan('welcome')}", inline=False)
    e.add_field(name="Roles", value="\n".join(f"{k.title()}: {role(k)}" for k in ssvc.ROLE_KEYS), inline=False)
    e.add_field(name="Branding", value=f"Club name: **{bsvc.club_name(db)}**\nCard title: **{bsvc.get(db, 'card_title')}**\n"
                                        f"Card role line: **{bsvc.get(db, 'card_role_label')}**\nWelcome title: {bsvc.get(db, 'welcome_title')[:80]}", inline=False)
    e.add_field(name="Applications", value=f"School email domain: **{domain or 'any'}**", inline=False)
    e.add_field(name="Notifications", value=f"Join notices: **{'on' if bot.setting_on('notify_join') else 'off'}**\n"
                                            f"Ping admins for new applications: **{'on' if bot.setting_on('ping_admins') else 'off'}**", inline=False)
    folder = db.get_config("setting.google_drive_folder") or bot.config.google_drive_folder_id
    sheet = db.get_config("setting.google_sheets_id") or bot.config.google_sheets_id
    e.add_field(name="Google (connected in a later phase)", value=f"Drive folder: {'set' if folder else 'not set'}\nSheets document: {'set' if sheet else 'not set'}", inline=False)
    e.add_field(name="Rules", value=f"{rules['version']}" + (" (placeholder, publish real rules)" if rules["created_by"] is None else ""))
    return e


class WelcomeModal(discord.ui.Modal):
    def __init__(self, cog: "Administration"):
        super().__init__(title="Welcome message", timeout=900)
        self.cog = cog
        db = cog.db
        self.title_input = discord.ui.TextInput(label="Title ({club} = club name)", default=bsvc.get(db, "welcome_title")[:100], max_length=100)
        self.message_input = discord.ui.TextInput(label="Message ({club} = club name; type 'default' to reset)", style=discord.TextStyle.paragraph,
                                                  default=bsvc.get(db, "welcome_message")[:1800], max_length=1800)
        self.add_item(self.title_input)
        self.add_item(self.message_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        db = self.cog.db
        try:
            await db.arun(bsvc.set_text, db, interaction.user.id, "welcome_title", self.title_input.value)
            await db.arun(bsvc.set_text, db, interaction.user.id, "welcome_message", self.message_input.value)
        except svc.ServiceError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        await interaction.response.send_message("Welcome message saved. This is how it looks (run /postpanel to refresh the panel):",
                                                embed=embeds.welcome(), ephemeral=True)


class Administration(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @property
    def db(self):
        return self.bot.db

    async def cog_load(self) -> None:
        self.daily_backup.start()

    async def cog_unload(self) -> None:
        self.daily_backup.cancel()

    @tasks.loop(hours=6)
    async def daily_backup(self):
        """Checks every 6 hours and backs up when the last good backup is over 20 hours old."""
        try:
            path = await self.db.arun(self.db.backup_if_due, "automatic daily backup")
            if path:
                await self.db.arun(log_standalone, self.db, "backup_created", details=f"automatic backup {path.name}")
                log.info("Automatic backup created: %s", path.name)
        except Exception:  # noqa: BLE001
            log.exception("Automatic backup failed")
            guild = self.bot.get_guild(self.bot.config.discord_guild_id)
            channel = dh.get_channel(guild, self.db, "review") if guild else None
            if channel:
                try:
                    await channel.send(embed=embeds.base("Automatic backup FAILED", "The daily database backup did not complete. "
                                                         "Run /backup to try again and check the bot's logs.", colour=discord.Colour.red()))
                except discord.HTTPException:
                    pass

    @daily_backup.before_loop
    async def _before_backup(self):
        await self.bot.wait_until_ready()

    systemsettings = app_commands.Group(name="systemsettings", description="Configure RED EYE (administrators only).", guild_only=True)

    @systemsettings.command(name="view", description="Show the current settings.")
    @admin_only()
    async def view(self, interaction: discord.Interaction):
        await interaction.response.send_message(embed=await settings_embed(self.bot, interaction.guild), ephemeral=True)

    @systemsettings.command(name="channel", description="Choose the verification, review or welcome channel.")
    @app_commands.choices(which=CHANNEL_CHOICES)
    @admin_only()
    async def channel(self, interaction: discord.Interaction, which: app_commands.Choice[str], channel: discord.TextChannel):
        await self.db.arun(ssvc.set_channel, self.db, interaction.user.id, which.value, channel.id)
        extra = " Run /postpanel to post the registration panel there." if which.value == "verification" else ""
        if which.value == "review":
            extra = " Existing application messages stay in the old channel; new ones appear here. Make sure only administrators can see it."
        await interaction.response.send_message(f"{which.name} channel is now {channel.mention}.{extra}", ephemeral=True)

    @systemsettings.command(name="role", description="Choose which Discord role is used for a RED EYE status.")
    @app_commands.choices(which=ROLE_CHOICES)
    @admin_only()
    async def role(self, interaction: discord.Interaction, which: app_commands.Choice[str], role: discord.Role):
        if role.is_default() or role.managed:
            return await interaction.response.send_message("Pick a normal role (not @everyone or a bot role).", ephemeral=True)
        await self.db.arun(ssvc.set_role, self.db, interaction.user.id, which.value, role.id)
        await interaction.response.send_message(f"{which.name} role is now {role.mention}. Keep the RED EYE role above it in Server Settings → Roles.",
                                                ephemeral=True)

    @systemsettings.command(name="option", description="Change a numeric or on/off setting.")
    @app_commands.describe(name="The setting", value="New value (see /systemsettings view for what each does)")
    @app_commands.choices(name=OPTION_CHOICES)
    @admin_only()
    async def option(self, interaction: discord.Interaction, name: app_commands.Choice[str], value: str):
        try:
            saved = await self.db.arun(ssvc.set_option, self.db, interaction.user.id, name.value, value)
        except svc.ServiceError as exc:
            return await interaction.response.send_message(f"{exc}\n*{ssvc.OPTIONS[name.value]}*", ephemeral=True)
        await interaction.response.send_message(f"**{name.value}** is now `{saved or 'cleared'}`.", ephemeral=True)

    @systemsettings.command(name="text", description="Change the club name or the wording printed on member ID cards.")
    @app_commands.describe(value="The new text. Type 'default' to go back to the original.")
    @app_commands.choices(setting=TEXT_CHOICES)
    @admin_only()
    async def text(self, interaction: discord.Interaction, setting: app_commands.Choice[str], value: str):
        try:
            saved = await self.db.arun(bsvc.set_text, self.db, interaction.user.id, setting.value, value)
        except svc.ServiceError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        shown = saved or "the default"
        note = ""
        if setting.value == "club_name":
            note = "\nNew messages use it straight away. Run /postpanel to refresh the panel in the verification channel."
        await interaction.response.send_message(f"**{setting.name}** is now: {shown}{note}", ephemeral=True)

    @systemsettings.command(name="welcome", description="Edit the welcome message shown to new members.")
    @admin_only()
    async def welcome(self, interaction: discord.Interaction):
        await interaction.response.send_modal(WelcomeModal(self))

    @systemsettings.command(name="cardpreview", description="Preview the member ID card with sample details.")
    @admin_only()
    async def cardpreview(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        data = idcard.CardData(name="Sample Member Name", email="sample.member@school.edu", id_no="RE-12345678",
                               join_date=idcard.join_date_text("2026-01-15T00:00:00+00:00"), verified=True,
                               title=bsvc.get(self.db, "card_title"), role=bsvc.get(self.db, "card_role_label"))
        png = await asyncio.to_thread(idcard.render_card, data, idcard.sample_photo())
        await interaction.followup.send("Preview with sample details:", file=discord.File(io.BytesIO(png), filename="card-preview.png"), ephemeral=True)

    @app_commands.command(name="backup", description="Create a database backup now (administrators only).")
    @app_commands.describe(download="Also send me the backup file. Needs the server Administrator permission; it contains student records.")
    @app_commands.guild_only()
    @admin_only()
    @app_commands.checks.cooldown(2, 60.0, key=lambda i: i.user.id)
    async def backup(self, interaction: discord.Interaction, download: bool = False):
        if download and not interaction.user.guild_permissions.administrator:
            return await interaction.response.send_message("Downloading a backup needs the server **Administrator** permission, because the file holds private student records.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        try:
            path = await self.db.arun(self.db.backup, "manual backup", interaction.user.id)
            removed = await self.db.arun(self.db.prune_backups, 14)
        except Exception:  # noqa: BLE001
            log.exception("Manual backup failed")
            return await interaction.followup.send("The backup failed. Nothing was changed; check the bot's logs and try again.", ephemeral=True)
        await self.db.arun(log_standalone, self.db, "backup_created", actor_id=interaction.user.id, details=f"manual backup {path.name}" + (" (downloaded)" if download else ""))
        text = (f"Backup **{path.name}** created ({max(1, path.stat().st_size // 1024)} KB, integrity verified)."
                + (f" Removed {removed} older backup(s)." if removed else "")
                + "\nBackups are kept on the bot's saved disk. A backup is also made automatically every day.")
        if not download:
            return await interaction.followup.send(text + "\nUse `download: True` to get a copy you can keep elsewhere.", ephemeral=True)
        if path.stat().st_size > 9 * 1024 * 1024:
            return await interaction.followup.send(text + "\nThe file is too big to send through Discord.", ephemeral=True)
        await interaction.followup.send(text + "\n⚠ This file contains private student records. Store it somewhere safe and never share it.",
                                        file=discord.File(str(path), filename=path.name), ephemeral=True)


    async def _backup_names(self, interaction: discord.Interaction, current: str):
        names = [p.name for p in self.db.list_backups()]
        return [app_commands.Choice(name=n, value=n) for n in names if current.lower() in n.lower()][:25]

    @app_commands.command(name="restore", description="Replace the database with a backup (server Administrator only).")
    @app_commands.describe(name="One of the backups kept on the server (newest first)", file="Or upload a backup file you downloaded earlier")
    @app_commands.autocomplete(name=_backup_names)
    @app_commands.guild_only()
    @app_commands.checks.cooldown(2, 60.0, key=lambda i: i.user.id)
    async def restore(self, interaction: discord.Interaction, name: str | None = None, file: discord.Attachment | None = None):
        if not interaction.user.guild_permissions.administrator:
            return await interaction.response.send_message("Restoring replaces every record, so it needs the server **Administrator** permission.", ephemeral=True)
        if bool(name) == bool(file):
            return await interaction.response.send_message("Choose exactly one: a backup from the list (`name`) or an uploaded `file`.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        folder = self.db.backup_dir
        if name:
            if name not in {p.name for p in self.db.list_backups()}:
                return await interaction.followup.send("I can't find a backup with that name. Pick one from the list.", ephemeral=True)
            path = folder / name
        else:
            if file.size > 50 * 1024 * 1024:
                return await interaction.followup.send("That file is too large to be a RED EYE backup.", ephemeral=True)
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"uploaded-{discord.utils.utcnow():%Y%m%d-%H%M%S}.db"
            path.write_bytes(await file.read())
        try:
            info = await self.db.arun(describe_backup, path)
        except DatabaseError as exc:
            if file:
                path.unlink(missing_ok=True)
            return await interaction.followup.send(str(exc), ephemeral=True)
        admin_id = interaction.user.id

        async def go():
            safety = await self.db.arun(self.db.restore, path)
            await self.db.arun(log_standalone, self.db, "backup_restored", actor_id=admin_id, details=f"restored from {path.name}; previous state kept as {safety.name}")
            return (f"Restored from **{path.name}**. The database before the restore was saved as **{safety.name}**, "
                    "so you can undo this with /restore if needed.")

        summary = (f"**{path.name}** contains {info['students']} student(s), {info['applications']} application(s) and {info['events']} audit event(s); "
                   f"last activity {embeds.ts(info['last_event'])}.\n\nReplace the live database with it? Anything newer than this backup will be lost "
                   "(a safety copy of the current database is kept first).")
        await interaction.followup.send(summary, view=ConfirmView(admin_id, go), ephemeral=True)


async def setup(bot):
    await bot.add_cog(Administration(bot))
