"""System settings and database backups."""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from security.audit import log_standalone
from security.permissions import admin_only, resolve_admin_role_id
from services import application_service as svc
from services import discord_helpers as dh
from services import identification_service as isvc
from services import settings_service as ssvc
from ui import embeds

log = logging.getLogger("redeye.admin")

CHANNEL_CHOICES = [app_commands.Choice(name=k.title(), value=k) for k in ssvc.CHANNEL_KEYS]
ROLE_CHOICES = [app_commands.Choice(name=k.title(), value=k) for k in ssvc.ROLE_KEYS]
OPTION_CHOICES = [app_commands.Choice(name=k, value=k) for k in ssvc.OPTIONS]
REDDIE_CHOICES = [app_commands.Choice(name=k, value=k) for k in ssvc.REDDIE_EXPRESSIONS]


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
    e.add_field(name="Applications", value=f"ID photo kept for **{bot.grace_hours()} h** after a decision\n"
                                            f"School email domain: **{domain or 'any'}**", inline=False)
    e.add_field(name="Notifications", value=f"Join notices: **{'on' if bot.setting_on('notify_join') else 'off'}**\n"
                                            f"Ping admins for new applications: **{'on' if bot.setting_on('ping_admins') else 'off'}**", inline=False)
    folder = db.get_config("setting.google_drive_folder") or bot.config.google_drive_folder_id
    sheet = db.get_config("setting.google_sheets_id") or bot.config.google_sheets_id
    e.add_field(name="Google (connected in a later phase)", value=f"Drive folder: {'set' if folder else 'not set'}\nSheets document: {'set' if sheet else 'not set'}", inline=False)
    e.add_field(name="Rules", value=f"{rules['version']}" + (" (placeholder, publish real rules)" if rules["created_by"] is None else ""))
    images = sum(1 for x in ssvc.REDDIE_EXPRESSIONS if db.get_config(f"reddie.{x}"))
    e.add_field(name="Reddie images", value=f"{images} of {len(ssvc.REDDIE_EXPRESSIONS)} set (others use the plain style)")
    return e


class Administration(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @property
    def db(self):
        return self.bot.db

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

    @systemsettings.command(name="reddie", description="Set the image Reddie shows in a situation (direct https link, or 'none').")
    @app_commands.choices(expression=REDDIE_CHOICES)
    @admin_only()
    async def reddie(self, interaction: discord.Interaction, expression: app_commands.Choice[str], url: str):
        try:
            saved = await self.db.arun(ssvc.set_reddie_image, self.db, interaction.user.id, expression.value, url)
        except svc.ServiceError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        await interaction.response.send_message(f"Reddie's **{expression.value}** image {'removed' if not saved else 'updated'}.", ephemeral=True)

    @app_commands.command(name="backup", description="Create a database backup now (administrators only).")
    @app_commands.guild_only()
    @admin_only()
    @app_commands.checks.cooldown(2, 60.0, key=lambda i: i.user.id)
    async def backup(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        try:
            path = await self.db.arun(self.db.backup, "manual backup", interaction.user.id)
            removed = await self.db.arun(self.db.prune_backups, 14)
        except Exception:  # noqa: BLE001
            log.exception("Manual backup failed")
            return await interaction.followup.send("The backup failed. Nothing was changed; check the bot's logs and try again.", ephemeral=True)
        await self.db.arun(log_standalone, self.db, "backup_created", actor_id=interaction.user.id, details=f"manual backup {path.name}")
        await interaction.followup.send(
            f"Backup **{path.name}** created ({path.stat().st_size // 1024} KB, integrity verified)."
            + (f" Removed {removed} older backup(s)." if removed else "")
            + "\nIt's stored next to the bot's database. Automatic off-server copies come in a later phase.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Administration(bot))
