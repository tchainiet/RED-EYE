"""Administrator side: review channel, decision buttons, ID photo viewing, photo cleanup."""
from __future__ import annotations

import io
import logging

import discord
from discord.ext import commands, tasks

from integrations.id_vault import VaultError
from security.audit import log_standalone
from security.permissions import is_admin, resolve_admin_role_id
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
        ping = f"<@&{admin_role}> New application to review." if admin_role else None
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

    # ---------- guards ----------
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

    # ---------- buttons ----------
    async def on_approve(self, interaction: discord.Interaction):
        app = await self._guard(interaction)
        if app is None:
            return
        await interaction.response.defer(ephemeral=True)
        try:
            updated, returning = await self.db.arun(svc.approve, self.db, app["id"], interaction.user.id,
                                                    self.bot.config.id_photo_grace_hours)
        except svc.ServiceError as exc:
            return await self._tell(interaction, str(exc))
        member = await dh.fetch_member(interaction.guild, updated["discord_user_id"])
        problems = await dh.apply_roles(interaction.guild, member, self.db, add=("approved",), remove=("pending",))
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
        await self._tell(interaction, f"Approved {updated['reference_number']} ({kind}).{note}{extra}")

    async def on_reject(self, interaction: discord.Interaction):
        app = await self._guard(interaction)
        if app is None:
            return
        message_id = interaction.message.id

        async def done(modal_interaction: discord.Interaction, reason: str):
            await modal_interaction.response.defer(ephemeral=True)
            try:
                updated = await self.db.arun(svc.reject, self.db, app["id"], modal_interaction.user.id, reason,
                                             self.bot.config.id_photo_grace_hours)
            except svc.ServiceError as exc:
                return await self._tell(modal_interaction, str(exc))
            member = await dh.fetch_member(modal_interaction.guild, updated["discord_user_id"])
            problems = await dh.apply_roles(modal_interaction.guild, member, self.db, add=("rejected",), remove=("pending",))
            note = await self._notify_applicant(updated, embeds.base(
                "Application not approved",
                f"Your application **{updated['reference_number']}** was not approved.\n\n**Reason:** {reason}\n\n"
                "You're welcome to apply again with **/verify**.", colour=embeds.DARK,
                thumb=embeds.reddie_thumb(self.db, "rejected")))
            await self.refresh_review(updated["id"])
            extra = ("\n" + "\n".join(problems)) if problems else ""
            await self._tell(modal_interaction, f"Rejected {updated['reference_number']}.{note}{extra}")

        await interaction.response.send_modal(ReasonModal("Reject application", "Reason (the applicant will see this)",
                                                          "Why is this application being rejected?", done))

    async def on_info(self, interaction: discord.Interaction):
        app = await self._guard(interaction)
        if app is None:
            return

        async def done(modal_interaction: discord.Interaction, text: str):
            await modal_interaction.response.defer(ephemeral=True)
            try:
                updated = await self.db.arun(svc.request_information, self.db, app["id"], modal_interaction.user.id, text)
            except svc.ServiceError as exc:
                return await self._tell(modal_interaction, str(exc))
            note = await self._notify_applicant(updated, embeds.base(
                "More information needed",
                f"An administrator needs a correction on application **{updated['reference_number']}**:\n\n> {text}\n\n"
                "Run **/verify** to update your details (and **/submitid** if a new ID photo is needed).",
                colour=discord.Colour.gold(), thumb=embeds.reddie_thumb(self.db, "request")))
            await self.refresh_review(updated["id"])
            await self._tell(modal_interaction, f"Asked the applicant for more information on {updated['reference_number']}.{note}")

        await interaction.response.send_modal(ReasonModal("Request information", "What is missing or incorrect?",
                                                          "Tell the applicant exactly what to fix.", done))

    async def on_flag(self, interaction: discord.Interaction):
        app = await self._guard(interaction)
        if app is None:
            return
        message = interaction.message

        async def done(modal_interaction: discord.Interaction, reason: str):
            await modal_interaction.response.defer(ephemeral=True)
            try:
                updated = await self.db.arun(svc.flag, self.db, app["id"], modal_interaction.user.id, reason)
            except svc.ServiceError as exc:
                return await self._tell(modal_interaction, str(exc))
            await self.refresh_review(updated["id"])
            admin_role = dh.config_id(self.db, "role.administrator")
            try:
                await message.reply(
                    f"{'<@&%d> ' % admin_role if admin_role else ''}Application **{updated['reference_number']}** was flagged by "
                    f"{modal_interaction.user.mention}: {reason}\nIt stays restricted until an administrator reviews it.",
                    allowed_mentions=discord.AllowedMentions(roles=True))
            except discord.HTTPException:
                log.exception("Could not post the flag notice")
            await self._tell(modal_interaction, f"Flagged {updated['reference_number']} for investigation. The applicant was not rejected.")

        await interaction.response.send_modal(ReasonModal("Flag application", "Why does this need investigation?",
                                                          "Visible to administrators only.", done))

    async def on_view_id(self, interaction: discord.Interaction):
        app = await self._guard(interaction)
        if app is None:
            return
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
        await interaction.followup.send(
            content=f"School ID for **{app['reference_number']}** (visible only to you).",
            file=discord.File(io.BytesIO(data), filename=f"{app['reference_number']}.{ext}"), ephemeral=True)


async def setup(bot):
    await bot.add_cog(Applications(bot))
