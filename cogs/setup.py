"""Server setup: creates the five RED EYE roles and the verification/review channels."""
from __future__ import annotations

import time

import discord
from discord import app_commands
from discord.ext import commands

from security.audit import log_standalone
from security.permissions import admin_only, resolve_admin_role_id
from services import discord_helpers as dh
from services import identification_service as isvc
from ui import embeds

RED = discord.Colour.from_rgb(200, 16, 46)

# Exactly five primary roles. key -> (display name, colour)
ROLES = {
    "pending": ("Pending Member", discord.Colour.dark_grey()),
    "approved": ("Approved Member", discord.Colour.from_rgb(120, 120, 120)),
    "rejected": ("Rejected Member", discord.Colour.from_rgb(60, 60, 60)),
    "member": ("Red Pin Club Member", RED),
    "administrator": ("Administrator", discord.Colour.from_rgb(20, 20, 20)),
}

CATEGORY_NAME = "RED EYE VERIFICATION"
CHANNELS = {
    "welcome": "welcome",
    "verification": "verification",
    "review": "red-eye-review",  # private, administrators only
}


class SetupCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._announced = False

    @app_commands.command(name="setup", description="Create RED EYE roles and verification channels (administrators only).")
    @app_commands.describe(lockdown="Also hide all other channels from non-members (recommended once verification is live).")
    @app_commands.guild_only()
    @admin_only()
    async def setup(self, interaction: discord.Interaction, lockdown: bool = False):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        me = guild.me
        needed = me.guild_permissions
        if not (needed.manage_roles and needed.manage_channels):
            return await interaction.followup.send(
                "RED EYE needs the **Manage Roles** and **Manage Channels** permissions. "
                "Give them to the RED EYE role, then run /setup again.", ephemeral=True)

        db = self.bot.db
        report: list[str] = []
        roles: dict[str, discord.Role] = {}

        # --- roles (idempotent: reuse by saved ID, then by name) ---
        for key, (name, colour) in ROLES.items():
            saved = await db.arun(db.get_config, f"role.{key}")
            role = guild.get_role(int(saved)) if saved and saved.isdigit() else None
            role = role or discord.utils.get(guild.roles, name=name)
            if role is None:
                role = await guild.create_role(name=name, colour=colour, reason="RED EYE setup")
                report.append(f"Created role **{name}**")
            roles[key] = role
            await db.arun(db.set_config, f"role.{key}", str(role.id), interaction.user.id)

        # Hierarchy: RED EYE must sit above every role it assigns.
        blocked = [r.name for r in roles.values() if r >= me.top_role and r.id != me.top_role.id]
        if blocked:
            report.append("⚠ Move the **RED EYE** bot role above: " + ", ".join(blocked)
                          + " (Server Settings → Roles), otherwise it cannot assign them.")

        admin = roles["administrator"]
        member = roles["member"]
        everyone = guild.default_role

        # --- verification category and channels ---
        category = discord.utils.get(guild.categories, name=CATEGORY_NAME)
        public_overwrites = {
            everyone: discord.PermissionOverwrite(view_channel=True, send_messages=False, read_message_history=True),
            me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True, attach_files=True),
        }
        if category is None:
            category = await guild.create_category(CATEGORY_NAME, overwrites=public_overwrites, reason="RED EYE setup")
            report.append("Created category **" + CATEGORY_NAME + "**")

        for key in ("welcome", "verification"):
            saved = await db.arun(db.get_config, f"channel.{key}")
            channel = guild.get_channel(int(saved)) if saved and saved.isdigit() else None
            channel = channel or discord.utils.get(category.text_channels, name=CHANNELS[key])
            if channel is None:
                channel = await guild.create_text_channel(CHANNELS[key], category=category, reason="RED EYE setup")
                report.append(f"Created channel #{channel.name}")
            await db.arun(db.set_config, f"channel.{key}", str(channel.id), interaction.user.id)

        review_overwrites = {
            everyone: discord.PermissionOverwrite(view_channel=False),
            admin: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
            me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True, attach_files=True),
        }
        saved = await db.arun(db.get_config, "channel.review")
        review = guild.get_channel(int(saved)) if saved and saved.isdigit() else None
        review = review or discord.utils.get(guild.text_channels, name=CHANNELS["review"])
        if review is None:
            review = await guild.create_text_channel(CHANNELS["review"], overwrites=review_overwrites,
                                                     topic="Private. Administrators only.", reason="RED EYE setup")
            report.append(f"Created private channel #{review.name}")
        else:
            await review.edit(overwrites=review_overwrites)  # re-assert privacy
        await db.arun(db.set_config, "channel.review", str(review.id), interaction.user.id)

        # --- optional lockdown of every other channel ---
        locked = 0
        if lockdown:
            skip = {category.id, review.id}
            for ch in guild.channels:
                if ch.id in skip or getattr(ch, "category_id", None) == category.id:
                    continue
                try:
                    await ch.set_permissions(everyone, view_channel=False, reason="RED EYE lockdown")
                    await ch.set_permissions(member, view_channel=True, reason="RED EYE lockdown")
                    await ch.set_permissions(admin, view_channel=True, reason="RED EYE lockdown")
                    locked += 1
                except discord.Forbidden:
                    report.append(f"Could not change #{ch.name} (missing permission)")
            report.append(f"Locked {locked} channel(s) to **Red Pin Club Member** and **Administrator** only")

        await db.arun(log_standalone, db, "setup_run", actor_id=interaction.user.id,
                      details=f"lockdown={lockdown}; changes={len(report)}")

        embed = discord.Embed(title="RED EYE setup complete", colour=RED,
                              description="\n".join(f"• {line}" for line in report) or "Everything was already set up.")
        embed.set_footer(text=embeds.footer_text())
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="status", description="Show RED EYE system health (administrators only).")
    @app_commands.guild_only()
    @admin_only()
    async def status(self, interaction: discord.Interaction):
        db = self.bot.db
        ok = await db.arun(db.integrity_check)
        version = await db.arun(db.schema_version)
        role_id = await db.arun(resolve_admin_role_id, self.bot)
        embed = discord.Embed(title="RED EYE status", colour=RED)
        embed.add_field(name="Database", value="Healthy" if ok else "INTEGRITY PROBLEM", inline=True)
        embed.add_field(name="Schema", value=version or "none", inline=True)
        embed.add_field(name="Admin role set", value="Yes" if role_id else "No (run /setup)", inline=True)
        rules = await db.arun(isvc.get_current_rules, db)
        embed.add_field(name="Rules", value=rules["version"] + (" (placeholder, publish real rules)" if rules["created_by"] is None else ""), inline=True)
        embed.add_field(name="Google", value="Configured" if self.bot.config.google_enabled else "Not configured yet", inline=True)
        cfg = self.bot.config
        hosting = "Railway with a saved disk (Volume)" if cfg.on_railway and cfg.volume_mount else ("Railway, NO saved disk" if cfg.on_railway else "Local / Codespace")
        embed.add_field(name="Running on", value=hosting, inline=True)
        embed.add_field(name="Online for", value=_uptime(time.time() - self.bot.started_at), inline=True)
        last = await db.arun(db.last_backup_at)
        embed.add_field(name="Last backup", value=embeds.ts(last) if last else "none yet", inline=True)
        embed.add_field(name="ID encryption key", value="From a secret" if cfg.id_encryption_key else "Stored on the disk (set ID_ENCRYPTION_KEY)", inline=True)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @commands.Cog.listener()
    async def on_ready(self):
        """Tell the administrators when the bot (re)starts, so a crash loop never goes unnoticed."""
        if self._announced:
            return
        self._announced = True
        guild = self.bot.get_guild(self.bot.config.discord_guild_id)
        channel = dh.get_channel(guild, self.bot.db, "review") if guild else None
        if channel:
            try:
                await channel.send(embed=embeds.base("RED EYE is online", "The bot has started. If you see this often without deploying anything, check the host's logs.",
                                                     colour=embeds.DARK))
            except discord.HTTPException:
                pass


def _uptime(seconds: float) -> str:
    seconds = int(seconds)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    return (f"{days}d " if days else "") + f"{hours}h {rest // 60}m"


async def setup(bot):
    await bot.add_cog(SetupCog(bot))
