"""/help: shows each person only the commands they can use."""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from security.permissions import is_admin, resolve_admin_role_id
from ui import embeds

STUDENT = [
    ("/verify", "Start or continue your registration"), ("/submitid", "Attach your school ID photo"),
    ("/applicationstatus", "Check your application"), ("/myid", "See your RED EYE ID"),
    ("/myprofile", "See your registered information"), ("/updateprofile", "Ask for a correction"),
    ("/acceptrules", "Agree to updated rules"), ("/help", "Show this list"),
]
ADMIN = [
    ("/dashboard", "Open the administrative dashboard"), ("/lookup", "Search student records"), ("/memberinfo", "Full member record"),
    ("/approve · /reject · /requestinformation · /flag", "Decide an application by reference number"),
    ("/suspend · /reinstate · /revoke", "Manage membership"), ("/editmember", "Correct student information"),
    ("/rules view · /rules publish", "Manage the Rules and Regulations"), ("/export", "Export the registry (CSV)"),
    ("/systemsettings", "Configure RED EYE"), ("/backup", "Back up the database now"),
    ("/setup · /status · /postpanel", "Server setup and health"),
]


class Help(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="help", description="Show the commands you can use.")
    @app_commands.checks.cooldown(5, 30.0, key=lambda i: i.user.id)
    async def help(self, interaction: discord.Interaction):
        e = embeds.base("How can Reddie help?", "Here's what you can do with RED EYE.", thumb=embeds.reddie_thumb(self.bot.db, "default"))
        e.add_field(name="For members and applicants", value="\n".join(f"**{c}**: {d}" for c, d in STUDENT), inline=False)
        role_id = await self.bot.db.arun(resolve_admin_role_id, self.bot)
        if is_admin(interaction.user, role_id):
            e.add_field(name="For administrators", value="\n".join(f"**{c}**: {d}" for c, d in ADMIN), inline=False)
        await interaction.response.send_message(embed=e, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Help(bot))
