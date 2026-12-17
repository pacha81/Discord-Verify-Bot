"""Per-server eligibility and bounded, process-local burst limits."""
from collections import OrderedDict, deque
import time

import discord
from performance import timed_callback


class BurstLimit:
    def __init__(self, count, window, capacity=4096):
        self.count, self.window, self.capacity = count, window, capacity
        self.users = OrderedDict()

    def allow(self, user):
        now = time.monotonic()
        if user not in self.users and len(self.users) >= self.capacity:
            first = next(iter(self.users.values()))
            if first[-1] > now - self.window:
                return False
            self.users.popitem(last=False)
        entries = self.users.setdefault(user, deque())
        while entries and entries[0] <= now - self.window:
            entries.popleft()
        if len(entries) >= self.count:
            return False
        entries.append(now)
        self.users.move_to_end(user)
        return True


def eligibility(member, account_days, server_minutes):
    now = discord.utils.utcnow()
    if account_days and (now-member.created_at).total_seconds() < account_days*86400:
        return f"Возраст аккаунта должен быть не менее {account_days} дн."
    if server_minutes and (not member.joined_at or (now-member.joined_at).total_seconds() < server_minutes*60):
        return f"Нужно провести на сервере не менее {server_minutes} мин."
    return None


def register(client):
    @client.tree.command(name="verify_block", guild=client.configured_guild,
                         description="Ограничить подачу заявок. Укажите 0 минут для снятия запрета")
    @discord.app_commands.default_permissions(manage_guild=True)
    @timed_callback(client, "verify_block")
    async def block(interaction: discord.Interaction, member: discord.Member,
                    minutes: discord.app_commands.Range[int, 0, 525600], reason: str):
        if interaction.guild_id != client.cfg.guild or not interaction.permissions.manage_guild:
            return await interaction.response.send_message("Нужно право управления сервером.", ephemeral=True)
        if not 1 <= len(reason.strip()) <= 250:
            return await interaction.response.send_message("Причина должна содержать от 1 до 250 символов.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await client.db_call(client.store.set_block, client.cfg.guild, member.id,
                             minutes, reason.strip(), interaction.user.id)
        await interaction.followup.send("Запрет сохранён." if minutes else "Запрет снят.", ephemeral=True)
