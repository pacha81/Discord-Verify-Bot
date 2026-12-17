"""Private moderation tools. No access to other servers or role changes."""
import discord
from performance import timed_callback
from commands import LABELS


def register(client):
    guild = client.cfg.guild

    async def allowed(it):
        if it.guild_id != guild:
            return False
        member = await client.member(it.guild, it.user.id)
        return bool(member and member.get_role(client.cfg.moderator))

    @client.tree.command(name="case_history", guild=client.configured_guild,
                         description="Последние заявки участника и внутренние заметки")
    @timed_callback(client, "case_history")
    async def history(interaction: discord.Interaction, member: discord.Member):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await allowed(interaction):
            return await interaction.followup.send("Нужна роль модератора.", ephemeral=True)
        rows = await client.db_call(client.store.cases, guild, member.id)
        text = '\n'.join(f"№{key} · {LABELS[status]} · {note or '—'}" for key, status, note in rows)
        await interaction.followup.send(text or "Заявок нет.", ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())

    @client.tree.command(name="case_note", guild=client.configured_guild,
                         description="Обновить внутреннюю заметку к заявке")
    @timed_callback(client, "case_note")
    async def note(interaction: discord.Interaction, number: int, text: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await allowed(interaction):
            return await interaction.followup.send("Нужна роль модератора.", ephemeral=True)
        if not 1 <= len(text.strip()) <= 250:
            return await interaction.followup.send("Допустимо от 1 до 250 символов.", ephemeral=True)
        ok = await client.db_call(client.store.note, guild, number, interaction.user.id, text.strip())
        await interaction.followup.send("Заметка обновлена." if ok else "Заявка не найдена.", ephemeral=True)

    @client.tree.command(name="appeal", guild=client.configured_guild,
                         description="Попросить пересмотреть последний отказ")
    @timed_callback(client, "appeal")
    async def appeal(interaction: discord.Interaction, text: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        reply = interaction.followup.send
        if interaction.guild_id != guild or not 1 <= len(text.strip()) <= 500:
            return await reply("Проверьте сервер и длину обращения (1–500 символов).", ephemeral=True)
        key = await client.db_call(client.store.appeal, guild, interaction.user.id, text.strip())
        if not key:
            return await reply("Нет нового отказа для обжалования.", ephemeral=True)
        try:
            channel = await client.review_channel(interaction.guild)
            await channel.send(f"Обжалование заявки №{key} · /appeals", allowed_mentions=discord.AllowedMentions.none())
        except (ValueError, discord.DiscordException, OSError):
            pass
        await reply("Обращение сохранено для модераторов.", ephemeral=True)

    @client.tree.command(name="appeals", guild=client.configured_guild,
                         description="Показать обращения или закрыть обращение по номеру заявки")
    @timed_callback(client, "appeals")
    async def appeals(interaction: discord.Interaction, close: int = 0):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await allowed(interaction):
            return await interaction.followup.send("Нужна роль модератора.", ephemeral=True)
        if close:
            ok = await client.db_call(client.store.resolve, guild, close, interaction.user.id)
            result = "Обращение закрыто." if ok else "Обращение не найдено."
        else:
            rows = await client.db_call(client.store.appeals, guild)
            result = '\n'.join(f"№{key} · {user} · {text}" for key, user, text in rows)
        await interaction.followup.send(result or "Открытых обращений нет.", ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())
