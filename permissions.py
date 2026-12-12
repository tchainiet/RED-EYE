"""Permission checks for administrative actions."""
from __future__ import annotations

from typing import Any

import discord
from discord import app_commands


def is_admin(member: Any, admin_role_id: int | None) -> bool:
    """True for members holding the configured Administrator role, or Discord server administrators."""
    if member is None:
        return False
    perms = getattr(member, "guild_permissions", None)
    if perms is not None and getattr(perms, "administrator", False):
        return True
    if admin_role_id is None:
        return False
    return any(getattr(role, "id", None) == admin_role_id for role in getattr(member, "roles", []))


def resolve_admin_role_id(bot: Any) -> int | None:
    """Admin role from the database (set by /setup) or the environment fallback."""
    raw = bot.db.get_config("role.administrator")
    if raw and raw.isdigit():
        return int(raw)
    return bot.config.admin_role_id


def admin_only():
    """Slash-command check: only authorized administrators may run the command."""

    async def predicate(interaction: discord.Interaction) -> bool:
        bot = interaction.client
        role_id = await bot.db.arun(resolve_admin_role_id, bot)
        if is_admin(interaction.user, role_id):
            return True
        raise app_commands.CheckFailure("You are not authorized to use this command.")

    return app_commands.check(predicate)
