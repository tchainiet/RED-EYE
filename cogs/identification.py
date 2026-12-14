"""Rules and Regulations, RED EYE ID, final admission, and the student's own record."""
from __future__ import annotations

import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from security.audit import log_standalone
from security.permissions import admin_only
from services import application_service as svc
from services import discord_helpers as dh
from services import identification_service as isvc
from ui import embeds

log = logging.getLogger("redeye.identification")


class RulesView(discord.ui.View):
    """Persistent: works in DMs and survives restarts. Who is clicking decides what it does."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="I AGREE", style=discord.ButtonStyle.success, custom_id="redeye:rules:agree")
    async def agree(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.client.get_cog("Identification").on_agree(interaction)

    @discord.ui.button(label="I DISAGREE", style=discord.ButtonStyle.danger, custom_id="redeye:rules:disagree")
    async def disagree(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.client.get_cog("Identification").on_disagree(interaction)


class PublishRulesModal(discord.ui.Modal):
    def __init__(self, cog: "Identification", require: bool, suggested: str):
        super().__init__(title="Publish Rules and Regulations", timeout=1200)
        self.cog, self.require = cog, require
        self.version = discord.ui.TextInput(label="Version (for example v1.1 or v2.0)", default=suggested, max_length=12)
        self.content = discord.ui.TextInput(label="Full rules text", style=discord.TextStyle.paragraph,
                                            max_length=isvc.MAX_RULES_CHARS, min_length=20)
        self.add_item(self.version)
        self.add_item(self.content)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_publish(interaction, self.version.value, self.content.value, self.require)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("Publish rules error", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Something went wrong. Please try again.", ephemeral=True)


class Identification(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @property
    def db(self):
        return self.bot.db

    async def cog_load(self) -> None:
        self.bot.add_view(RulesView())

    def thumb(self, expression="default"):
        return embeds.reddie_thumb(self.db, expression)

    def _guild(self):
        return self.bot.get_guild(self.bot.config.discord_guild_id)

    async def rules_are_placeholder(self) -> bool:
        rules = await self.db.arun(isvc.get_current_rules, self.db)
        return rules["created_by"] is None

    # ---------- showing the rules ----------
    async def _rules_embed(self, intro: str | None = None):
        rules = await self.db.arun(isvc.get_current_rules, self.db)
        return embeds.rules_embed(rules, self.thumb("rules"), intro)

    async def send_rules_prompt(self, user, intro: str | None = None) -> bool:
        embed = await self._rules_embed(intro or "Please read these carefully. You must agree to be admitted.")
        return await dh.send_dm(user, embed, RulesView())

    async def show_rules_here(self, interaction: discord.Interaction) -> None:
        embed = await self._rules_embed("Your identity is approved. Please read and agree to continue.")
        await interaction.response.send_message(embed=embed, view=RulesView(), ephemeral=True)

    @app_commands.command(name="acceptrules", description="Read and agree to updated Rules and Regulations.")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(3, 30.0, key=lambda i: i.user.id)
    async def acceptrules(self, interaction: discord.Interaction):
        if not await self.db.arun(isvc.needs_acceptance, self.db, interaction.user.id):
            return await interaction.response.send_message("You don't have any updated rules waiting for your agreement.", ephemeral=True)
        embed = await self._rules_embed("The rules were updated. You must agree to keep your member access.")
        await interaction.response.send_message(embed=embed, view=RulesView(), ephemeral=True)

    # ---------- the buttons ----------
    async def _finish(self, interaction: discord.Interaction, **kwargs) -> None:
        await interaction.edit_original_response(**kwargs)

    async def on_agree(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        user, guild = interaction.user, self._guild()
        shown = embeds.rules_version_from_message(interaction.message)
        app = await self.db.arun(svc.get_open_application, self.db, user.id)
        try:
            if app is not None and app["status"] == "approved":
                await self._admit(interaction, app, shown, guild)
            else:
                await self._reaccept(interaction, shown, guild)
        except isvc.RulesChanged:
            fresh = await self._rules_embed("The rules were updated while you were reading. Please read the new version.")
            await self._finish(interaction, embed=fresh, view=RulesView(), content=None)
        except svc.ServiceError as exc:
            await self._finish(interaction, content=str(exc), embed=None, view=None)

    async def _admit(self, interaction, app, shown, guild) -> None:
        user = interaction.user
        result = await self.db.arun(isvc.complete_admission, self.db, app["id"], user.id, shown)
        member = await dh.fetch_member(guild, user.id) if guild else None
        problems = await dh.apply_roles(guild, member, self.db, add=("member",), remove=("pending", "rejected")) if guild else []
        await self._finish(interaction, embed=embeds.admitted(result.red_eye_id, result.new_id, result.rules_version, self.thumb("admitted")),
                           view=None, content=None)
        if guild:
            review = dh.get_channel(guild, self.db, "review")
            if review:
                text = (f"{user.mention} agreed to Rules {result.rules_version} for application {result.reference}. "
                        f"{'A new' if result.new_id else 'Their original'} RED EYE ID ({result.red_eye_id}) is on file. They are now a full member.")
                if problems:
                    text += "\n" + "\n".join(problems)
                await self._post(review, embeds.base("Admission completed", text, colour=discord.Colour.green()))
            welcome = dh.get_channel(guild, self.db, "welcome")
            if welcome and member:
                await self._post(welcome, embeds.base("A new member has joined the club", f"Welcome, {member.mention}!", thumb=self.thumb("admitted")))

    async def _reaccept(self, interaction, shown, guild) -> None:
        user = interaction.user
        version = await self.db.arun(isvc.accept_current_rules, self.db, user.id, shown)
        member = await dh.fetch_member(guild, user.id) if guild else None
        problems = await dh.apply_roles(guild, member, self.db, add=("member",)) if guild else []
        note = "Thank you. Your member access has been restored." if not problems else "Thank you. Your agreement is recorded, but an administrator needs to restore your role."
        await self._finish(interaction, embed=embeds.base(f"Rules {version} accepted", note, colour=discord.Colour.green(), thumb=self.thumb("admitted")),
                           view=None, content=None)
        review = dh.get_channel(guild, self.db, "review") if guild else None
        if review:
            await self._post(review, embeds.base("Rules accepted", f"{user.mention} accepted Rules {version}.", colour=embeds.DARK))

    async def on_disagree(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        user, guild = interaction.user, self._guild()
        shown = embeds.rules_version_from_message(interaction.message)
        app = await self.db.arun(svc.get_open_application, self.db, user.id)
        try:
            if app is not None and app["status"] == "approved":
                await self.db.arun(isvc.decline_rules, self.db, app["id"], user.id, shown)
                member = await dh.fetch_member(guild, user.id) if guild else None
                if guild:
                    await dh.apply_roles(guild, member, self.db, remove=("approved", "pending"))
                text = ("You chose not to accept the Rules and Regulations, so your admission has been cancelled and no RED EYE ID was issued. "
                        "You're welcome to apply again later with **/verify**.")
                admin_note = f"{user.mention} declined the rules (application {app['reference_number']}). Admission cancelled."
            else:
                version = await self.db.arun(isvc.decline_current_rules, self.db, user.id, shown)
                text = (f"You declined Rules {version}. Your member access stays paused until you agree. "
                        "You can change your mind any time with **/acceptrules**.")
                admin_note = f"{user.mention} declined the updated Rules {version}. Their member access stays paused."
        except isvc.RulesChanged:
            fresh = await self._rules_embed("The rules were updated while you were reading. Please read the new version.")
            return await self._finish(interaction, embed=fresh, view=RulesView(), content=None)
        except svc.ServiceError as exc:
            return await self._finish(interaction, content=str(exc), embed=None, view=None)
        await self._finish(interaction, embed=embeds.base("Decision recorded", text, colour=embeds.DARK, thumb=self.thumb("rejected")),
                           view=None, content=None)
        review = dh.get_channel(guild, self.db, "review") if guild else None
        if review:
            await self._post(review, embeds.base("Rules declined", admin_note, colour=embeds.DARK))

    async def _post(self, channel, embed) -> None:
        try:
            await channel.send(embed=embed)
        except discord.HTTPException:
            log.exception("Could not post to %s", getattr(channel, "name", channel))

    # ---------- student commands ----------
    @app_commands.command(name="myid", description="Show your RED EYE ID.")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(5, 30.0, key=lambda i: i.user.id)
    async def myid(self, interaction: discord.Interaction):
        row = await self.db.arun(isvc.get_profile, self.db, interaction.user.id)
        if row is None or not row["red_eye_id"]:
            return await interaction.response.send_message(
                "You don't have a RED EYE ID yet. It's issued after your application is approved and you agree to the rules. "
                "Check **/applicationstatus**.", ephemeral=True)
        embed = embeds.base("Your RED EYE ID", colour=embeds.RED, thumb=self.thumb("admitted"))
        embed.add_field(name="RED EYE ID", value=f"**{row['red_eye_id']}**")
        embed.add_field(name="Issued", value=embeds.ts(row["issued_at"]))
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="myprofile", description="View the information registered under your name.")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(5, 30.0, key=lambda i: i.user.id)
    async def myprofile(self, interaction: discord.Interaction):
        row = await self.db.arun(isvc.get_profile, self.db, interaction.user.id)
        if row is None:
            return await interaction.response.send_message("You don't have a registered profile yet. Start with **/verify**.", ephemeral=True)
        await interaction.response.send_message(embed=embeds.profile(row, self.thumb("default")), ephemeral=True)

    # ---------- administrator: rules management ----------
    rules = app_commands.Group(name="rules", description="Manage the Rules and Regulations (administrators only).", guild_only=True)

    @rules.command(name="view", description="Show the current Rules and Regulations.")
    @admin_only()
    async def rules_view(self, interaction: discord.Interaction):
        current = await self.db.arun(isvc.get_current_rules, self.db)
        embed = embeds.rules_embed(current, self.thumb("rules"))
        flags = ["placeholder text" if current["created_by"] is None else "published by an administrator",
                 "existing members had to re-accept" if current["requires_acceptance"] else "applies to new members"]
        embed.add_field(name="Version info", value=f"{current['version']} · " + ", ".join(flags), inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @rules.command(name="publish", description="Publish a new version of the Rules and Regulations.")
    @app_commands.describe(require_reacceptance="Make current members agree to this version (pauses their access until they do).")
    @admin_only()
    async def rules_publish(self, interaction: discord.Interaction, require_reacceptance: bool = False):
        current = await self.db.arun(isvc.get_current_rules, self.db)
        try:
            major, _, minor = current["version"].lstrip("v").partition(".")
            suggested = f"v{major}.{int(minor or 0) + 1}"
        except ValueError:
            suggested = "v1.1"
        await interaction.response.send_modal(PublishRulesModal(self, require_reacceptance, suggested))

    async def handle_publish(self, interaction, version, content, require) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            new = await self.db.arun(isvc.publish_rules, self.db, interaction.user.id, version, content, require)
        except svc.ServiceError as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)
        text = f"Published Rules and Regulations **{new['version']}**. New applicants will see it from now on."
        if require:
            text += " Existing members are being asked to agree; their member access pauses until they do."
            asyncio.create_task(self._request_reacceptance(interaction.guild))
        await interaction.followup.send(text, ephemeral=True)

    async def _request_reacceptance(self, guild) -> None:
        try:
            uids = await self.db.arun(isvc.members_needing_acceptance, self.db)
            no_dm = []
            for uid in uids:
                member = await dh.fetch_member(guild, uid)
                if member is None:
                    continue
                await dh.apply_roles(guild, member, self.db, remove=("member",))
                embed = await self._rules_embed("The Rules and Regulations were updated. You must agree to keep your member access.")
                if not await dh.send_dm(member, embed, RulesView()):
                    no_dm.append(member.mention)
                await asyncio.sleep(0.6)  # stay well inside Discord's rate limits
            await self.db.arun(log_standalone, self.db, "roles_overridden", details=f"re-acceptance requested from {len(uids)} member(s)")
            review = dh.get_channel(guild, self.db, "review")
            if review:
                text = f"Asked {len(uids)} member(s) to accept the new rules."
                if no_dm:
                    text += "\nCouldn't DM: " + ", ".join(no_dm) + " (they can use **/acceptrules**)."
                await self._post(review, embeds.base("Rules re-acceptance started", text, colour=embeds.DARK))
        except Exception:  # noqa: BLE001
            log.exception("Re-acceptance run failed")


async def setup(bot):
    await bot.add_cog(Identification(bot))
