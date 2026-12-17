"""Administrator member management and the student's correction requests."""
from __future__ import annotations

import io
import logging
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from cogs.applications import ReasonModal
from security.audit import log_standalone
from security.permissions import admin_only, is_admin, resolve_admin_role_id
from security.validation import LABELS
from services import application_service as svc
from services import discord_helpers as dh
from services import identification_service as isvc
from services import member_service as msvc
from ui import embeds

log = logging.getLogger("redeye.members")

FIELD_CHOICES = [app_commands.Choice(name=label, value=key) for key, label in LABELS.items()]


class ConfirmView(discord.ui.View):
    """Two-button confirmation for destructive actions (expires after a minute)."""

    def __init__(self, owner_id: int, on_confirm):
        super().__init__(timeout=60)
        self.owner_id, self.on_confirm = owner_id, on_confirm

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        self.stop()
        try:
            text = await self.on_confirm()
        except svc.ServiceError as exc:
            text = str(exc)
        await interaction.edit_original_response(content=text, embed=None, view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="Cancelled. Nothing was changed.", embed=None, view=None)


class ProfileChangeView(discord.ui.View):
    """Persistent approve/deny buttons for student correction requests."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="APPROVE CORRECTION", style=discord.ButtonStyle.success, custom_id="redeye:pc:approve")
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.client.get_cog("Members").on_change(interaction, True)

    @discord.ui.button(label="DENY", style=discord.ButtonStyle.danger, custom_id="redeye:pc:deny")
    async def deny(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.client.get_cog("Members").on_change(interaction, False)


class Members(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @property
    def db(self):
        return self.bot.db

    async def cog_load(self) -> None:
        self.bot.add_view(ProfileChangeView())

    def thumb(self, expression="default"):
        return None

    async def _post_admin(self, guild, embed: discord.Embed) -> None:
        channel = dh.get_channel(guild, self.db, "review")
        if channel:
            try:
                await channel.send(embed=embed)
            except discord.HTTPException:
                log.exception("Could not post to the review channel")

    async def _members_of(self, guild, student_id: int):
        found = []
        for uid in await self.db.arun(msvc.discord_ids, self.db, student_id):
            member = await dh.fetch_member(guild, uid)
            if member:
                found.append(member)
        return found

    # ---------- shared actions (commands and dashboard) ----------
    async def act_suspend(self, guild, admin_id: int, student_id: int, reason: str) -> str:
        student = await self.db.arun(msvc.suspend_member, self.db, student_id, admin_id, reason)
        problems = []
        for member in await self._members_of(guild, student_id):
            problems += await dh.apply_roles(guild, member, self.db, remove=("member",))
            await dh.send_dm(member, embeds.base("Membership suspended", f"Your {embeds.club_name()} membership has been suspended.\n\n**Reason:** {reason}\n\n"
                                                 "Your RED EYE ID and records are kept. Please contact an administrator.", colour=embeds.DARK,
                                                 thumb=self.thumb("rejected")))
        await self._post_admin(guild, embeds.base("Member suspended", f"{student['full_name']} was suspended by <@{admin_id}>.\nReason: {reason}", colour=embeds.DARK))
        return f"Suspended {student['full_name']}." + ("\n" + "\n".join(problems) if problems else "")

    async def act_reinstate(self, guild, admin_id: int, student_id: int, reason: str | None) -> str:
        student = await self.db.arun(msvc.reinstate_member, self.db, student_id, admin_id, reason)
        notes, ident = [], self.bot.get_cog("Identification")
        for member in await self._members_of(guild, student_id):
            if await self.db.arun(isvc.needs_acceptance, self.db, member.id):
                if ident:
                    await ident.send_rules_prompt(member, "Your membership was reinstated. Please agree to the updated rules to restore your access.")
                notes.append(f"{member.display_name} must first agree to the updated rules.")
                continue
            notes += await dh.apply_roles(guild, member, self.db, add=("member",))
            await dh.send_dm(member, embeds.base("Membership reinstated", f"Your {embeds.club_name()} membership has been reinstated. Welcome back.",
                                                 colour=discord.Colour.green(), thumb=self.thumb("admitted")))
        await self._post_admin(guild, embeds.base("Member reinstated", f"{student['full_name']} was reinstated by <@{admin_id}>.", colour=discord.Colour.green()))
        return f"Reinstated {student['full_name']}." + ("\n" + "\n".join(notes) if notes else "")

    async def act_revoke(self, guild, admin_id: int, student_id: int, reason: str) -> str:
        student = await self.db.arun(msvc.revoke_member, self.db, student_id, admin_id, reason)
        removed, notes = 0, []
        for member in await self._members_of(guild, student_id):
            # Take the access away first, so it's gone even if the server refuses to remove this person (e.g. the owner).
            notes += await dh.apply_roles(guild, member, self.db, remove=("member", "approved"))
            await dh.send_dm(member, embeds.base("Membership removed", f"Your {embeds.club_name()} membership has been removed.\n\n**Reason:** {reason}\n\n"
                                                 "If you believe this is a mistake, contact an administrator. You may apply again later.",
                                                 colour=embeds.DARK, thumb=self.thumb("rejected")))
            try:
                await member.kick(reason=f"RED EYE revoke by {admin_id}: {reason}"[:300])
                removed += 1
            except discord.Forbidden:
                notes.append(f"Couldn't kick {member.display_name} (Discord doesn't let bots kick the server owner or anyone above the RED EYE role). Their member role was removed, so they have no access.")
            except discord.HTTPException:
                notes.append(f"Discord refused to remove {member.display_name}. Remove them manually.")
        await self._post_admin(guild, embeds.base("Member removed", f"{student['full_name']} was removed by <@{admin_id}>.\nReason: {reason}\n"
                                                  "Their RED EYE ID and records are preserved.", colour=embeds.DARK))
        return (f"Membership of {student['full_name']} is now inactive; {removed} account(s) removed from the server. "
                "The RED EYE ID and all records are preserved." + ("\n" + "\n".join(notes) if notes else ""))

    async def _resolve(self, member, query):
        return await self.db.arun(msvc.resolve_student, self.db, query, member.id if member else None)

    # ---------- commands ----------
    @app_commands.command(name="suspend", description="Suspend a member's access (administrators only).")
    @app_commands.describe(reason="Recorded in the audit log and shown to the member", member="The member (or use query)",
                           query="RED EYE ID, student ID number, Discord ID, name or username")
    @app_commands.guild_only()
    @admin_only()
    async def suspend(self, interaction: discord.Interaction, reason: str, member: discord.Member | None = None, query: str | None = None):
        await interaction.response.defer(ephemeral=True)
        try:
            student = await self._resolve(member, query)
            await interaction.followup.send(await self.act_suspend(interaction.guild, interaction.user.id, student["id"], reason), ephemeral=True)
        except svc.ServiceError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)

    @app_commands.command(name="reinstate", description="Restore a suspended member (administrators only).")
    @app_commands.describe(member="The member (or use query)", query="RED EYE ID, student ID number, Discord ID, name or username", reason="Optional note")
    @app_commands.guild_only()
    @admin_only()
    async def reinstate(self, interaction: discord.Interaction, member: discord.Member | None = None, query: str | None = None, reason: str | None = None):
        await interaction.response.defer(ephemeral=True)
        try:
            student = await self._resolve(member, query)
            await interaction.followup.send(await self.act_reinstate(interaction.guild, interaction.user.id, student["id"], reason), ephemeral=True)
        except svc.ServiceError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)

    @app_commands.command(name="revoke", description="Remove a member from the club and server; records are kept (administrators only).")
    @app_commands.describe(reason="Recorded in the audit log and shown to the member", member="The member (or use query)",
                           query="RED EYE ID, student ID number, Discord ID, name or username")
    @app_commands.guild_only()
    @admin_only()
    async def revoke(self, interaction: discord.Interaction, reason: str, member: discord.Member | None = None, query: str | None = None):
        try:
            student = await self._resolve(member, query)
        except svc.ServiceError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        guild, admin_id = interaction.guild, interaction.user.id

        async def go():
            return await self.act_revoke(guild, admin_id, student["id"], reason)

        await interaction.response.send_message(
            f"Remove **{student['full_name']}** (`{student['red_eye_id'] or 'no ID'}`) from the club and the server?\n"
            "Their RED EYE ID and all records stay on file. This can't be undone with a button.",
            view=ConfirmView(admin_id, go), ephemeral=True)

    @app_commands.command(name="memberinfo", description="View a member's full administrative record (administrators only).")
    @app_commands.describe(member="The member (or use query)", query="RED EYE ID, student ID number, Discord ID, name or username")
    @app_commands.guild_only()
    @admin_only()
    async def memberinfo(self, interaction: discord.Interaction, member: discord.Member | None = None, query: str | None = None):
        try:
            student = await self._resolve(member, query)
        except svc.ServiceError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        record = await self.db.arun(msvc.student_record, self.db, student["id"])
        await interaction.response.send_message(embed=embeds.member_record(record, self.thumb("status")), ephemeral=True)

    @app_commands.command(name="lookup", description="Search student and RED EYE ID records (administrators only).")
    @app_commands.describe(query="Name, student ID number, RED EYE ID, Discord username or Discord user ID")
    @app_commands.guild_only()
    @admin_only()
    async def lookup(self, interaction: discord.Interaction, query: str):
        rows, total = await self.db.arun(msvc.search_students, self.db, query)
        if not rows:
            return await interaction.response.send_message("No records match that search.", ephemeral=True)
        embed = embeds.base(f"Lookup · {total} match(es)", "\n".join(embeds.student_line(r) for r in rows), colour=embeds.DARK)
        if total > len(rows):
            embed.set_footer(text=f"Showing {len(rows)} of {total}. Narrow your search, or use /dashboard to page through results.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="editmember", description="Correct a student's registered information (administrators only).")
    @app_commands.describe(query="RED EYE ID, student ID number, Discord ID, name or username", field="What to correct",
                           value="The corrected value", reason="Why (recorded in the audit log)")
    @app_commands.choices(field=FIELD_CHOICES)
    @app_commands.guild_only()
    @admin_only()
    async def editmember(self, interaction: discord.Interaction, query: str, field: app_commands.Choice[str], value: str, reason: str):
        await interaction.response.defer(ephemeral=True)
        try:
            student = await self.db.arun(msvc.resolve_student, self.db, query, None)
            await self.db.arun(msvc.edit_student, self.db, student["id"], interaction.user.id, {field.value: value}, reason, self.bot.email_domain())
        except svc.ServiceError as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)
        await interaction.followup.send(f"Updated **{field.name}** for {student['full_name']}. The change is recorded in the audit log.", ephemeral=True)

    @app_commands.command(name="export", description="Export the student registry as a CSV file (administrators only).")
    @app_commands.describe(detailed="Include private details. Requires the server Administrator permission.")
    @app_commands.guild_only()
    @admin_only()
    async def export(self, interaction: discord.Interaction, detailed: bool = False):
        if detailed and not interaction.user.guild_permissions.administrator:
            return await interaction.response.send_message(
                "Detailed exports include private student information, so they need the server **Administrator** permission. "
                "The basic export is available to you.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        text, count = await self.db.arun(msvc.export_csv, self.db, detailed)
        await self.db.arun(log_standalone, self.db, "export_created", actor_id=interaction.user.id,
                           details=f"{'detailed' if detailed else 'basic'} export of {count} record(s)")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
        file = discord.File(io.BytesIO(text.encode("utf-8-sig")), filename=f"redeye-registry-{'detailed' if detailed else 'basic'}-{stamp}.csv")
        await interaction.followup.send(f"Exported {count} record(s). This file is only visible to you; store it carefully and delete it when done.",
                                        file=file, ephemeral=True)

    # ---------- student corrections ----------
    @app_commands.command(name="updateprofile", description="Ask an administrator to correct your registered information.")
    @app_commands.describe(field="What needs correcting", new_value="The correct value")
    @app_commands.choices(field=FIELD_CHOICES)
    @app_commands.guild_only()
    @app_commands.checks.cooldown(3, 60.0, key=lambda i: i.user.id)
    async def updateprofile(self, interaction: discord.Interaction, field: app_commands.Choice[str], new_value: str):
        await interaction.response.defer(ephemeral=True)
        try:
            req = await self.db.arun(msvc.create_change_request, self.db, interaction.user.id, field.value, new_value, self.bot.email_domain())
        except svc.ServiceError as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)
        channel = dh.get_channel(interaction.guild, self.db, "review")
        if channel:
            e = embeds.base("Profile correction request", colour=embeds.DARK)
            e.add_field(name="Student", value=f"<@{interaction.user.id}>")
            e.add_field(name="Field", value=field.name)
            e.add_field(name="Current", value=req["old_value"] or "—", inline=False)
            e.add_field(name="Requested", value=req["requested_value"], inline=False)
            try:
                message = await channel.send(embed=e, view=ProfileChangeView())
                await self.db.arun(msvc.set_change_message, self.db, req["id"], message.id)
            except discord.HTTPException:
                log.exception("Could not post the correction request")
        await interaction.followup.send("Your correction request was sent to the administrators. You'll get a message with their decision.", ephemeral=True)

    async def on_change(self, interaction: discord.Interaction, approve: bool) -> None:
        role_id = await self.db.arun(resolve_admin_role_id, self.bot)
        if not is_admin(interaction.user, role_id):
            return await interaction.response.send_message("You are not authorized to review requests.", ephemeral=True)
        req = await self.db.arun(msvc.get_change_by_message, self.db, interaction.message.id)
        if req is None:
            return await interaction.response.send_message("I can't find that request.", ephemeral=True)
        if approve:
            await interaction.response.defer(ephemeral=True)
            await self._resolve_change(interaction, req, True, None)
        else:
            async def done(modal_interaction: discord.Interaction, note: str):
                await modal_interaction.response.defer(ephemeral=True)
                await self._resolve_change(modal_interaction, req, False, note)

            await interaction.response.send_modal(ReasonModal("Deny correction", "Reason (the student will see this)", "Why can't this be changed?", done))

    async def _resolve_change(self, interaction, req, approve: bool, note: str | None) -> None:
        try:
            done = await self.db.arun(msvc.resolve_change_request, self.db, req["id"], interaction.user.id, approve, note, self.bot.email_domain())
        except svc.ServiceError as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)
        try:
            if interaction.message:
                e = interaction.message.embeds[0]
                e.colour = discord.Colour.green() if approve else embeds.DARK
                e.add_field(name="Decision", value=f"{'Approved' if approve else 'Denied'} by {interaction.user.mention}", inline=False)
                await interaction.message.edit(embed=e, view=None)
        except (discord.HTTPException, IndexError):
            pass
        student_ids = await self.db.arun(msvc.discord_ids, self.db, done["student_id"])
        for uid in student_ids:
            member = await dh.fetch_member(interaction.guild, uid)
            if member:
                text = ("Your correction was approved and your record has been updated." if approve
                        else f"Your correction request was not approved.\n\n**Reason:** {note}")
                await dh.send_dm(member, embeds.base("Correction request " + ("approved" if approve else "declined"), text,
                                                     colour=discord.Colour.green() if approve else embeds.DARK, thumb=self.thumb("approved" if approve else "rejected")))
        await interaction.followup.send("Done. The student has been notified.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Members(bot))
