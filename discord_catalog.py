"""Short-lived, authenticated requests between the local panel and the Discord client."""
import asyncio
import json
import secrets
import threading
import time

import discord
import vault
from server_config import Settings

ROLES = ('REQUIRED_ROLE_ID', 'VERIFIED_ROLE_ID', 'MODERATOR_ROLE_ID')
ROUTING = (*ROLES, 'MODERATION_CHANNEL_ID', 'MAIN_VOICE_CHANNEL_ID',
           'WAITING_VOICE_CHANNEL_ID', 'REMINDER_VOICE_CHANNEL_ID', 'VERIFY_MODE')
_lock = threading.Lock()


def options(guild):
    def entry(obj):
        return [str(obj.id), obj.name]
    return {
        'server': guild.name,
        'roles': [entry(r) for r in reversed(guild.roles) if not r.is_default() and not r.managed],
        'voice': [entry(c) for c in guild.voice_channels],
        'text': [entry(c) for c in guild.text_channels if c.type == discord.ChannelType.text],
    }


async def validate(worker, guild, values):
    cfg = Settings.load(dict(values, GUILD_ID=str(guild.id)))
    me = guild.me
    if not me or not me.guild_permissions.manage_roles:
        raise ValueError('Боту нужно право управления ролями.')
    for rid in (cfg.required, cfg.verified, cfg.moderator):
        role = guild.get_role(rid)
        if role is None or role.managed or role.is_default():
            raise ValueError('Выберите существующие роли этого сервера без управляемых ролей.')
        if rid != cfg.moderator:
            if not me.top_role > role:
                raise ValueError('Переместите роль бота выше обеих ролей участников.')
            rights = role.permissions
            if any((rights.administrator, rights.manage_roles, rights.manage_guild,
                    rights.manage_channels, rights.ban_members, rights.kick_members)):
                raise ValueError('Для участников нельзя выбрать роль с административными правами.')
    for channel_id in (cfg.main, cfg.waiting, cfg.reminder):
        if not channel_id:
            continue
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.VoiceChannel):
            raise ValueError('Один из голосовых каналов удалён или имеет неверный тип.')
        permissions = channel.permissions_for(me)
        if not permissions.view_channel:
            raise ValueError('Бот не видит выбранный голосовой канал.')
        if cfg.waiting and channel_id in (cfg.main, cfg.waiting) and not (
                permissions.connect and permissions.move_members):
            raise ValueError('Проверьте права подключения и перемещения в обоих каналах.')
    review = await worker.review_channel(guild, cfg)
    if not review.permissions_for(guild.get_role(cfg.moderator)).view_channel:
        raise ValueError('Роль модератора не видит канал проверки.')
    return {'ok': True}


def request(root, guild, values=None):
    if not guild or not guild.isascii() or not guild.isdigit():
        raise ValueError('Проверьте ID сервера.')
    key = vault.master(root)
    if not key:
        raise ValueError('Ключ панели недоступен.')
    data = root / 'data'
    path = data / 'catalog.request'
    answer = data / 'catalog.reply'
    nonce = secrets.token_hex(16)
    payload = dict(nonce=nonce, guild=guild, created=time.time(), values=values)
    with _lock:
        vault.atomic(path, vault.seal(key, 'catalog-request', json.dumps(payload)).encode())
        try:
            deadline = time.monotonic() + 9
            while time.monotonic() < deadline:
                if answer.exists():
                    result = json.loads(vault.unseal(key, 'catalog-reply', answer.read_text('ascii')))
                    if result['nonce'] == nonce:
                        if 'error' in result:
                            raise ValueError(result['error'])
                        return result['data']
                time.sleep(.1)
            raise ValueError('Бот не ответил. Проверьте подключение и повторите.')
        finally:
            path.unlink(missing_ok=True)
            answer.unlink(missing_ok=True)


async def serve(client, data):
    path = data / 'catalog.request'
    if not path.is_file():
        return
    key = client.store.key
    payload = json.loads(vault.unseal(key, 'catalog-request', path.read_text('ascii')))
    path.unlink(missing_ok=True)
    if abs(time.time()-payload['created']) > 10:
        return
    response = {'nonce': payload['nonce']}
    try:
        gid = int(payload['guild'])
        worker = client.servers.get(gid)
        guild = client.get_guild(gid)
        if not client.is_ready() or not worker or not guild or guild.unavailable:
            raise ValueError('Бот не подключён к этому серверу.')
        values = payload['values']
        if values and any(values[k] != str(old) for k, old in zip(
                (*ROLES, 'MODERATION_CHANNEL_ID'),
                (worker.cfg.required, worker.cfg.verified, worker.cfg.moderator, worker.cfg.review))):
            if await worker.db_call(worker.store.has_active_requests, gid):
                raise ValueError('Завершите активные заявки перед сменой ролей или канала проверки.')
        response['data'] = options(guild) if values is None else await asyncio.wait_for(
            validate(worker, guild, values), 6)
    except ValueError as exc:
        response['error'] = str(exc)
    except (discord.DiscordException, OSError, asyncio.TimeoutError):
        response['error'] = 'Не удалось проверить канал модерации в Discord.'
    sealed = vault.seal(key, 'catalog-reply', json.dumps(response))
    await asyncio.to_thread(vault.atomic, data / 'catalog.reply', sealed.encode())
