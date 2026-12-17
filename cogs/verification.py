"""Student side: server entry, registration and submission."""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from security.permissions import admin_only
from security.validation import FIELDS, validate_registration
from services import application_service as svc
from services import discord_helpers as dh
from services import identification_service as isvc
from ui import embeds

log = logging.getLogger("redeye.verification")


def _prefill(app) -> dict:
    return {f: app[f] for f in FIELDS} if app else {}


class RegistrationModal(discord.ui.Modal):
    def __init__(self, cog: "Verification", prefill: dict | None = None):
        super().__init__(title="RED EYE Registration", timeout=900)
        p = prefill or {}
        self.cog = cog
        self.inputs = {
            "full_name": discord.ui.TextInput(label="Full legal name", default=p.get("full_name"), max_length=100,
                                              placeholder="Your full name as registered at school"),
            "student_number": discord.ui.TextInput(label="Student ID number", default=p.get("student_number"), max_length=20),
            "grade_level": discord.ui.TextInput(label="Grade level", default=p.get("grade_level"), max_length=30,
                                                placeholder="e.g. Grade 10"),
            "section": discord.ui.TextInput(label="Section", default=p.get("section"), max_length=30),
            "school_email": discord.ui.TextInput(label="School email", default=p.get("school_email"), max_length=120),
        }
        for item in self.inputs.values():
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_modal(interaction, {k: v.value for k, v in self.inputs.items()})

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("Registration modal error", exc_info=error)
        await self.cog.reply(interaction, content="Something went wrong saving your details. Please run /verify again.")


class StartView(discord.ui.View):
    """Persistent: survives bot restarts."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="START REGISTRATION", style=discord.ButtonStyle.danger, custom_id="redeye:start")
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.client.get_cog("Verification").begin(interaction)


class EditDetailsView(discord.ui.View):
    def __init__(self, cog: "Verification", prefill: dict, label: str = "Edit details"):
        super().__init__(timeout=840)
        self.cog, self.prefill = cog, prefill
        self.edit.label = label

    @discord.ui.button(label="Edit details", style=discord.ButtonStyle.secondary)
    async def edit(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(RegistrationModal(self.cog, self.prefill))


class SubmitView(discord.ui.View):
    def __init__(self, cog: "Verification", app_id: int, prefill: dict):
        super().__init__(timeout=840)
        self.cog, self.app_id, self.prefill = cog, app_id, prefill

    @discord.ui.button(label="Submit application", style=discord.ButtonStyle.danger)
    async def submit(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.finish_submission(interaction, self.app_id)

    @discord.ui.button(label="Edit details", style=discord.ButtonStyle.secondary)
    async def edit(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(RegistrationModal(self.cog, self.prefill))

    @discord.ui.button(label="Cancel application", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.cancel_own(interaction, self.app_id)


class Verification(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_view(StartView())

    # ---------- helpers ----------
    @property
    def db(self):
        return self.bot.db

    def thumb(self, expression="default"):
        return None

    async def reply(self, interaction: discord.Interaction, **kwargs) -> None:
        kwargs.setdefault("ephemeral", True)
        if interaction.response.is_done():
            await interaction.followup.send(**kwargs)
        else:
            await interaction.response.send_message(**kwargs)

    async def _not_ready(self, interaction: discord.Interaction) -> bool:
        guild = interaction.guild
        if guild is None:
            await self.reply(interaction, content="Please use this inside the club server.")
            return True
        problems = await self.db.arun(dh.setup_problems, guild, self.db)
        if problems:
            log.warning("Verification blocked, setup incomplete: %s", problems)
            await self.reply(interaction, embed=embeds.base(
                "RED EYE isn't ready yet",
                "An administrator still needs to finish setup (/setup). Please try again later.",
                thumb=self.thumb("error")))
            return True
        return False

    # ---------- entry points ----------
    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot or member.guild.id != self.bot.config.discord_guild_id:
            return
        await self.db.arun(svc.record_join, self.db, member.id, member.name)
        welcome = dh.get_channel(member.guild, self.db, "welcome")
        if welcome:
            try:
                await welcome.send(content=member.mention, embed=embeds.welcome(self.thumb("welcome")), view=StartView(),
                                   allowed_mentions=discord.AllowedMentions(users=True))
            except discord.HTTPException:
                log.exception("Could not post the welcome message")
        review = dh.get_channel(member.guild, self.db, "review")
        if review and self.bot.setting_on("notify_join"):
            try:
                await review.send(embed=embeds.base("New member joined", f"{member.mention} ({member.name}) joined the server.",
                                                    colour=embeds.DARK))
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.bot or member.guild.id != self.bot.config.discord_guild_id:
            return
        cancelled = await self.db.arun(svc.record_leave, self.db, member.id, self.bot.grace_hours())
        apps = self.bot.get_cog("Applications")
        if cancelled and apps:
            await apps.refresh_review(cancelled["id"])
        review = dh.get_channel(member.guild, self.db, "review")
        if review:
            note = f"{member.name} left the server." + (f" Application {cancelled['reference_number']} was cancelled." if cancelled else "")
            try:
                await review.send(embed=embeds.base("Member left", note, colour=embeds.DARK))
            except discord.HTTPException:
                pass

    @app_commands.command(name="postpanel", description="Post the registration panel in the verification channel (administrators only).")
    @app_commands.guild_only()
    @admin_only()
    async def postpanel(self, interaction: discord.Interaction):
        channel = dh.get_channel(interaction.guild, self.db, "verification")
        if channel is None:
            return await self.reply(interaction, content="Run /setup first so the verification channel exists.")
        await channel.send(embed=embeds.welcome(self.thumb("welcome")), view=StartView())
        await self.reply(interaction, content=f"Posted the registration panel in {channel.mention}.")

    @app_commands.command(name="verify", description="Start or continue your RED EYE registration.")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(3, 30.0, key=lambda i: i.user.id)
    async def verify(self, interaction: discord.Interaction):
        await self.begin(interaction)

    async def begin(self, interaction: discord.Interaction) -> None:
        if await self._not_ready(interaction):
            return
        # Membership is decided by the database, not by a Discord role (roles can be left over after a removal).
        profile = await self.db.arun(isvc.get_profile, self.db, interaction.user.id)
        status = profile["membership_status"] if profile else None
        member_role = dh.get_role(interaction.guild, self.db, "member")
        has_role = bool(member_role and member_role in getattr(interaction.user, "roles", []))
        if status == "active":
            return await self.reply(interaction, content="You're already a verified Red Pin Club member.")
        if status == "suspended":
            return await self.reply(interaction, content="Your membership is currently suspended. Please contact an administrator.")
        if has_role and profile is None:
            return await self.reply(interaction, content="You already have member access (an administrator gave it to you directly).")
        if has_role:  # left over from a removed or cancelled membership: clean it up and let them register again
            await dh.apply_roles(interaction.guild, interaction.user, self.db, remove=("member",))
        app = await self.db.arun(svc.get_open_application, self.db, interaction.user.id)
        if app is None:
            return await interaction.response.send_modal(RegistrationModal(self))
        status = app["status"]
        if status == "draft":
            return await self._resume_draft(interaction, app)
        if status == "info_requested":
            embed = embeds.base("More information needed",
                                f"An administrator needs you to fix something on application **{app['reference_number']}**:\n\n"
                                f"> {app['info_request']}\n\nTap the button to update your details.",
                                colour=discord.Colour.gold(), thumb=self.thumb("request"))
            return await self.reply(interaction, embed=embed, view=EditDetailsView(self, _prefill(app), "Update application"))
        if status in ("pending", "flagged"):
            return await self.reply(interaction, embed=embeds.base(
                "Your application is under review",
                f"Reference **{app['reference_number']}**. An administrator is checking it. You'll get a message when there's a decision.",
                thumb=self.thumb("review")))
        if status == "approved":
            return await self.bot.get_cog("Identification").show_rules_here(interaction)

    async def _resume_draft(self, interaction, app) -> None:
        cleaned, errors = validate_registration(_prefill(app), self.bot.email_domain())
        if errors:
            return await interaction.response.send_modal(RegistrationModal(self, _prefill(app)))
        await self.reply(interaction, embed=embeds.summary(app, self.thumb("review")),
                         view=SubmitView(self, app["id"], _prefill(app)))

    # ---------- registration form ----------
    async def handle_modal(self, interaction: discord.Interaction, values: dict) -> None:
        await interaction.response.defer(ephemeral=True)
        cleaned, errors = validate_registration(values, self.bot.email_domain())
        if errors:
            text = "\n".join(f"• {m}" for m in errors.values())
            return await interaction.followup.send(
                embed=embeds.base("Please fix these details", text, colour=discord.Colour.orange(), thumb=self.thumb("error")),
                view=EditDetailsView(self, cleaned), ephemeral=True)
        try:
            app = await self.db.arun(svc.save_details, self.db, interaction.user.id, interaction.user.name, cleaned)
        except svc.ServiceError as exc:
            return await interaction.followup.send(content=str(exc), ephemeral=True)
        await interaction.followup.send(embed=embeds.summary(app, self.thumb("review")),
                                        view=SubmitView(self, app["id"], _prefill(app)), ephemeral=True)

    # ---------- submit / cancel ----------
    async def finish_submission(self, interaction: discord.Interaction, app_id: int) -> None:
        await interaction.response.defer()
        if await self._not_ready_quiet(interaction):
            return
        try:
            result = await self.db.arun(svc.submit_application, self.db, app_id, interaction.user.id)
        except svc.NotReady as exc:
            return await interaction.edit_original_response(content="Some of your details are missing. Use **/verify** to finish them.", embed=None, view=None)
        except svc.ServiceError as exc:
            return await interaction.edit_original_response(content=str(exc), embed=None, view=None)
        app = result.application
        member = interaction.user if isinstance(interaction.user, discord.Member) else await dh.fetch_member(interaction.guild, interaction.user.id)
        problems = await dh.apply_roles(interaction.guild, member, self.db, add=("pending",), remove=("rejected",))
        apps = self.bot.get_cog("Applications")
        posted = await apps.ensure_review_message(app["id"]) if apps else False
        text = ("Your application has been received and sent to the administrators for review. "
                "You'll be notified here once there's a decision. You can check progress any time with **/applicationstatus**.")
        embed = embeds.base("Application submitted", text, thumb=self.thumb("submitted"))
        embed.add_field(name="Reference", value=app["reference_number"])
        embed.add_field(name="Submitted", value=embeds.ts(app["submitted_at"]))
        await interaction.edit_original_response(embed=embed, view=None, content=None)
        if problems or not posted:
            log.warning("Post-submit issues for %s: roles=%s review_posted=%s", app["reference_number"], problems, posted)

    async def _not_ready_quiet(self, interaction) -> bool:
        problems = await self.db.arun(dh.setup_problems, interaction.guild, self.db)
        if problems:
            await interaction.edit_original_response(content="RED EYE isn't fully set up yet. Please try again later.", embed=None, view=None)
            return True
        return False

    async def cancel_own(self, interaction: discord.Interaction, app_id: int) -> None:
        await interaction.response.defer()
        try:
            app = await self.db.arun(svc.cancel_application, self.db, app_id, interaction.user.id,
                                     "Cancelled by the applicant", self.bot.grace_hours())
        except svc.ServiceError as exc:
            return await interaction.edit_original_response(content=str(exc), embed=None, view=None)
        apps = self.bot.get_cog("Applications")
        if apps and app["review_message_id"]:
            await apps.refresh_review(app["id"])
        await interaction.edit_original_response(
            embed=embeds.base("Application cancelled", "Your application was cancelled. You can start again any time with **/verify**.",
                              colour=embeds.GREY), view=None, content=None)

    # ---------- status ----------
    @app_commands.command(name="applicationstatus", description="Check the progress of your application.")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(5, 30.0, key=lambda i: i.user.id)
    async def applicationstatus(self, interaction: discord.Interaction):
        app = await self.db.arun(svc.get_latest_application, self.db, interaction.user.id)
        if app is None:
            return await self.reply(interaction, content="You haven't started an application yet. Use **/verify**.")
        await self.reply(interaction, embed=embeds.student_status(app, self.thumb("status")))


async def setup(bot):
    await bot.add_cog(Verification(bot))
