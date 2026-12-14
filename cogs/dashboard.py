"""The administrative dashboard: one interactive message with six sections, entirely inside Discord."""
from __future__ import annotations

import dataclasses
import logging
import math
from dataclasses import dataclass

import discord
from discord import app_commands
from discord.ext import commands

from cogs.administration import settings_embed
from cogs.applications import ReasonModal
from cogs.members import ConfirmView
from security.permissions import admin_only, is_admin, resolve_admin_role_id
from services import application_service as svc
from services import member_service as msvc
from ui import embeds

log = logging.getLogger("redeye.dashboard")

SECTIONS = [("overview", "Overview"), ("applications", "Application management"), ("members", "Member registry"),
            ("registry", "Identification registry"), ("audit", "Audit logs"), ("settings", "System settings")]
APP_FILTERS = {
    "open": ("Needs attention (pending, flagged, info requested)", ("pending", "flagged", "info_requested")),
    "pending": ("Pending review", ("pending",)), "flagged": ("Flagged", ("flagged",)),
    "info_requested": ("Information requested", ("info_requested",)), "approved": ("Approved, awaiting rules", ("approved",)),
    "completed": ("Completed admissions", ("completed",)), "rejected": ("Rejected", ("rejected",)),
    "closed": ("Cancelled or rules declined", ("cancelled", "rules_declined")), "all": ("All applications", None),
}
REG_FILTERS = {"all": "All members", "active": "Active", "suspended": "Suspended", "inactive": "Inactive"}
AUDIT_FILTERS = {
    "all": ("All events", None),
    "applications": ("Applications", ("application_submitted", "application_resubmitted", "application_approved", "application_rejected",
                                      "application_cancelled", "information_requested", "application_flagged")),
    "admission": ("Rules and IDs", ("rules_agreed", "rules_disagreed", "rules_published", "id_generated")),
    "members": ("Membership", ("member_joined", "member_left", "member_suspended", "member_reinstated", "member_revoked")),
    "admin": ("Administrator actions", ("profile_modified", "profile_change_requested", "profile_change_resolved", "settings_changed",
                                         "id_viewed", "export_created", "backup_created", "roles_overridden", "setup_run")),
    "system": ("System", ("document_deleted", "backup_created", "sync_completed", "sync_failed")),
}


@dataclass
class DState:
    owner_id: int
    section: str = "overview"
    page: int = 0
    app_filter: str = "open"
    audit_filter: str = "all"
    reg_filter: str = "all"
    query: str = ""
    app_id: int | None = None
    student_id: int | None = None

    def but(self, **changes) -> "DState":
        return dataclasses.replace(self, **changes)


class SearchModal(discord.ui.Modal):
    def __init__(self, view: "DView", title: str):
        super().__init__(title=title, timeout=600)
        self.view_ref = view
        self.query = discord.ui.TextInput(label="Name, student ID, RED EYE ID, Discord username or ID", max_length=100, default=view.state.query or None)
        self.add_item(self.query)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.view_ref.go(interaction, query=self.query.value.strip(), page=0, student_id=None)


class EditMemberModal(discord.ui.Modal):
    def __init__(self, view: "DView", full):
        super().__init__(title="Edit member information", timeout=600)
        self.view_ref, self.student_id = view, full["id"]
        self.inputs = {
            "full_name": discord.ui.TextInput(label="Full legal name", default=full["full_name"], max_length=100),
            "student_number": discord.ui.TextInput(label="Student ID number", default=full["student_number"], max_length=20),
            "grade_level": discord.ui.TextInput(label="Grade level", default=full["grade_level"], max_length=30),
            "section": discord.ui.TextInput(label="Section", default=full["section"], max_length=30),
            "school_email": discord.ui.TextInput(label="School email", default=full["school_email"], max_length=120),
        }
        self.original = {k: full[k] for k in self.inputs}
        for item in self.inputs.values():
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        changes = {k: " ".join(v.value.split()) for k, v in self.inputs.items() if " ".join(v.value.split()) != self.original[k]}
        cog = self.view_ref.cog

        async def work():
            if not changes:
                return "Nothing was changed."
            await cog.db.arun(msvc.edit_student, cog.db, self.student_id, interaction.user.id, changes,
                              "Edited from the dashboard", cog.bot.email_domain())
            return "Updated: " + ", ".join(changes) + ". Recorded in the audit log."

        await self.view_ref.act_then_refresh(interaction, work)


class DView(discord.ui.View):
    def __init__(self, cog: "Dashboard", state: DState, source: discord.Interaction):
        super().__init__(timeout=840)
        self.cog, self.state, self.source = cog, state, source

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.state.owner_id:
            await interaction.response.send_message("This dashboard belongs to someone else. Run /dashboard to open your own.", ephemeral=True)
            return False
        role_id = await self.cog.db.arun(resolve_admin_role_id, self.cog.bot)
        if not is_admin(interaction.user, role_id):
            await interaction.response.send_message("You are not authorized to use the dashboard.", ephemeral=True)
            return False
        return True

    async def on_timeout(self) -> None:
        try:
            await self.source.edit_original_response(view=None, content="This dashboard session expired. Run **/dashboard** to open a new one.")
        except discord.HTTPException:
            pass

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        log.exception("Dashboard error", exc_info=error)
        text = "Something went wrong. Run /dashboard to start again."
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    # --- navigation ---
    async def go(self, interaction: discord.Interaction, **changes) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer()
        self.stop()
        embed, view = await self.cog.build(self.state.but(**changes), self.source)
        await interaction.edit_original_response(embed=embed, view=view, content=None)

    async def act_then_refresh(self, interaction: discord.Interaction, work, **changes) -> None:
        """Run an action, redraw the dashboard, and tell the administrator the result privately."""
        if not interaction.response.is_done():
            await interaction.response.defer()
        try:
            text = await work()
        except svc.ServiceError as exc:
            text = str(exc)
        self.stop()
        embed, view = await self.cog.build(self.state.but(**changes), self.source)
        await interaction.edit_original_response(embed=embed, view=view, content=None)
        await interaction.followup.send(text[:1900], ephemeral=True)

    # --- builders ---
    def button(self, label, style, row, callback, disabled=False):
        b = discord.ui.Button(label=label, style=style, row=row, disabled=disabled)
        b.callback = callback
        self.add_item(b)

    def select(self, placeholder, options, row, on_pick):
        sel = discord.ui.Select(placeholder=placeholder, options=options, row=row)

        async def callback(interaction: discord.Interaction):
            await on_pick(interaction, sel.values[0])

        sel.callback = callback
        self.add_item(sel)

    def pager(self, row: int, total: int) -> None:
        pages = max(1, math.ceil(total / msvc.PAGE_SIZE))
        page = self.state.page
        self.button("◀ Previous", discord.ButtonStyle.secondary, row, lambda i: self.go(i, page=page - 1), disabled=page <= 0)
        self.button(f"Page {page + 1}/{pages}", discord.ButtonStyle.secondary, row, lambda i: i.response.defer(), disabled=True)
        self.button("Next ▶", discord.ButtonStyle.secondary, row, lambda i: self.go(i, page=page + 1), disabled=page + 1 >= pages)


def _footer(embed: discord.Embed, page: int, total: int) -> discord.Embed:
    pages = max(1, math.ceil(total / msvc.PAGE_SIZE))
    embed.set_footer(text=f"{embeds.FOOTER} · {total} result(s) · page {page + 1} of {pages} · session lasts 14 minutes")
    return embed


class Dashboard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @property
    def db(self):
        return self.bot.db

    @app_commands.command(name="dashboard", description="Open the administrative dashboard (administrators only).")
    @app_commands.guild_only()
    @admin_only()
    @app_commands.checks.cooldown(3, 30.0, key=lambda i: i.user.id)
    async def dashboard(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        embed, view = await self.build(DState(owner_id=interaction.user.id), interaction)
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @app_commands.command(name="auditlogs", description="View the administrative audit log (administrators only).")
    @app_commands.describe(category="Which kind of events", page="Page number (10 events per page)")
    @app_commands.choices(category=[app_commands.Choice(name=v[0], value=k) for k, v in AUDIT_FILTERS.items()])
    @app_commands.guild_only()
    @admin_only()
    async def auditlogs(self, interaction: discord.Interaction, category: app_commands.Choice[str] | None = None, page: int = 1):
        key = category.value if category else "all"
        label, types = AUDIT_FILTERS[key]
        page = max(1, page) - 1
        rows, total = await self.db.arun(msvc.audit_page, self.db, page, types)
        e = _footer(embeds.base(f"Audit logs · {label}", "\n".join(embeds.audit_line(r) for r in rows) or "No events on this page.", colour=embeds.DARK), page, total)
        await interaction.response.send_message(embed=e, ephemeral=True)

    # ---------- section rendering ----------
    async def build(self, state: DState, source: discord.Interaction):
        view = DView(self, state, source)
        view.select("Choose a section", [discord.SelectOption(label=label, value=key, default=key == state.section) for key, label in SECTIONS], 0,
                    lambda i, v: view.go(i, section=v, page=0, app_id=None, student_id=None, query=""))
        render = getattr(self, f"_render_{state.section}")
        embed = await render(view, state, source.guild)
        return embed, view

    async def _render_overview(self, view: DView, state: DState, guild):
        o = await self.db.arun(msvc.overview, self.db)
        e = embeds.base("RED EYE dashboard", "A live summary of the verification system.", colour=embeds.RED)
        e.add_field(name="Students", value=f"Registered: **{o['students']}**\nActive members: **{o['active']}**\nSuspended: **{o['suspended']}**\nInactive: **{o['inactive']}**")
        e.add_field(name="Applications", value=f"Pending: **{o['pending']}**\nApproved: **{o['approved']}**\nRejected: **{o['rejected']}**")
        e.add_field(name="Needs attention", value=f"Information requested: **{o['info_requested']}**\nFlagged: **{o['flagged']}**")
        view.button("Refresh", discord.ButtonStyle.secondary, 1, lambda i: view.go(i))
        return e

    async def _render_settings(self, view: DView, state: DState, guild):
        view.button("Refresh", discord.ButtonStyle.secondary, 1, lambda i: view.go(i))
        return await settings_embed(self.bot, guild)

    # --- applications ---
    async def _render_applications(self, view: DView, state: DState, guild):
        apps = self.bot.get_cog("Applications")
        if state.app_id is not None:
            app = await self.db.arun(svc.get_application, self.db, state.app_id)
            if app is None:
                state.app_id = None
            else:
                return await self._app_detail(view, state, guild, apps, app)
        label, statuses = APP_FILTERS[state.app_filter]
        rows, total = await self.db.arun(msvc.applications_page, self.db, statuses, state.page)
        lines = [f"`{r['reference_number']}` · {r['full_name'] or '—'} · {embeds.STATUS_LABEL.get(r['status'], r['status'])} · {embeds.ts(r['submitted_at'])}" for r in rows]
        e = _footer(embeds.base(f"Application management · {label}", "\n".join(lines) or "No applications in this view.", colour=embeds.DARK), state.page, total)
        view.select("Filter applications", [discord.SelectOption(label=v[0][:100], value=k, default=k == state.app_filter) for k, v in APP_FILTERS.items()], 1,
                    lambda i, v: view.go(i, app_filter=v, page=0))
        if rows:
            view.select("Open an application", [discord.SelectOption(label=f"{r['reference_number']} · {r['full_name'] or '—'}"[:100], value=str(r["id"]),
                                                                     description=embeds.STATUS_LABEL.get(r["status"], r["status"])[:100]) for r in rows], 2,
                        lambda i, v: view.go(i, app_id=int(v)))
        view.pager(3, total)
        return e

    async def _app_detail(self, view: DView, state: DState, guild, apps, app):
        revisions = await self.db.arun(svc.revision_count, self.db, app["id"])
        doc = await self.db.arun(svc.get_document, self.db, app["id"])
        e = embeds.review_embed(app, revisions=revisions, doc_status=doc["status"] if doc else None)
        reviewable = app["status"] in ("pending", "flagged")
        app_id = app["id"]

        async def approve(i):
            await view.act_then_refresh(i, lambda: apps.act_approve(guild, i.user.id, app_id))

        def modal(title, label, hint, action):
            async def cb(i):
                async def done(mi, text):
                    await view.act_then_refresh(mi, lambda: action(guild, mi.user.id, app_id, text))
                await i.response.send_modal(ReasonModal(title, label, hint, done))
            return cb

        async def view_id(i):
            await apps.send_id_photo(i, app)

        async def history(i):
            await i.response.defer(ephemeral=True)
            rows, total = await self.db.arun(msvc.audit_page, self.db, 0, None, app_id, None, 15)
            text = "\n".join(embeds.audit_line(r) for r in rows) or "No events recorded."
            await i.followup.send(embed=embeds.base(f"History · {app['reference_number']}", text, colour=embeds.DARK).set_footer(
                text=f"{total} event(s), newest first · {revisions} earlier version(s) of the details kept"), ephemeral=True)

        view.button("Approve", discord.ButtonStyle.success, 1, approve, disabled=not reviewable)
        view.button("Reject", discord.ButtonStyle.danger, 1, modal("Reject application", "Reason (the applicant will see this)", "Why is this being rejected?", apps.act_reject), disabled=not reviewable)
        view.button("Request info", discord.ButtonStyle.primary, 1, modal("Request information", "What is missing or incorrect?", "Tell the applicant what to fix.", apps.act_info), disabled=not reviewable)
        view.button("Flag", discord.ButtonStyle.secondary, 1, modal("Flag application", "Why does this need investigation?", "Visible to administrators only.", apps.act_flag),
                    disabled=app["status"] not in ("pending", "info_requested"))
        view.button("View ID", discord.ButtonStyle.secondary, 1, view_id, disabled=not (doc and doc["status"] == "stored"))
        view.button("History", discord.ButtonStyle.secondary, 2, history)
        view.button("Back to list", discord.ButtonStyle.secondary, 2, lambda i: view.go(i, app_id=None))
        return e

    # --- members ---
    async def _render_members(self, view: DView, state: DState, guild):
        if state.student_id is not None:
            record = await self.db.arun(msvc.student_record, self.db, state.student_id)
            if record is not None:
                return self._member_detail(view, state, guild, record)
            state.student_id = None
        rows, total = (await self.db.arun(msvc.search_students, self.db, state.query, msvc.PAGE_SIZE, state.page * msvc.PAGE_SIZE)) if state.query else ([], 0)
        if state.query:
            body = "\n".join(embeds.student_line(r) for r in rows) or "No records match that search."
        else:
            body = "Press **Search** to find a student by name, student ID number, RED EYE ID, Discord username or Discord user ID."
        e = _footer(embeds.base("Member registry", body, colour=embeds.DARK), state.page, total)

        async def search(i):
            await i.response.send_modal(SearchModal(view, "Search members"))

        view.button("Search", discord.ButtonStyle.primary, 1, search)
        view.button("Clear", discord.ButtonStyle.secondary, 1, lambda i: view.go(i, query="", page=0), disabled=not state.query)
        if rows:
            view.select("Open a member record", [discord.SelectOption(label=f"{r['full_name']} · {r['student_number']}"[:100], value=str(r["id"]),
                                                                      description=f"{r['red_eye_id'] or 'no ID'} · {r['membership_status']}") for r in rows], 2,
                        lambda i, v: view.go(i, student_id=int(v)))
            view.pager(3, total)
        return e

    def _member_detail(self, view: DView, state: DState, guild, record):
        student, members, sid = record["student"], self.bot.get_cog("Members"), record["student"]["id"]
        status = student["membership_status"]

        def modal(title, action, optional=False):
            async def cb(i):
                async def done(mi, text):
                    await view.act_then_refresh(mi, lambda: action(guild, mi.user.id, sid, text))
                await i.response.send_modal(ReasonModal(title, "Reason (recorded in the audit log)", "Required.", done))
            return cb

        async def revoke(i):
            async def done(mi, text):
                async def go():
                    return await members.act_revoke(guild, mi.user.id, sid, text)

                async def after():
                    return await go()

                await mi.response.send_message(f"Remove **{student['full_name']}** from the club and the server? Their RED EYE ID and records are kept.",
                                               view=ConfirmView(mi.user.id, after), ephemeral=True)
            await i.response.send_modal(ReasonModal("Remove member", "Reason (shown to the member)", "Required.", done))

        async def edit(i):
            await i.response.send_modal(EditMemberModal(view, record["full"]))

        async def reinstate(i):
            await view.act_then_refresh(i, lambda: members.act_reinstate(guild, i.user.id, sid, "Reinstated from the dashboard"))

        view.button("Suspend", discord.ButtonStyle.danger, 1, modal("Suspend member", members.act_suspend), disabled=status != "active")
        view.button("Reinstate", discord.ButtonStyle.success, 1, reinstate, disabled=status != "suspended")
        view.button("Remove", discord.ButtonStyle.danger, 1, revoke, disabled=status not in ("active", "suspended"))
        view.button("Edit info", discord.ButtonStyle.primary, 1, edit)
        view.button("Back to results", discord.ButtonStyle.secondary, 2, lambda i: view.go(i, student_id=None))
        return embeds.member_record(record, embeds.reddie_thumb(self.db, "status"))

    # --- identification registry ---
    async def _render_registry(self, view: DView, state: DState, guild):
        status = None if state.reg_filter == "all" else state.reg_filter
        rows, total = await self.db.arun(msvc.registry_page, self.db, state.page, status, state.query or None)
        lines = [f"`{r['red_eye_id']}` · **{r['full_name']}** · {r['student_number']} · registered {embeds.ts(r['created_at'])}"
                 + (f" · <@{r['discord_user_id']}>" if r["discord_user_id"] else "") + f" · {r['membership_status'].title()}" for r in rows]
        title = "Identification registry" + (f" · “{state.query}”" if state.query else "")
        e = _footer(embeds.base(title, "\n".join(lines) or "No identification records match.", colour=embeds.DARK), state.page, total)
        view.select("Filter by membership status", [discord.SelectOption(label=v, value=k, default=k == state.reg_filter) for k, v in REG_FILTERS.items()], 1,
                    lambda i, v: view.go(i, reg_filter=v, page=0))

        async def search(i):
            await i.response.send_modal(SearchModal(view, "Search the registry"))

        view.button("Search", discord.ButtonStyle.primary, 2, search)
        view.button("Clear", discord.ButtonStyle.secondary, 2, lambda i: view.go(i, query="", page=0), disabled=not state.query)
        pages = max(1, math.ceil(total / msvc.PAGE_SIZE))
        view.button("◀", discord.ButtonStyle.secondary, 2, lambda i: view.go(i, page=state.page - 1), disabled=state.page <= 0)
        view.button("▶", discord.ButtonStyle.secondary, 2, lambda i: view.go(i, page=state.page + 1), disabled=state.page + 1 >= pages)
        return e

    # --- audit logs ---
    async def _render_audit(self, view: DView, state: DState, guild):
        label, types = AUDIT_FILTERS[state.audit_filter]
        rows, total = await self.db.arun(msvc.audit_page, self.db, state.page, types)
        e = _footer(embeds.base(f"Audit logs · {label}", "\n".join(embeds.audit_line(r) for r in rows) or "No events recorded yet.", colour=embeds.DARK), state.page, total)
        view.select("Filter events", [discord.SelectOption(label=v[0], value=k, default=k == state.audit_filter) for k, v in AUDIT_FILTERS.items()], 1,
                    lambda i, v: view.go(i, audit_filter=v, page=0))
        view.pager(2, total)
        return e


async def setup(bot):
    await bot.add_cog(Dashboard(bot))
