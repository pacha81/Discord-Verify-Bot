"""Confirmed reversal of a recent decision by its original moderator."""
import json
import logging
import discord

from discord_views import Review

log = logging.getLogger("verify.undo")


def snapshot(member, cfg):
    if not member:
        return None
    ids = sorted(role.id for role in member.roles if not role.is_default())
    if cfg.required not in ids or cfg.verified in ids:
        return None
    return json.dumps([cfg.required, cfg.verified, ids])


def state(member, cfg, saved):
    if not saved or not member:
        return 'changed'
    required, verified, ids = json.loads(saved)
    if (required, verified) != (cfg.required, cfg.verified):
        return 'changed'
    now = {role.id for role in member.roles if not role.is_default()}
    if now == set(ids):
        return 'initial'
    if now == (set(ids)-{required}) | {verified}:
        return 'approved'
    return 'changed'


class UndoButton(discord.ui.View):
    def __init__(self, client):
        super().__init__(timeout=None)
        self.client = client

    @discord.ui.button(label="Отменить решение", custom_id="verify:undo", style=discord.ButtonStyle.secondary)
    async def undo(self, interaction, button):
        worker = self.client.route(interaction)
        if not worker.can_moderate(interaction):
            return await interaction.response.send_message("Нужна роль модератора.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        row = await worker.db_call(worker.store.by_message, worker.cfg.guild, worker.cfg.review, interaction.message.id)
        if not row or row['moderator_id'] != interaction.user.id or not row['original_roles'] or row['status'] not in ('approved','rejected'):
            return await interaction.followup.send("Отмена недоступна. Проверьте автора решения и состояние заявки.")
        await interaction.followup.send(f"Вернуть заявку №{row['id']} на рассмотрение? При отмене одобрения будут восстановлены роли.",
                                        view=Confirm(worker, interaction.message, row), ephemeral=True)


class Confirm(discord.ui.View):
    def __init__(self, worker, message, row):
        super().__init__(timeout=45)
        self.worker, self.message, self.row = worker, message, row

    @discord.ui.button(label="Подтвердить отмену", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        worker, row = self.worker, self.row
        if not worker.can_moderate(interaction) or interaction.user.id != row['moderator_id']:
            return await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        self.stop()
        try:
            result = await reverse(worker, interaction.guild, self.message, row)
        except (discord.DiscordException, OSError, ValueError):
            result = "Discord не подтвердил операцию. Проверьте состояние заявки после сверки."
        await interaction.followup.send(result, ephemeral=True)


async def reverse(worker, guild, message, row):
    cfg = worker.cfg
    if not worker.started or row['id'] in worker.approving:
        return "Операция уже выполняется или бот запускается."
    if (guild.id != cfg.guild or row['guild_id'] != cfg.guild or row['channel_id'] != cfg.review
            or row['message_id'] != message.id):
        return "Сервер или канал изменился."
    await worker.review_channel(guild)
    moderator = await worker.member(guild, row['moderator_id'])
    if not moderator or not moderator.get_role(cfg.moderator):
        return "Права модератора изменились."
    member = await worker.member(guild, row['user_id'])
    approved = row['status'] == 'approved'
    if state(member, cfg, row['original_roles']) != ('approved' if approved else 'initial'):
        return "Роли изменились. Автоматическая отмена остановлена."
    if approved:
        required, verified = guild.get_role(cfg.required), guild.get_role(cfg.verified)
        if (not required or not verified or required.managed or verified.managed or
                not guild.me.guild_permissions.manage_roles or
                guild.me.top_role <= max(required, verified, member.top_role) or
                any(getattr(required.permissions, p) for p in ('administrator','manage_roles','manage_guild',
                    'manage_channels','ban_members','kick_members'))):
            return "Небезопасная замена ролей. Проверьте иерархию и права."
    if not await worker.db_call(worker.store.reserve_undo, row):
        return "Отмена недоступна. Срок составляет 15 минут, новых заявок быть не должно."
    worker.approving.add(row['id'])
    try:
        if approved:
            roles = [r for r in member.roles if not r.is_default() and r.id != cfg.verified]
            await member.edit(roles=[*roles, required], reason=f"Отмена решения №{row['id']}")
        await complete(worker, member, message, row)
        return "Заявка возвращена на проверку."
    finally:
        worker.approving.discard(row['id'])


async def complete(worker, member, message, row):
    await message.edit(content=f"Заявка №{row['id']}\nУчастник: <@{row['user_id']}>\nПовторное рассмотрение",
                       view=Review(worker), allowed_mentions=discord.AllowedMentions.none())
    if await worker.db_call(worker.store.end_undo, row['id'], True):
        log.info("Решение №%s отменено модератором %s", row['id'], row['moderator_id'])
        await worker.dm(member, "Решение отменено. Заявка снова на рассмотрении.")


async def recover(worker, guild, member, row):
    status = state(member, worker.cfg, row['original_roles'])
    if status == 'initial':
        channel = await worker.review_channel(guild)
        try:
            message = await channel.fetch_message(row['message_id'])
        except discord.NotFound:
            await worker.db_call(worker.store.change, row["id"], "approving", "cancelled")
            log.warning("Карточка №%s удалена при отмене.", row["id"])
            await worker.dm(member, "Карточка удалена. Повторите /verify.")
            return
        await complete(worker, member, message, row)
    else:
        await worker.db_call(worker.store.end_undo, row['id'], False)
        log.warning("Отмена №%s не подтверждена. Проверьте роли.", row['id'])
