"""Consistent RED EYE / Reddie message designs."""
from __future__ import annotations

from datetime import datetime

import discord

RED = discord.Colour.from_rgb(200, 16, 46)
DARK = discord.Colour.from_rgb(40, 40, 40)
GREY = discord.Colour.from_rgb(120, 120, 120)
FOOTER = "RED EYE · The Red Pin Club"

STATUS_LABEL = {
    "draft": "Draft (not submitted)", "pending": "Pending review", "info_requested": "Information requested",
    "flagged": "Flagged for review", "approved": "Approved", "rejected": "Rejected",
    "cancelled": "Cancelled", "rules_declined": "Rules declined", "completed": "Completed",
}
STATUS_COLOUR = {
    "pending": RED, "flagged": discord.Colour.orange(), "info_requested": discord.Colour.gold(),
    "approved": discord.Colour.green(), "rejected": DARK, "cancelled": GREY, "draft": GREY,
    "rules_declined": GREY, "completed": discord.Colour.green(),
}


def reddie_thumb(db, expression: str = "default") -> str | None:
    """Administrators can set reddie.<expression> image URLs; None means no image yet (placeholder)."""
    return db.get_config(f"reddie.{expression}") or db.get_config("reddie.default")


def base(title: str, description: str | None = None, *, colour=RED, thumb: str | None = None) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, colour=colour)
    embed.set_author(name="Reddie · RED EYE")
    if thumb:
        embed.set_thumbnail(url=thumb)
    embed.set_footer(text=FOOTER)
    return embed


def ts(iso: str | None) -> str:
    if not iso:
        return "—"
    return f"<t:{int(datetime.fromisoformat(iso).timestamp())}:f>"


def welcome(thumb=None) -> discord.Embed:
    return base(
        "Welcome to The Red Pin Club",
        "Hi, I'm Reddie. Before you can enter the club, RED EYE has to confirm that you are a student. "
        "It takes about five minutes.\n\n"
        "**1.** Register your details\n**2.** Upload a photo of your school ID\n**3.** An administrator reviews it\n"
        "**4.** Agree to the Rules and Regulations\n**5.** Receive your RED EYE ID\n\n"
        "**Privacy:** your school ID photo is seen only by RED EYE administrators and is deleted shortly after "
        "your application is decided.",
        thumb=thumb)


def upload_instructions(app, thumb=None) -> discord.Embed:
    return base(
        "Step 2 of 3 · Upload your school ID",
        f"Thanks, {app['full_name']}. Your details are saved (reference **{app['reference_number']}**).\n\n"
        "Now type **/submitid** and attach a clear photo of the **front of your school ID**. "
        "Make sure your name and ID number are readable.\n\n"
        "Only you can see that command and your photo while you send it.", thumb=thumb)


def summary(app, thumb=None) -> discord.Embed:
    e = base("Step 3 of 3 · Check and submit",
             "Please check everything. When it's right, tap **Submit application**.", thumb=thumb)
    e.add_field(name="Full legal name", value=app["full_name"], inline=False)
    e.add_field(name="Student ID number", value=app["student_number"])
    e.add_field(name="Grade / Section", value=f"{app['grade_level']} · {app['section']}")
    e.add_field(name="School email", value=app["school_email"], inline=False)
    e.add_field(name="School ID photo", value="Received ✔", inline=False)
    e.add_field(name="Reference", value=app["reference_number"])
    return e


def review_embed(app, *, revisions: int = 0, doc_status: str | None = None) -> discord.Embed:
    status = app["status"]
    e = discord.Embed(title=f"Application {app['reference_number']}", colour=STATUS_COLOUR.get(status, RED))
    e.set_author(name="RED EYE · Administrative review")
    e.add_field(name="Full legal name", value=app["full_name"] or "—", inline=False)
    e.add_field(name="Student ID number", value=app["student_number"] or "—")
    e.add_field(name="Grade / Section", value=f"{app['grade_level']} · {app['section']}")
    e.add_field(name="School email", value=app["school_email"] or "—", inline=False)
    e.add_field(name="Discord", value=f"<@{app['discord_user_id']}> ({app['discord_username']})")
    e.add_field(name="Discord user ID", value=str(app["discord_user_id"]))
    e.add_field(name="Submitted", value=ts(app["submitted_at"]))
    e.add_field(name="Status", value=STATUS_LABEL.get(status, status))
    photo = {"stored": "Stored (admin view only)", "deleted": "Deleted per retention rule",
             "delete_failed": "Deletion pending", None: "None on file"}.get(doc_status, doc_status)
    e.add_field(name="School ID photo", value=photo)
    if revisions:
        e.add_field(name="Revisions", value=f"{revisions} earlier version(s) kept in history")
    if app["flag_reason"] and status == "flagged":
        e.add_field(name="Flag reason", value=app["flag_reason"], inline=False)
    if status == "info_requested" and app["info_request"]:
        e.add_field(name="Information requested", value=app["info_request"], inline=False)
    if app["decided_by"] and status in ("approved", "rejected"):
        e.add_field(name="Decision", value=f"{STATUS_LABEL[status]} by <@{app['decided_by']}> on {ts(app['decided_at'])}", inline=False)
    if status == "rejected" and app["decision_reason"]:
        e.add_field(name="Reason", value=app["decision_reason"], inline=False)
    if status == "cancelled" and app["decision_reason"]:
        e.add_field(name="Cancelled", value=app["decision_reason"], inline=False)
    e.set_footer(text=FOOTER)
    return e


def student_status(app, thumb=None) -> discord.Embed:
    status = app["status"]
    shown = "Pending review" if status == "flagged" else STATUS_LABEL.get(status, status)  # flags stay internal
    e = base("Your application", colour=STATUS_COLOUR.get("pending" if status == "flagged" else status, RED), thumb=thumb)
    e.add_field(name="Reference", value=app["reference_number"])
    e.add_field(name="Status", value=shown)
    e.add_field(name="Submitted", value=ts(app["submitted_at"]))
    if status == "info_requested":
        e.add_field(name="What we need from you", value=app["info_request"] or "—", inline=False)
        e.add_field(name="Next step", value="Run **/verify** to correct your application.", inline=False)
    elif status == "draft":
        e.add_field(name="Next step", value="Run **/verify** to continue your registration.", inline=False)
    elif status == "rejected":
        e.add_field(name="Reason", value=app["decision_reason"] or "—", inline=False)
        e.add_field(name="Next step", value="You may apply again with **/verify**.", inline=False)
    elif status == "approved":
        e.add_field(name="Next step", value="Your identity is approved. Run **/verify** to read and agree to the Rules and Regulations.", inline=False)
    elif status == "completed":
        e.add_field(name="Next step", value="You're a verified member. Use **/myid** to see your RED EYE ID.", inline=False)
    elif status == "rules_declined":
        e.add_field(name="What happened", value="You chose not to accept the Rules and Regulations, so you were not admitted. You may apply again with **/verify**.", inline=False)
    return e


def rules_embed(rules, thumb=None, intro: str | None = None) -> discord.Embed:
    e = discord.Embed(title="Rules and Regulations", description=(intro + "\n\n" if intro else "") + rules["content"], colour=RED)
    e.set_author(name="Reddie · RED EYE")
    if thumb:
        e.set_thumbnail(url=thumb)
    e.set_footer(text=f"{FOOTER} · Rules and Regulations {rules['version']}")
    return e


def rules_version_from_message(message) -> str | None:
    """The version a person was shown is stored in the footer of the message they clicked on."""
    try:
        text = message.embeds[0].footer.text or ""
    except (IndexError, AttributeError):
        return None
    marker = "Rules and Regulations "
    return text.rsplit(marker, 1)[-1].strip() if marker in text else None


def admitted(red_eye_id: str, new_id: bool, version: str, thumb=None) -> discord.Embed:
    e = base("Welcome to The Red Pin Club",
             "You're verified. " + ("Your RED EYE ID has been issued." if new_id else "Welcome back. Your original RED EYE ID has been restored."),
             colour=discord.Colour.green(), thumb=thumb)
    e.add_field(name="Your RED EYE ID", value=f"**{red_eye_id}**")
    e.add_field(name="Rules accepted", value=version)
    e.add_field(name="Keep in mind", value="Your ID stays the same for as long as you're a member. Use **/myid** any time to see it.", inline=False)
    return e


def profile(row, thumb=None) -> discord.Embed:
    e = base("Your RED EYE profile", thumb=thumb)
    e.add_field(name="RED EYE ID", value=row["red_eye_id"] or "Not issued yet")
    e.add_field(name="Membership", value=(row["membership_status"] or "none").title())
    e.add_field(name="Full legal name", value=row["full_name"], inline=False)
    e.add_field(name="Student ID number", value=row["student_number"])
    e.add_field(name="Grade / Section", value=f"{row['grade_level']} · {row['section']}")
    e.add_field(name="School email", value=row["school_email"], inline=False)
    e.add_field(name="Rules accepted", value=row["rules_version"] or "—")
    return e


def member_record(rec: dict, thumb=None) -> discord.Embed:
    s, full = rec["student"], rec["full"]
    e = base(f"Member record · {s['full_name']}", colour=STATUS_COLOUR.get("approved") if s["membership_status"] == "active" else DARK, thumb=thumb)
    e.add_field(name="RED EYE ID", value=s["red_eye_id"] or "Not issued")
    e.add_field(name="Membership", value=(s["membership_status"] or "none").title())
    e.add_field(name="Student ID number", value=s["student_number"])
    e.add_field(name="Grade / Section", value=f"{full['grade_level']} · {full['section']}")
    e.add_field(name="Registered", value=ts(full["created_at"]))
    e.add_field(name="School email", value=full["school_email"], inline=False)
    accounts = "\n".join(f"<@{a['discord_user_id']}> ({a['username']})" + (" · left" if a["left_at"] else "") for a in rec["accounts"])
    e.add_field(name="Discord account(s)", value=accounts or "—", inline=False)
    apps = "\n".join(f"`{a['reference_number']}` · {STATUS_LABEL.get(a['status'], a['status'])}" for a in rec["applications"][:5])
    e.add_field(name="Applications", value=apps or "—", inline=False)
    hist = "\n".join(f"{h['previous_status'] or '—'} → **{h['new_status']}** · {ts(h['changed_at'])}"
                     + (f" · {h['reason']}" if h["reason"] else "") for h in rec["history"][:5])
    e.add_field(name="Status history", value=(hist or "—")[:1000], inline=False)
    if rec["suspensions"]:
        sus = "\n".join(f"{x['action']} by <@{x['admin_id']}> · {ts(x['created_at'])} · {x['reason'] or ''}" for x in rec["suspensions"][:3])
        e.add_field(name="Suspensions / removals", value=sus[:1000], inline=False)
    rules = next((r for r in rec["rules"] if r["decision"] == "agreed"), None)
    e.add_field(name="Rules accepted", value=rules["rules_version"] if rules else "—")
    return e


def student_line(row) -> str:
    discord_part = f" · <@{row['discord_user_id']}>" if row["discord_user_id"] else ""
    return f"**{row['full_name']}** · {row['student_number']} · `{row['red_eye_id'] or 'no ID'}` · {(row['membership_status'] or 'none').title()}{discord_part}"


def audit_line(row) -> str:
    actor = f"<@{row['actor_discord_id']}>" if row["actor_discord_id"] else "system"
    change = f" · {row['previous_status'] or '—'}→{row['new_status']}" if row["new_status"] else ""
    reason = f" · “{row['reason'][:60]}”" if row["reason"] else ""
    return f"`#{row['event_id']}` {ts(row['created_at'])} · **{row['event_type']}** · {actor}{change}{reason}"
