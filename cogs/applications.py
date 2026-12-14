"""Administrator side: review channel, decision buttons, ID photo viewing, photo cleanup."""
from __future__ import annotations

import io
import logging

import discord
from discord import app_commands
from discord.ext import commands, tasks

from integrations.id_vault import VaultError
from security.audit import log_standalone
from security.permissions import admin_only, is_admin, resolve_admin_role_id
from security.validation import EXTENSIONS
from services import application_service as svc
from services import discord_helpers as dh
from ui import embeds

log = logging.getLogger("redeye.applications")


class ReasonModal(discord.ui.Modal):
    def __init__(self, title: str, label: str, placeholder: str, on_done):
        super().__init__(title=title, timeout=600)
        self.on_done = on_done
        self.text = discord.ui.TextInput(label=label, placeholder=placeholder, style=discord.TextStyle.paragraph,
                                         max_length=500, required=True)
        self.add_item(self.text)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.on_done(interaction, self.text.value.strip())

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("Review modal error", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Something went wrong. Please try again.", ephemeral=True)


class ReviewView(discord.ui.View):
    """Persistent review buttons. Which application a click belongs to is found from the message ID."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="APPROVE", style=discord.ButtonStyle.success, custom_id="redeye:rv:approve")
    async def approve(self, interaction, button):
        await interaction.client.get_cog("Applications").on_approve(interaction)

    @discord.ui.button(label="REJECT", style=discord.ButtonStyle.danger, custom_id="redeye:rv:reject")
    async def reject(self, interaction, button):
        await interaction.client.get_cog("Applications").on_reject(interaction)

    @discord.ui.button(label="REQUEST INFORMATION", style=discord.ButtonStyle.primary, custom_id="redeye:rv:info")
    async def info(self, interaction, button):
        await interaction.client.get_cog("Applications").on_info(interaction)

    @discord.ui.button(label="FLAG", style=discord.ButtonStyle.secondary, custom_id="redeye:rv:flag")
    async def flag(self, interaction, button):
        await interaction.client.get_cog("Applications").on_flag(interaction)

    @discord.ui.button(label="VIEW SCHOOL ID", style=discord.ButtonStyle.secondary, custom_id="redeye:rv:viewid")
    async def viewid(self, interaction, button):
        await interaction.client.get_cog("Applications").on_view_id(interaction)


class DecidedView(discord.ui.View):
    """Shown once a decision is made: only the ID viewer remains."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="VIEW SCHOOL ID", style=discord.ButtonStyle.secondary, custom_id="redeye:rv:viewid")
    async def viewid(self, interaction, button):
        await interaction.client.get_cog("Applications").on_view_id(interaction)


class Applications(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._reposted = False

    @property
    def db(self):
        return self.bot.db

    async def cog_load(self) -> None:
        self.bot.add_view(ReviewView())
        self.sweep.start()

    async def cog_unload(self) -> None:
        self.sweep.cancel()

    # ---------- background work ----------
    @tasks.loop(minutes=10)
    async def sweep(self):
        try:
            count = await self.db.arun(svc.sweep_expired_documents, self.db, self.bot.vault)
            if count:
                log.info("Deleted %s expired ID photo(s)", count)
        except Exception:  # noqa: BLE001
            log.exception("ID photo cleanup failed; will retry")

    @sweep.before_loop
    async def _before_sweep(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_ready(self):
        """Re-post any application whose review message was lost (restart, deleted channel...)."""
        if self._reposted:
            return
        self._reposted = True
        for app in await self.db.arun(svc.list_unposted_reviews, self.db):
            await self.ensure_review_message(app["id"])

    # ---------- review message ----------
    def _guild(self) -> discord.Guild | None:
        return self.bot.get_guild(self.bot.config.discord_guild_id)

    async def _render(self, app_id: int):
        app = await self.db.arun(svc.get_application, self.db, app_id)
        revs = await self.db.arun(svc.revision_count, self.db, app_id)
        doc = await self.db.arun(svc.get_document, self.db, app_id)
        embed = embeds.review_embed(app, revisions=revs, doc_status=doc["status"] if doc else None)
        open_review = app["status"] in ("pending", "flagged", "info_requested")
        return app, embed, (ReviewView() if open_review else DecidedView())

    async def ensure_review_message(self, app_id: int) -> bool:
        guild = self._guild()
        channel = dh.get_channel(guild, self.db, "review") if guild else None
        if channel is None:
            log.error("Review channel is not available; application %s is waiting", app_id)
            return False
        app, embed, view = await self._render(app_id)
        if app["review_message_id"]:
            try:
                message = await channel.fetch_message(app["review_message_id"])
                await message.edit(embed=embed, view=view)
                return True
            except discord.NotFound:
                pass
            except discord.HTTPException:
                log.exception("Could not edit review message")
                return False
        admin_role = dh.config_id(self.db, "role.administrator")
        ping = f"<@&{admin_role}> New application to review." if admin_role and self.bot.setting_on("ping_admins") else None
        try:
            message = await channel.send(content=ping, embed=embed, view=view,
                                         allowed_mentions=discord.AllowedMentions(roles=True))
        except discord.HTTPException:
            log.exception("Could not post the review message")
            return False
        await self.db.arun(svc.set_review_message, self.db, app_id, message.id)
        return True

    async def refresh_review(self, app_id: int) -> None:
        await self.ensure_review_message(app_id)

    # ---------- guards and shared helpers ----------
    async def _guard(self, interaction: discord.Interaction):
        role_id = await self.db.arun(resolve_admin_role_id, self.bot)
        if not is_admin(interaction.user, role_id):
            await interaction.response.send_message("You are not authorized to review applications.", ephemeral=True)
            return None
        app = await self.db.arun(svc.get_by_review_message, self.db, interaction.message.id)
        if app is None:
            await interaction.response.send_message("I can't find the application for this message.", ephemeral=True)
            return None
        return app

    async def _tell(self, interaction: discord.Interaction, text: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    async def _get_user(self, app):
        guild = self._guild()
        member = await dh.fetch_member(guild, app["discord_user_id"]) if guild else None
        user = member or self.bot.get_user(app["discord_user_id"])
        if user is None:
            try:
                user = await self.bot.fetch_user(app["discord_user_id"])
            except discord.HTTPException:
                return None
        return user

    async def _notify_applicant(self, app, embed: discord.Embed) -> str:
        user = await self._get_user(app)
        if user is None:
            return " (couldn't reach the applicant)"
        return "" if await dh.send_dm(user, embed) else " (the applicant has DMs closed; they can see it with /applicationstatus)"

    # ---------- the decisions (used by buttons, slash commands and the dashboard) ----------
    async def act_approve(self, guild, admin_id: int, app_id: int) -> str:
        updated, returning = await self.db.arun(svc.approve, self.db, app_id, admin_id, self.bot.grace_hours())
        member = await dh.fetch_member(guild, updated["discord_user_id"])
        problems = await dh.apply_roles(guild, member, self.db, add=("approved",), remove=("pending",))
        note = await self._notify_applicant(updated, embeds.base(
            "Application approved",
            f"Good news. Your identity has been approved (reference **{updated['reference_number']}**).\n\n"
            "Next, Reddie will show you the club's Rules and Regulations. You must agree to them to be admitted.",
            colour=discord.Colour.green(), thumb=embeds.reddie_thumb(self.db, "approved")))
        await self.refresh_review(updated["id"])
        ident = self.bot.get_cog("Identification")
        user = await self._get_user(updated)
        if ident and user and not await ident.send_rules_prompt(user):
            note += " (couldn't DM the rules; the applicant can run /verify to see them)"
        extra = ("\n" + "\n".join(problems)) if problems else ""
        if ident and await ident.rules_are_placeholder():
            extra += "\n⚠ The default placeholder rules are active. Publish the real rules with /rules publish."
        kind = "returning student" if returning else "new student"
        return f"Approved {updated['reference_number']} ({kind}).{note}{extra}"

    async def act_reject(self, guild, admin_id: int, app_id: int, reason: str) -> str:
        updated = await self.db.arun(svc.reject, self.db, app_id, admin_id, reason, self.bot.grace_hours())
        member = await dh.fetch_member(guild, updated["discord_user_id"])
        problems = await dh.apply_roles(guild, member, self.db, add=("rejected",), remove=("pending",))
        note = await self._notify_applicant(updated, embeds.base(
            "Application not approved",
            f"Your application **{updated['reference_number']}** was not approved.\n\n**Reason:** {reason}\n\n"
            "You're welcome to apply again with **/verify**.", colour=embeds.DARK, thumb=embeds.reddie_thumb(self.db, "rejected")))
        await self.refresh_review(updated["id"])
        extra = ("\n" + "\n".join(problems)) if problems else ""
        return f"Rejected {updated['reference_number']}.{note}{extra}"

    async def act_info(self, guild, admin_id: int, app_id: int, text: str) -> str:
        updated = await self.db.arun(svc.request_information, self.db, app_id, admin_id, text)
        note = await self._notify_applicant(updated, embeds.base(
            "More information needed",
            f"An administrator needs a correction on application **{updated['reference_number']}**:\n\n> {text}\n\n"
            "Run **/verify** to update your details (and **/submitid** if a new ID photo is needed).",
            colour=discord.Colour.gold(), thumb=embeds.reddie_thumb(self.db, "request")))
        await self.refresh_review(updated["id"])
        return f"Asked the applicant for more information on {updated['reference_number']}.{note}"

    async def act_flag(self, guild, admin_id: int, app_id: int, reason: str) -> str:
        updated = await self.db.arun(svc.flag, self.db, app_id, admin_id, reason)
        await self.refresh_review(updated["id"])
        channel = dh.get_channel(guild, self.db, "review")
        if channel:
            admin_role = dh.config_id(self.db, "role.administrator")
            ping = f"<@&{admin_role}> " if admin_role and self.bot.setting_on("ping_admins") else ""
            try:
                await channel.send(f"{ping}Application **{updated['reference_number']}** was flagged by <@{admin_id}>: {reason}\n"
                                   "It stays restricted until an administrator reviews it.",
                                   allowed_mentions=discord.AllowedMentions(roles=True))
            except discord.HTTPException:
                log.exception("Could not post the flag notice")
        return f"Flagged {updated['reference_number']} for investigation. The applicant was not rejected."

    async def send_id_photo(self, interaction: discord.Interaction, app) -> None:
        """Private (ephemeral) viewing of the school ID photo; every view is logged."""
        await interaction.response.defer(ephemeral=True)
        doc = await self.db.arun(svc.get_stored_document, self.db, app["id"])
        if doc is None:
            return await self._tell(interaction, "The school ID photo has been deleted according to the retention rule (or was never stored).")
        try:
            data = await self.db.arun(self.bot.vault.load, doc["local_path"])
        except VaultError as exc:
            log.error("Could not read ID photo for %s: %s", app["reference_number"], exc)
            return await self._tell(interaction, f"I couldn't open the stored photo: {exc}")
        ext = EXTENSIONS.get(doc["mime_type"], "bin")
        await self.db.arun(log_standalone, self.db, "id_viewed", actor_id=interaction.user.id,
                           application_id=app["id"], details=f"viewed ID photo for {app['reference_number']}")
        await interaction.followup.send(content=f"School ID for **{app['reference_number']}** (visible only to you).",
                                        file=discord.File(io.BytesIO(data), filename=f"{app['reference_number']}.{ext}"), ephemeral=True)

    # ---------- review-channel buttons ----------
    async def _run(self, interaction, coro_factory) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            await self._tell(interaction, await coro_factory())
        except svc.ServiceError as exc:
            await self._tell(interaction, str(exc))

    async def on_approve(self, interaction: discord.Interaction):
        app = await self._guard(interaction)
        if app:
            await self._run(interaction, lambda: self.act_approve(interaction.guild, interaction.user.id, app["id"]))

    async def _modal_action(self, interaction, title, label, hint, action) -> None:
        app = await self._guard(interaction)
        if app is None:
            return

        async def done(modal_interaction: discord.Interaction, text: str):
            await self._run(modal_interaction, lambda: action(modal_interaction.guild, modal_interaction.user.id, app["id"], text))

        await interaction.response.send_modal(ReasonModal(title, label, hint, done))

    async def on_reject(self, interaction):
        await self._modal_action(interaction, "Reject application", "Reason (the applicant will see this)",
                                 "Why is this application being rejected?", self.act_reject)

    async def on_info(self, interaction):
        await self._modal_action(interaction, "Request information", "What is missing or incorrect?",
                                 "Tell the applicant exactly what to fix.", self.act_info)

    async def on_flag(self, interaction):
        await self._modal_action(interaction, "Flag application", "Why does this need investigation?",
                                 "Visible to administrators only.", self.act_flag)

    async def on_view_id(self, interaction: discord.Interaction):
        app = await self._guard(interaction)
        if app:
            await self.send_id_photo(interaction, app)

    # ---------- slash commands ----------
    async def _by_reference(self, reference: str):
        app = await self.db.arun(svc.get_by_reference, self.db, reference.strip().upper())
        if app is None:
            raise svc.ServiceError("No application has that reference number (it looks like APP-XXXXXXXX).")
        return app

    async def _command(self, interaction, reference, action, *args) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            app = await self._by_reference(reference)
            await interaction.followup.send(await action(interaction.guild, interaction.user.id, app["id"], *args), ephemeral=True)
        except svc.ServiceError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)

    @app_commands.command(name="approve", description="Approve an application by reference number (administrators only).")
    @app_commands.describe(reference="Application reference, e.g. APP-K7M2Q9XA")
    @app_commands.guild_only()
    @admin_only()
    async def approve_cmd(self, interaction: discord.Interaction, reference: str):
        await self._command(interaction, reference, self.act_approve)

    @app_commands.command(name="reject", description="Reject an application (administrators only).")
    @app_commands.describe(reference="Application reference", reason="The applicant will see this reason")
    @app_commands.guild_only()
    @admin_only()
    async def reject_cmd(self, interaction: discord.Interaction, reference: str, reason: str):
        await self._command(interaction, reference, self.act_reject, reason)

    @app_commands.command(name="requestinformation", description="Ask an applicant to correct something (administrators only).")
    @app_commands.describe(reference="Application reference", message="What is missing or incorrect")
    @app_commands.guild_only()
    @admin_only()
    async def info_cmd(self, interaction: discord.Interaction, reference: str, message: str):
        await self._command(interaction, reference, self.act_info, message)

    @app_commands.command(name="flag", description="Flag an application for investigation (administrators only).")
    @app_commands.describe(reference="Application reference", reason="Visible to administrators only")
    @app_commands.guild_only()
    @admin_only()
    async def flag_cmd(self, interaction: discord.Interaction, reference: str, reason: str):
        await self._command(interaction, reference, self.act_flag, reason)


async def setup(bot):
    await bot.add_cog(Applications(bot))
