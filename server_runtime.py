import undo
"""Request lifecycle for one Discord server. Shared client resources stay in bot.py."""
import asyncio
import io
import logging
import time

import discord
from discord import app_commands

import admission
import commands
import moderation
from discord_views import Review, VerifyEntry
from performance import timed_command

log = logging.getLogger("verify")
DM_SETTINGS = (
    "Откройте меню сервера → «Настройки конфиденциальности» и разрешите "
    "личные сообщения от участников сервера. Затем повторите /verify."
)


class ServerRuntime:
    def option(self, name):
        return self.options.get(name)

    def route(self, interaction):
        return self.servers[interaction.guild_id]

    def configure(self, cfg, options):
        self.cfg = cfg
        self.options = options
        self.configured_guild = discord.Object(id=cfg.guild)
        self.tree.command(
            name="verify", description="Подать заявку на доступ к голосовому каналу",
            guild=self.configured_guild,
        )(self.verify)
        self.tree.command(
            name="verify_panel", description="Разместить кнопку проверки в этом канале",
            guild=self.configured_guild,
        )(self.publish_entry)
        commands.register(self)
        admission.register(self)
        moderation.register(self)
        commands.apply_access(self)
        self.min_account = max(0, int(self.option("MIN_ACCOUNT_DAYS") or 0))
        self.min_server = max(0, int(self.option("MIN_SERVER_MINUTES") or 0))
        self.attempts = admission.BurstLimit(5, 300)
        self.recovery_lock = asyncio.Lock()
        self.cleaning_cards = set()
        self.uploading: set[int] = set()
        self.upload_slots = asyncio.Semaphore(max(1, min(5, int(self.option("UPLOAD_LIMIT") or 3))))
        self.started = False
        self.verifying = {}
        self.approving = set()
        self.history_cursor = {}
        self.queue_limit = max(1, int(self.option("QUEUE_LIMIT") or 20))
        self.wait_minutes = max(0, int(self.option("AWAIT_MINUTES") or 1440))
        self.retention = max(0, int(self.option("HISTORY_DAYS") or 0))

    async def db_call(self, method, *args, **kwargs):
        return await self.performance.timed("db", self.store.run(method, *args, **kwargs))

    async def mark_cancelled_card(self, row):
        key = row['id']
        if (row['guild_id'] != self.cfg.guild or row['channel_id'] != self.cfg.review
                or not row['message_id'] or key in self.cleaning_cards):
            return False
        guild = self.get_guild(self.cfg.guild)
        if not guild or guild.unavailable:
            return False
        self.cleaning_cards.add(key)
        missing = False
        try:
            channel = guild.get_channel(self.cfg.review) or await guild.fetch_channel(self.cfg.review)
            message = await channel.fetch_message(row['message_id'])
            marker = f"Заявка №{key}\nУчастник: <@{row['user_id']}>"
            if (message.author.id != self.user.id or message.id != row['message_id']
                    or not message.content.startswith(marker)):
                log.warning("Карточка №%s не соответствует отменённой заявке.", key)
                return False
            await message.edit(
                embed=discord.Embed(title="Отменена пользователем", colour=discord.Colour.dark_grey()),
                attachments=[], view=None, allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.NotFound as error:
            if error.code != 10008:  # Unknown Message is already gone.
                return False
            missing = True
        except (discord.DiscordException, OSError, asyncio.TimeoutError) as error:
            log.warning("Обновление карточки №%s отложено (%s).", key, type(error).__name__)
            return False
        finally:
            self.cleaning_cards.discard(key)
        await self.db_call(self.store.finish_card_update, key, row['message_id'], missing)
        return True

    async def remove_old_audio(self, hours):
        rows = await self.db_call(self.store.expired_audio, self.cfg.guild, self.cfg.review, hours)
        if not rows:
            return
        channel = await self.review_channel(self.get_guild(self.cfg.guild))
        for row in rows:
            try:
                msg = await channel.fetch_message(row["message_id"])
                if msg.author.id != self.user.id or not msg.content.startswith(f"Заявка №{row['id']}\n"):
                    continue
                if msg.attachments:
                    await msg.edit(attachments=[])
            except discord.NotFound:
                pass
            except discord.HTTPException:
                continue
            await self.db_call(self.store.audio_removed, row['id'])

    async def reconcile(self):
        async with self.recovery_lock:
            guild = self.get_guild(self.cfg.guild)
            if guild is None or guild.unavailable:
                log.error("Сервер %s недоступен.", self.cfg.guild)
                return
            for row in await self.db_call(self.store.cancelled_cards, self.cfg.guild, self.cfg.review):
                await self.mark_cancelled_card(row)
            await self.db_call(self.store.maintain, self.cfg.guild, self.wait_minutes, self.retention)
            now = time.monotonic()
            self.verifying = {k:v for k,v in self.verifying.items() if v>now}
            for row in await self.db_call(self.store.interrupted, self.cfg.guild, "sending"):
                if row["id"] in self.uploading:
                    continue
                await self.recover_upload(guild, row)
            for row in await self.db_call(self.store.interrupted, self.cfg.guild, "approving"):
                if row["id"] in self.approving:
                    continue
                try:
                    member = await self.member(guild, row["user_id"])
                except (discord.HTTPException, OSError, asyncio.TimeoutError):
                    log.warning("Не удалось восстановить решение по заявке №%s.", row["id"])
                    continue
                if row['undo_from']:
                    try:
                        await undo.recover(self, guild, member, row)
                    except (discord.DiscordException, OSError, ValueError):
                        log.warning("Сверка отмены №%s отложена.", row["id"])
                    continue
                if member and member.get_role(self.cfg.verified) and not member.get_role(self.cfg.required):
                    if await self.db_call(self.store.change, row["id"], "approving", "approved",
                                          moderator_id=row["moderator_id"]):
                        await self.approval_notice(member)
                else:
                    await self.db_call(self.store.change, row["id"], "approving", "pending")
            if self.started:
                return
            self.started = True
            log.info("Бот подключён. Команда /verify зарегистрирована.")

    async def recover_upload(self, guild, row):
        marker = f"Заявка №{row['id']}\n"
        try:
            channel = await guild.fetch_channel(row["channel_id"])
            if channel.type != discord.ChannelType.text:
                raise ValueError("Канал заявки больше не является текстовым.")
            if guild.me is None or not channel.permissions_for(guild.me).read_message_history:
                raise ValueError("Нет доступа к истории канала.")
            after = discord.Object(id=discord.utils.time_snowflake(
                discord.utils.snowflake_time(row["source_message_id"])
            ))
            after = self.history_cursor.get(row["id"], after)
            batch = 0
            async for message in channel.history(after=after, oldest_first=True, limit=200):
                batch += 1
                if message.author.id == self.user.id and message.content.startswith(marker):
                    self.history_cursor.pop(row["id"], None)
                    await self.db_call(self.store.change, row["id"], "sending", "pending", message_id=message.id)
                    return
            if batch == 200:
                self.history_cursor[row["id"]] = discord.Object(id=message.id)
                return
        except discord.NotFound:
            pass
        except (discord.HTTPException, discord.InvalidData, ValueError, OSError, asyncio.TimeoutError):
            log.warning("Не удалось восстановить публикацию заявки №%s.", row["id"])
            return
        self.history_cursor.pop(row["id"], None)
        await self.db_call(self.store.change, row["id"], "sending", "awaiting")

    @staticmethod
    async def member(guild, user_id):
        try:
            return await guild.fetch_member(user_id)
        except discord.NotFound:
            return None

    async def review_channel(self, guild, cfg=None):
        cfg = cfg or self.cfg
        channel = await guild.fetch_channel(cfg.review)
        if channel.type != discord.ChannelType.text or guild.me is None:
            raise ValueError("Проверьте ID текстового канала модерации.")
        permitted = {cfg.moderator, self.user.id}
        permitted.update(role.id for role in guild.me.roles
                         if role.tags and role.tags.bot_id == self.user.id)
        if channel.overwrites_for(guild.default_role).view_channel is not False:
            raise ValueError("Запретите @everyone просмотр канала модерации.")
        if any(overwrite.view_channel is True and target.id not in permitted
               for target, overwrite in channel.overwrites.items()):
            raise ValueError("Уберите лишние разрешения на просмотр канала модерации.")
        permissions = channel.permissions_for(guild.me)
        if not (permissions.view_channel and permissions.send_messages
                and permissions.attach_files and permissions.read_message_history):
            raise ValueError("Боту не хватает прав в канале модерации.")
        return channel

    async def dm(self, user, text, *, scoped=True):
        if scoped and len(self.servers) > 1:
            text = f"[{self.cfg.guild}] {text}"
        try:
            await user.send(text)
        except discord.HTTPException as error:
            log.warning("Личное сообщение участнику %s не доставлено (HTTP %s).",
                        user.id, error.status)
            return False
        return True

    async def handle_voice(self, member, before, after):
        channel = after.channel
        if (member.bot or member.guild.id != self.cfg.guild or channel is None
                or before.channel == channel or not isinstance(channel, discord.VoiceChannel)):
            return
        target = self.cfg.reminder or self.cfg.waiting
        if target is not None and channel.id not in (target, self.cfg.main):
            return
        if not member.get_role(self.cfg.required) or member.get_role(self.cfg.verified):
            return
        active = await self.db_call(self.store.active, member.guild.id, member.id)
        if active and active["status"] != "awaiting":
            return
        if channel.id == self.cfg.main:
            notice = ("Сейчас в этом канале вам доступен режим рации. "
                      "Чтобы включить активацию по голосу, пройдите проверку.")
        else:
            notice = f"Чтобы пройти проверку на сервере «{member.guild.name}», подайте заявку."
        notice += " Введите /verify в текстовом канале сервера и следуйте инструкции."
        if await self.dm(member, notice):
            return
        try:
            await channel.send(
                f"{member.mention} {notice}",
                allowed_mentions=discord.AllowedMentions(users=[member]),
                delete_after=60,
            )
        except discord.HTTPException as error:
            log.warning("Напоминание в канале %s не доставлено (HTTP %s).", channel.id, error.status)

    @app_commands.default_permissions(manage_guild=True)
    @timed_command("publish_entry")
    async def publish_entry(self, interaction: discord.Interaction):
        if interaction.guild_id != self.cfg.guild or not interaction.permissions.manage_guild:
            await interaction.response.send_message("Нужно право «Управлять сервером».", ephemeral=True)
            return
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or channel.id == self.cfg.review:
            await interaction.response.send_message(
                "Выберите текстовый канал для участников, отдельный от канала модерации.",
                ephemeral=True,
            )
            return
        await self.performance.timed("ack", interaction.response.defer(ephemeral=True, thinking=True))
        try:
            await channel.send(
                "**Проверка для голосового канала**\n"
                "Нажмите кнопку, чтобы подать заявку. Бот пришлёт инструкцию в личные сообщения.",
                view=VerifyEntry(self),
            )
        except discord.Forbidden:
            await interaction.followup.send("Разрешите боту просмотр канала и отправку сообщений.")
            return
        await interaction.followup.send("Кнопка опубликована. Сообщение можно закрепить.")

    @timed_command("verify")
    async def verify(self, interaction: discord.Interaction):
        if len(self.servers) > 1 and interaction.guild_id != self.cfg.guild:
            return await interaction.response.send_message("Проверьте сервер.", ephemeral=True)
        now = time.monotonic()
        if self.verifying.get(interaction.user.id, 0) > now:
            await interaction.response.send_message("Подождите 10 секунд перед повтором.", ephemeral=True)
            return
        if not self.attempts.allow(interaction.user.id):
            return await interaction.response.send_message("Слишком много попыток. Повторите через 5 минут.", ephemeral=True)
        self.verifying[interaction.user.id] = now + 10
        ack = self.performance.timed("ack", interaction.response.defer(ephemeral=True, thinking=True))
        if not self.started or interaction.guild is None:
            await ack
            await interaction.followup.send("Бот запускается. Повторите /verify чуть позже.")
            return
        # Wait for acknowledgement even if the read fails, so error replies use the right channel.
        confirmation, member = await asyncio.gather(
            ack, self.member(interaction.guild, interaction.user.id), return_exceptions=True
        )
        for result in (confirmation, member):
            if isinstance(result, BaseException):
                raise result
        if member and member.get_role(self.cfg.verified):
            await interaction.followup.send(f"Доступ уже выдан. Канал: <#{self.cfg.main}>.")
            return
        if member is None or not member.get_role(self.cfg.required):
            await interaction.followup.send("Подать заявку пока нельзя. У вас нет нужной роли.")
            return
        warning = admission.eligibility(member, self.min_account, self.min_server)
        if warning:
            return await interaction.followup.send(warning)
        delay = int(self.option("REAPPLY_SECONDS") or 0)
        if delay > 0 and await self.db_call(self.store.recently_rejected, self.cfg.guild, member.id, delay):
            return await interaction.followup.send(f"Повторная подача доступна через {delay} секунд после отказа.")
        row = await self.db_call(self.store.start, self.cfg.guild, member.id)
        if row is None:
            expires = await self.db_call(self.store.blocked_until, self.cfg.guild, member.id)
            return await interaction.followup.send(f"Подача ограничена до <t:{expires}:f>." if expires else "Повторите /verify.")
        if row["status"] != "awaiting":
            await interaction.followup.send("У вас уже есть активная заявка.")
            return
        instructions = (
            f"Отправьте сюда встроенное голосовое сообщение Discord для сервера "
            f"«{interaction.guild.name}». Нажмите кнопку микрофона в этом чате. "
            "Запись будет доступна сотрудникам с доступом к закрытому каналу модерации."
        )
        if self.cfg.waiting is not None:
            waiting_url = f"https://discord.com/channels/{self.cfg.guild}/{self.cfg.waiting}"
            instructions += f" До решения можно зайти в комнату ожидания: {waiting_url}"
        try:
            if len(self.servers) > 1:
                instructions += f" Сервер {self.cfg.guild}. Ответьте голосовой записью именно на это сообщение через «Ответить»."
            sent = await member.send(instructions)
            if len(self.servers) > 1:
                await self.db_call(self.store.bind_prompt, row["id"], self.cfg.guild, member.id, sent.id)
        except discord.Forbidden:
            await interaction.followup.send(f"Не удалось написать вам в личку. {DM_SETTINGS}")
        except discord.HTTPException:
            await interaction.followup.send("Discord не доставил сообщение. Повторите /verify позже.")
        else:
            await interaction.followup.send("Инструкция отправлена вам в личные сообщения.")

    async def handle_dm(self, message, target_id=None):
        if not self.started or not isinstance(message.channel, discord.DMChannel) or message.author.bot:
            return
        row = await self.db_call(self.store.active, self.cfg.guild, message.author.id)
        if row is None or row["status"] != "awaiting" or (target_id is not None and row["id"] != target_id):
            return
        if not (message.flags.voice and len(message.attachments) == 1
                and message.attachments[0].is_voice_message()):
            await self.dm(message.author, "Отправьте запись через кнопку микрофона Discord в этом чате.")
            return
        guild = self.get_guild(self.cfg.guild)
        if guild is None or guild.unavailable:
            await self.dm(message.author, "Сервер временно недоступен. Отправьте запись позже.")
            return
        # Reserve before waiting so duplicates cannot fill the upload queue.
        request_id = row["id"]
        if request_id in self.uploading:
            return
        if len(self.uploading) >= self.queue_limit:
            await self.dm(message.author, "Очередь заполнена. Повторите отправку через минуту.")
            return
        self.uploading.add(request_id)
        try:
            async with self.upload_slots, self.shared_uploads:
                await self.upload_recording(message, guild, row)
        finally:
            self.uploading.discard(request_id)

    async def upload_checks(self, guild, user_id):
        channel, member = await asyncio.gather(
            self.review_channel(guild), self.member(guild, user_id), return_exceptions=True
        )
        for result in (channel, member):
            if isinstance(result, BaseException):
                raise result
        return channel, member

    @timed_command("upload")
    async def upload_recording(self, message, guild, row):
        attachment = message.attachments[0]
        request_id = row["id"]
        if attachment.size > min(guild.filesize_limit, 25 * 1024 * 1024):
            await self.dm(message.author, "Запись слишком большая. Отправьте более короткую.")
            return
        try:
            channel, member = await self.upload_checks(guild, message.author.id)
            if member is None or not member.get_role(self.cfg.required):
                if await self.db_call(self.store.change, request_id, "awaiting", "cancelled"):
                    await self.dm(message.author, "Нужная роль недоступна. Когда её вернут, повторите /verify.")
                return
        except (discord.HTTPException, discord.InvalidData, ValueError, OSError, asyncio.TimeoutError) as error:
            log.warning("Заявка №%s не отправлена: %s", request_id, error)
            await self.dm(message.author, "Проверка временно недоступна. Отправьте запись позже.")
            return
        if not await self.db_call(self.store.change, request_id, "awaiting", "sending",
                                 source_message_id=message.id, channel_id=channel.id):
            return
        publication_attempted = False
        try:
            with io.BytesIO(await attachment.read()) as audio:
                # Звуковое вложение публикуется только в проверенном канале.
                channel, member = await self.upload_checks(guild, message.author.id)
                if member is None or not member.get_role(self.cfg.required):
                    await self.db_call(self.store.change, request_id, "sending", "cancelled")
                    await self.dm(message.author, "Нужная роль недоступна. Когда её вернут, повторите /verify.")
                    return
                publication_attempted = True
                posted = await channel.send(
                    f"Заявка №{request_id}\nУчастник: <@{message.author.id}>\n"
                    f"ID: `{message.author.id}`\n"
                    f"Отправлено: {discord.utils.format_dt(message.created_at, 'F')}",
                    embed=discord.Embed(title=self.option("REVIEW_TITLE") or "Проверка записи",
                                        colour=discord.Colour.blurple(), timestamp=message.created_at),
                    file=discord.File(audio, filename="voice-message.ogg"),
                    view=Review(self), nonce=message.id,
                )
        except (discord.HTTPException, discord.InvalidData, ValueError, OSError, asyncio.TimeoutError) as error:
            log.warning("Ошибка публикации заявки №%s (%s).", request_id, type(error).__name__)
            if publication_attempted:
                interrupted = await self.db_call(self.store.interrupted_row, request_id)
                await self.recover_upload(guild, interrupted)
            else:
                await self.db_call(self.store.change, request_id, "sending", "awaiting")
            current = await self.db_call(self.store.active, self.cfg.guild, message.author.id)
            if current is None or current["status"] == "awaiting":
                await self.dm(message.author, "Запись не передана. Отправьте её ещё раз позже.")
            elif current["status"] == "sending":
                await self.dm(message.author, "Отправка не подтверждена. Обратитесь к модератору.")
            else:
                await self.dm(message.author, "Запись передана модераторам.")
            return
        await self.db_call(self.store.change, request_id, "sending", "pending", message_id=posted.id)
        await self.dm(message.author, "Запись передана модераторам. Дождитесь решения.")

    def can_moderate(self, interaction):
        return (
            interaction.guild_id == self.cfg.guild
            and interaction.channel_id == self.cfg.review
            and isinstance(interaction.user, discord.Member)
            and interaction.user.get_role(self.cfg.moderator) is not None
        )

    @timed_command("decide")
    async def decide(self, interaction, message, rejection=None, *, action=None):
        if not self.can_moderate(interaction):
            await interaction.response.send_message("Нужна роль модератора.", ephemeral=True)
            return
        await self.performance.timed("ack", interaction.response.defer(ephemeral=True, thinking=True))
        reply = interaction.followup.send
        if not self.started:
            await reply("Бот запускается. Повторите действие чуть позже.")
            return
        guild = interaction.guild
        moderator = await self.member(guild, interaction.user.id)
        if moderator is None or not moderator.get_role(self.cfg.moderator):
            await reply("Нужна роль модератора.")
            return
        row = await self.db_call(self.store.by_message, guild.id, interaction.channel_id, message.id)
        if row is None:
            await reply("Публикация заявки ещё не подтверждена. Повторите действие чуть позже.")
            return
        if row["status"] == "cancelled":
            await reply("Участник отменил заявку.")
            await self.mark_cancelled_card(row)
            return
        if row["status"] != "pending":
            await reply("Заявка уже обработана или обрабатывается.")
            return
        request_id = row["id"]

        if action == "claim":
            ok = await self.db_call(self.store.claim, request_id, moderator.id)
            return await reply("Заявка закреплена за вами на 15 минут." if ok else "Заявка уже занята.")
        if action == "retry":
            if not await self.db_call(self.store.change, request_id, "pending", "awaiting", moderator_id=moderator.id):
                return await reply("Заявка занята или обработана.")
            recipient = await self.member(guild, row["user_id"])
            notice = f"Модератор сервера «{guild.name}» просит повторить запись."
            notice += " Повторите /verify и ответьте на новую инструкцию." if len(self.servers) > 1 else " Отправьте запись сюда."
            delivered = bool(recipient) and await self.dm(recipient, notice)
            return await self.finish_review(message, reply, "возвращена для повторной записи", delivered)
        if rejection is not None:
            recipient = await self.member(guild, row["user_id"])
            saved = undo.snapshot(recipient, self.cfg)
            if not await self.db_call(self.store.change, request_id, "pending", "rejected",
                                     moderator_id=moderator.id, reason=rejection, original_roles=saved):
                await reply("Заявка уже обработана или обрабатывается.")
                return
            notice = self.option("REJECT_TEXT") or "Ваша заявка отклонена."
            if len(self.servers) > 1:
                notice = f"«{guild.name}» • " + notice
            if rejection:
                notice += f"\nПричина: {rejection}"
            notice += "\nДля новой заявки используйте /verify. Для пересмотра отказа — /appeal."
            try:
                recipient = recipient or await self.fetch_user(row["user_id"])
            except discord.HTTPException:
                delivered = False
                log.warning("Не удалось получить пользователя %s для уведомления.", row["user_id"])
            else:
                delivered = await self.dm(recipient, notice)
            await self.finish_review(message, reply, "отклонена", delivered, reversible=bool(saved))
            return

        if request_id in self.approving:
            return await reply("Заявка обрабатывается.")
        self.approving.add(request_id)
        try:
            await self.approve_request(row, moderator, guild, message, reply)
        finally:
            self.approving.discard(request_id)

    async def approve_request(self, row, moderator, guild, message, reply):
        request_id = row["id"]
        if not await self.db_call(self.store.change, request_id, "pending", "approving", moderator_id=moderator.id):
            await reply("Заявка уже обработана или обрабатывается.")
            return
        saved = None
        try:
            member = await self.member(guild, row["user_id"])
            if member is None or not member.get_role(self.cfg.required):
                await self.db_call(self.store.change, request_id, "approving", "pending")
                await reply("У участника сейчас нет исходной роли или он покинул сервер. "
                            "Заявку можно отклонить либо повторить одобрение после восстановления роли.")
                return
            role = guild.get_role(self.cfg.verified)
            required = member.get_role(self.cfg.required)
            bot_member = guild.me
            if (role is None or role.managed or bot_member is None
                    or not bot_member.guild_permissions.manage_roles
                    or required.managed or bot_member.top_role <= max(role, required)):
                await self.db_call(self.store.change, request_id, "approving", "pending")
                await reply("Проверьте право «Управлять ролями» и положение роли бота. "
                            "Заявка доступна для повторной обработки.")
                return
            roles = [r for r in member.roles if not r.is_default() and r != required and r != role]
            saved = undo.snapshot(member, self.cfg)
            await member.edit(roles=[*roles, role], reason=f"Одобрена заявка №{request_id}")
        except (discord.HTTPException, OSError, asyncio.TimeoutError) as error:
            log.warning("Ошибка выдачи роли по заявке №%s (%s).", request_id, type(error).__name__)
            try:
                member = await self.member(guild, row["user_id"])
            except (discord.HTTPException, OSError, asyncio.TimeoutError):
                await reply("Статус ролей неизвестен. Бот повторит сверку автоматически.")
                return
            if not member or not member.get_role(self.cfg.verified) or member.get_role(self.cfg.required):
                await self.db_call(self.store.change, request_id, "approving", "pending")
                await reply("Discord не подтвердил замену ролей. Проверьте права и повторите одобрение.")
                return
        await self.db_call(self.store.change, request_id, "approving", "approved", moderator_id=moderator.id, original_roles=saved)
        delivered, move_failed = await self.approval_notice(member)
        await self.finish_review(message, reply, "одобрена", delivered, move_failed, reversible=bool(saved))

    async def approval_notice(self, member):
        guild = member.guild
        moved = False
        move_failed = False
        if self.cfg.waiting is not None:
            try:
                state = await member.fetch_voice()
            except discord.NotFound:
                log.info("Перемещение пропущено: участник не подключён к голосовому каналу.")
            except (discord.HTTPException, OSError, asyncio.TimeoutError) as error:
                move_failed = True
                log.warning("Не удалось узнать голосовой канал (%s).", type(error).__name__)
            else:
                if state.channel is None:
                    log.warning("Голосовой канал не найден в кеше сервера.")
                    move_failed = True
                elif state.channel.id != self.cfg.waiting:
                    log.info("Перемещение пропущено: участник вне комнаты ожидания.")
                else:
                    try:
                        await member.move_to(discord.Object(id=self.cfg.main), reason="Заявка одобрена")
                        moved = True
                        log.info("Discord подтвердил перемещение в основной канал.")
                    except (discord.HTTPException, OSError, asyncio.TimeoutError) as error:
                        move_failed = True
                        log.warning("Перемещение не подтверждено (%s, код Discord %s).",
                                    type(error).__name__, getattr(error, "code", None))
        link = f"https://discord.com/channels/{guild.id}/{self.cfg.main}"
        detail = "Вы перемещены в закрытый голосовой канал." if moved else f"Вход в канал: {link}"
        return await self.dm(member, (self.option("APPROVE_TEXT") or "Ваша заявка одобрена.") + " " + detail), move_failed

    async def finish_review(self, message, reply, decision, delivered, move_failed=False, reversible=False):
        result = f"Заявка {decision}."
        if not delivered:
            result += " Личное сообщение участнику не доставлено."
        if move_failed:
            result += " Автоперемещение не удалось. Роль выдана."
        try:
            await message.edit(content=f"{message.content}\n**{result}**", view=undo.UndoButton(self) if reversible else None)
        except discord.HTTPException:
            result += " Не удалось обновить сообщение с кнопками."
        await reply(result)

    async def interaction_error(self, interaction, error):
        if isinstance(error, app_commands.CheckFailure):
            await interaction.response.send_message("Нужна роль модератора этого сервера.", ephemeral=True)
            return
        log.error("Ошибка обработки взаимодействия (%s).", type(error).__name__, exc_info=error)
        message = "Произошла ошибка. Повторите действие позже или обратитесь к администратору."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)


    async def sweep(self):
        await self.reconcile()
        hours = int(self.option("AUDIO_RETENTION_HOURS") or 0)
        if hours > 0:
            await self.remove_old_audio(hours)
        minutes = int(self.option("ALERT_MINUTES") or 0)
        if minutes > 0 and self.started:
            items = await self.db_call(self.store.overdue, self.cfg.guild, minutes)
            if items:
                channel = await self.review_channel(self.get_guild(self.cfg.guild))
                lines = [f"Заявка №{r['id']} ожидает решения с <t:{r['changed_at']}:f>." for r in items]
                await channel.send("\n".join(lines) + " /queue")
                for item in items:
                    await self.db_call(self.store.mark_reminded, item['id'], item['message_id'])


class AdditionalServer(ServerRuntime):
    """One set of commands and state, sharing the main Discord connection."""
    def __init__(self, client, cfg, options):
        self.client = client
        self.tree = client.tree
        self.store = client.store
        self.performance = client.performance
        self.shared_uploads = client.shared_uploads
        self.servers = client.servers
        self.configure(cfg, options)

    @property
    def user(self):
        return self.client.user

    @property
    def latency(self):
        return self.client.latency

    def get_guild(self, guild):
        return self.client.get_guild(guild)

    async def fetch_user(self, user):
        return await self.client.fetch_user(user)
