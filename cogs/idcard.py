"""The member ID card: profile photo upload and card generation."""
from __future__ import annotations

import asyncio
import io
import logging

import discord
from discord import app_commands
from discord.ext import commands

from integrations.id_vault import VaultError
from services import branding as bsvc
from services import identification_service as isvc
from services import idcard
from services import photo_service as psvc

log = logging.getLogger("redeye.idcard")


class IdCard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @property
    def db(self):
        return self.bot.db

    @app_commands.command(name="idcard", description="Create or update your member ID card.")
    @app_commands.describe(photo="A clear photo of yourself facing the camera. Leave empty to rebuild the card with your saved photo.")
    @app_commands.guild_only()
    @app_commands.checks.cooldown(4, 60.0, key=lambda i: i.user.id)
    async def idcard(self, interaction: discord.Interaction, photo: discord.Attachment | None = None):
        await interaction.response.defer(ephemeral=True)
        db = self.db
        profile = await db.arun(isvc.get_profile, db, interaction.user.id)
        if profile is None or not profile["red_eye_id"]:
            return await interaction.followup.send(
                "Your ID card is created after your application is approved and you agree to the rules. Check **/applicationstatus**.", ephemeral=True)
        if profile["membership_status"] == "inactive":
            return await interaction.followup.send("Your membership isn't active, so I can't make a card. Please contact an administrator.", ephemeral=True)
        student_id = profile["student_id"]

        if photo is not None:
            if photo.size > idcard.MAX_PHOTO_BYTES:
                return await interaction.followup.send("That photo is too large. Please send one under 8 MB.", ephemeral=True)
            try:
                raw = await photo.read()
            except discord.HTTPException:
                return await interaction.followup.send("I couldn't download that file. Please try again.", ephemeral=True)
            try:
                jpeg = await asyncio.to_thread(idcard.prepare_photo, raw)
            except idcard.CardError as exc:
                return await interaction.followup.send(str(exc), ephemeral=True)
            try:
                stored = await db.arun(self.bot.vault.save, f"PHOTO-{student_id}", jpeg)
            except VaultError:
                log.exception("Could not store the profile photo")
                return await interaction.followup.send("I couldn't store your photo securely right now. Please try again shortly.", ephemeral=True)
            old = await db.arun(psvc.save_photo, db, student_id, stored, "image/jpeg", interaction.user.id)
            if old:
                try:
                    await db.arun(self.bot.vault.delete, old)
                except VaultError:
                    log.warning("Could not delete the previous profile photo file")
        else:
            record = await db.arun(psvc.get_photo, db, student_id)
            if record is None:
                return await interaction.followup.send("I don't have a photo of you yet. Type **/idcard** and attach a clear photo of yourself.", ephemeral=True)
            try:
                jpeg = await db.arun(self.bot.vault.load, record["local_path"])
            except VaultError:
                return await interaction.followup.send("I couldn't open your saved photo. Please run **/idcard** again and attach a new one.", ephemeral=True)

        data = idcard.CardData(
            name=profile["full_name"], email=profile["school_email"], id_no=profile["red_eye_id"],
            join_date=idcard.join_date_text(profile["issued_at"], idcard.load_layout().get("timezone", "Asia/Manila")),
            verified=profile["membership_status"] == "active",
            title=bsvc.get(db, "card_title"), role=bsvc.get(db, "card_role_label"))
        png = await asyncio.to_thread(idcard.render_card, data, jpeg)
        await interaction.followup.send(
            "Here's your member ID card. Only you can see this message, so save the image to your phone. "
            "Run **/idcard** with a new photo any time to change your picture. Your photo is used only for this card and is deleted if your membership ends.",
            file=discord.File(io.BytesIO(png), filename=f"{profile['red_eye_id']}-card.png"), ephemeral=True)


async def setup(bot):
    await bot.add_cog(IdCard(bot))
