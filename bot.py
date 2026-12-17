import stability
import undo
import discord_catalog
import resilience
import admission
import time
import asyncio
import logging
import os
from pathlib import Path

import discord
from discord import app_commands
from dotenv import load_dotenv

import vault
import guilds
import diagnostics
import json
from admin_tools import enable_events
from monitoring import monitor
from performance import Performance
from server_config import Settings
from discord_views import Review, VerifyEntry
from server_runtime import AdditionalServer, ServerRuntime
from storage import Requests


log = logging.getLogger("verify")
NO_MENTIONS = discord.AllowedMentions.none()


class VerifyBot(ServerRuntime, discord.Client):
    def __init__(self, cfg, store, extra=None):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.dm_messages = True
        intents.voice_states = True
        self.performance = Performance()
        super().__init__(intents=intents, allowed_mentions=NO_MENTIONS, max_messages=None,
                         http_trace=self.performance.trace())
        self.cfg = cfg
        self.store = store
        self.tree = app_commands.CommandTree(self)
        self.tree.error(self.interaction_error)
        self.failures = {}
        self.disconnects = 0
        self.error_counter = stability.ErrorCounter()
        self.last_sweep = None
        self.servers = {cfg.guild:self}
        self.shared_uploads = asyncio.Semaphore(5)
        self.dm_limit = admission.BurstLimit(10, 60)
        self.configure(cfg, os.environ)
        for profile in (extra or {}).values():
            other = Settings.load(profile)
            if other.guild in self.servers:
                raise ValueError("Повтор сервера")
            self.servers[other.guild] = AdditionalServer(self,other,profile)

    async def setup_hook(self):
        self.add_view(Review(self))
        self.add_view(undo.UndoButton(self))
        self.add_view(VerifyEntry(self))
        for worker in self.servers.values():
            try:
                await self.tree.sync(guild=worker.configured_guild)
            except discord.HTTPException:
                if len(self.servers) == 1:
                    raise
                log.exception("Ошибка синхронизации команд сервера %s",worker.cfg.guild)
        logging.getLogger().addHandler(self.error_counter)
        resilience.install_shutdown(self)
        self.last_sweep = time.monotonic()
        self.background = [
            asyncio.create_task(resilience.supervise(name, factory, self.failures), name=name)
            for name, factory in (
                ("health", self.check_health), ("maintenance", self.maintenance),
                ("metrics", lambda: monitor(self)), ("loop", self.performance.watch_loop)
            )
        ]

    async def close(self):
        tasks = getattr(self, "background", [])
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for worker in self.servers.values():
            worker.started = False
        deadline = time.monotonic() + 5
        while any(w.uploading or w.approving for w in self.servers.values()) and time.monotonic() < deadline:
            await asyncio.sleep(.1)
        logging.getLogger().removeHandler(self.error_counter)
        await super().close()

    async def on_guild_available(self, guild):
        if guild.id in self.servers and self.is_ready() and not self.servers[guild.id].started:
            await self.servers[guild.id].reconcile()

    async def check_health(self):
        await self.wait_until_ready()
        trigger = diagnostics.DATA / "health.request"
        while True:
            try:
                await discord_catalog.serve(self, diagnostics.DATA)
                if trigger.exists():
                    trigger.unlink(missing_ok=True)
                    rows = []
                    for worker in self.servers.values():
                        checks = await diagnostics.permissions(worker)
                        rows.extend([[f"{worker.cfg.guild} • {k}",v] for k,v in checks])
                    await asyncio.to_thread(vault.atomic, diagnostics.DATA/"health.json", json.dumps(rows).encode())
            except Exception:
                log.exception("Не удалось проверить права.")
            await asyncio.sleep(2)

    async def each_server(self, operation):
        for worker in self.servers.values():
            try:
                await operation(worker)
            except Exception:
                log.exception("Ошибка обработки сервера %s",worker.cfg.guild)

    async def maintenance(self):
        await self.wait_until_ready()
        while True:
            await asyncio.sleep(60)
            if self.is_ready():
                await self.each_server(ServerRuntime.sweep)
                self.last_sweep = time.monotonic()

    async def on_disconnect(self):
        self.disconnects += 1

    async def on_ready(self):
        await self.each_server(ServerRuntime.reconcile)

    async def on_voice_state_update(self, member, before, after):
        worker = self.servers.get(member.guild.id)
        if worker:
            await worker.handle_voice(member,before,after)

    async def on_message(self, message):
        if not isinstance(message.channel, discord.DMChannel) or message.author.bot:
            return
        if not self.dm_limit.allow(message.author.id):
            return
        prompt = getattr(getattr(message, "reference", None), "message_id", None)
        if len(self.servers) == 1:
            # Never send a reply to a removed server's prompt to the primary server.
            if isinstance(prompt, int):
                previous = await self.db_call(self.store.prompt_target, message.author.id, prompt)
                if previous and previous["guild_id"] != self.cfg.guild:
                    return await self.dm(message.author, "Этот сервер отключён. Повторите /verify.")
            return await self.handle_dm(message)
        target = await self.db_call(self.store.prompt_target,message.author.id,prompt) if prompt else None
        if target is None or target["guild_id"] not in self.servers:
            return await self.dm(message.author,"Используйте /verify на нужном сервере и ответьте через «Ответить» на последнюю инструкцию бота.", scoped=False)
        await self.servers[target["guild_id"]].handle_dm(message,target["id"])


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_dotenv(Path(__file__).with_name(".env"))
    try:
        key = vault.master()
        if key is None:
            raise RuntimeError("Выполните protect.py перед запуском.")
        enable_events()
        cfg = Settings.load()
        token = os.getenv("DISCORD_TOKEN", "").strip()
        if token.startswith(vault.PREFIX):
            token = vault.unseal(key, "token", token)
        if not token:
            raise ValueError("Укажите DISCORD_TOKEN в .env.")
        db_path = Path(os.getenv("DATABASE_PATH") or "data/verify.sqlite3").resolve()
        store = Requests(db_path, key)
        with store.instance():
            VerifyBot(cfg, store, guilds.extras(cfg.guild)).run(token, log_handler=None)
    except (ValueError, RuntimeError, discord.LoginFailure, discord.Forbidden) as error:
        log.error("Запуск не удался: %s", error)
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()


