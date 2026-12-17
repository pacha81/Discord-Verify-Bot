"""Persistent verification buttons and refusal dialog."""
import discord


class Rejection(discord.ui.Modal, title="Отклонить заявку"):
    reason = discord.ui.TextInput(
        label="Причина для участника", required=False, max_length=500,
        style=discord.TextStyle.paragraph,
    )

    def __init__(self, bot, message):
        super().__init__(timeout=300)
        self.bot = bot
        self.message = message
        self.reason.placeholder = (bot.option('REJECTION_HINT') or 'Например, запись слишком тихая')[:100]

    async def on_submit(self, interaction):
        await self.bot.route(interaction).decide(interaction, self.message, self.reason.value.strip())

    async def on_error(self, interaction, error):
        await self.bot.interaction_error(interaction, error)


class Review(discord.ui.View):
    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="Одобрить", style=discord.ButtonStyle.success, custom_id="verify:approve"
    )
    async def approve(self, interaction, button):
        await self.bot.route(interaction).decide(interaction, interaction.message)

    @discord.ui.button(
        label="Отклонить", style=discord.ButtonStyle.danger, custom_id="verify:reject"
    )
    async def reject(self, interaction, button):
        if self.bot.route(interaction).can_moderate(interaction):
            await interaction.response.send_modal(Rejection(self.bot.route(interaction), interaction.message))
        else:
            await interaction.response.send_message("Нужна роль модератора.", ephemeral=True)

    @discord.ui.button(label="Взять на 15 минут", custom_id="verify:claim")
    async def claim(self, interaction, button):
        await self.bot.route(interaction).decide(interaction, interaction.message, action="claim")

    @discord.ui.button(label="Повторить запись", custom_id="verify:retry")
    async def retry(self, interaction, button):
        await self.bot.route(interaction).decide(interaction, interaction.message, action="retry")

    async def on_error(self, interaction, error, item):
        await self.bot.interaction_error(interaction, error)


class VerifyEntry(discord.ui.View):
    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(label="Пройти проверку", style=discord.ButtonStyle.primary,
                       custom_id="verify:begin")
    async def begin(self, interaction, button):
        await self.bot.route(interaction).verify(interaction)

    async def on_error(self, interaction, error, item):
        await self.bot.interaction_error(interaction, error)
