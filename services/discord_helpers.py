"""Small Discord helpers: roles, direct messages, member lookups."""
from __future__ import annotations

import logging

import discord

log = logging.getLogger("redeye.discord")


def config_id(db, key: str) -> int | None:
    raw = db.get_config(key)
    return int(raw) if raw and raw.isdigit() else None


def get_role(guild: discord.Guild, db, key: str) -> discord.Role | None:
    rid = config_id(db, f"role.{key}")
    return guild.get_role(rid) if rid else None


def get_channel(guild: discord.Guild, db, key: str):
    cid = config_id(db, f"channel.{key}")
    return guild.get_channel(cid) if cid else None


def setup_problems(guild: discord.Guild, db) -> list[str]:
    """What an administrator still needs to do before verification can run."""
    problems = []
    for key in ("pending", "approved", "rejected", "member", "administrator"):
        if get_role(guild, db, key) is None:
            problems.append(f"role '{key}' missing")
    for key in ("review", "welcome", "verification"):
        if get_channel(guild, db, key) is None:
            problems.append(f"channel '{key}' missing")
    return problems


async def fetch_member(guild: discord.Guild, user_id: int) -> discord.Member | None:
    member = guild.get_member(user_id)
    if member:
        return member
    try:
        return await guild.fetch_member(user_id)
    except (discord.NotFound, discord.HTTPException):
        return None


async def apply_roles(guild: discord.Guild, member: discord.Member | None, db, *, add=(), remove=()) -> list[str]:
    """Swap status roles. Returns a list of problems (empty when everything worked)."""
    if member is None:
        return ["The person is no longer in the server, so roles were not changed."]
    to_add = [r for k in add if (r := get_role(guild, db, k)) and r not in member.roles]
    to_remove = [r for k in remove if (r := get_role(guild, db, k)) and r in member.roles]
    problems: list[str] = []
    try:
        if to_remove:
            await member.remove_roles(*to_remove, reason="RED EYE status change")
        if to_add:
            await member.add_roles(*to_add, reason="RED EYE status change")
    except discord.Forbidden:
        problems.append("Role change failed: move the **RED EYE** role above the status roles in Server Settings → Roles.")
    except discord.HTTPException as exc:
        log.warning("Role change failed: %s", exc)
        problems.append("Role change failed because of a Discord error. Try the role change manually.")
    return problems


async def send_dm(user: discord.abc.User, embed: discord.Embed, view: discord.ui.View | None = None) -> bool:
    try:
        if view is not None:
            await user.send(embed=embed, view=view)
        else:
            await user.send(embed=embed)
        return True
    except (discord.Forbidden, discord.HTTPException):
        return False
