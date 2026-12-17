from pathlib import Path
import discord

LABELS = dict(awaiting='Ждём запись', sending='Передаём запись', pending='На проверке',
              approving='Проверяем роли', approved='Одобрено', rejected='Отклонено', cancelled='Отменено')
VERSION = Path(__file__).with_name('VERSION').read_text().strip()


def register(client):
    for name, desc in {
        'status':'Статус моей заявки', 'cancel':'Отменить мою заявку', 'queue':'Очередь модерации',
        'stats':'Статистика заявок', 'history':'Недавние решения', 'health':'Состояние бота',
        'help':'Как пройти проверку', 'version':'Версия бота'
    }.items():
        client.tree.command(name=name, description=desc, guild=client.configured_guild)(callback(client,name))


def callback(client, name):
    async def execute(interaction: discord.Interaction):
        await client.performance.timed(name, respond(interaction))

    async def respond(interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await answer(client, interaction, name)
        await interaction.followup.send(result, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    return execute


async def answer(client, it, name):
    guild = client.cfg.guild
    if it.guild_id != guild:
        return "Команда недоступна на этом сервере."
    if name == 'version':
        return f"Discord Verify Bot • v{VERSION}"
    if name == 'help':
        return client.option('HELP_TEXT') or '/verify — заявка. Отправьте голосовую запись в ЛС. /status — статус. /cancel — отмена. /appeal — обжаловать отказ.'
    if name == 'health':
        if not it.permissions.manage_guild:
            return 'Нужно право управления сервером.'
        return f"Готовность {client.started} • Gateway {client.latency*1000:.0f} мс • Загрузки {len(client.uploading)}"
    if name in ('status','cancel'):
        row = await client.db_call(client.store.active,guild,it.user.id)
        if not row:
            return 'Активной заявки нет.'
        if name == 'status':
            return f"№{row['id']} • {LABELS[row['status']]} • <t:{row['changed_at']}:R>"
        if row['status'] not in ('awaiting','pending'):
            return 'Операция уже выполняется.'
        if not await client.db_call(client.store.cancel, row):
            return 'Статус изменился. Проверьте /status.'
        if row['message_id'] is None:
            return 'Заявка отменена.'
        if await client.remove_cancelled_card(row):
            return 'Заявка отменена. Карточка удалена из канала модерации.'
        return 'Заявка отменена. Карточку пока не удалось удалить. Бот повторит попытку.'
    member = await client.member(it.guild,it.user.id)
    if not member or not member.get_role(client.cfg.moderator):
        return 'Нужна роль модератора.'
    return await client.db_call(client.store.report,guild,name)


# Commands outside this list are private by default, including future commands.
PUBLIC_COMMANDS = frozenset({'appeal', 'cancel', 'help', 'status', 'verify'})


def apply_access(client):
    async def is_moderator(interaction):
        return (interaction.guild_id == client.cfg.guild
                and isinstance(interaction.user, discord.Member)
                and interaction.user.get_role(client.cfg.moderator) is not None)

    for command in client.tree.get_commands(guild=client.configured_guild):
        if command.name not in PUBLIC_COMMANDS:
            # Discord uses this for the picker. Role overrides cannot bypass the check.
            command.default_permissions = discord.Permissions.none()
            command.add_check(is_moderator)
