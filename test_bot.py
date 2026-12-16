import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import bot
import panel
from storage import Requests


class BotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Requests(Path(folder.name) / "test.db")
        self.enterContext(self.store.instance())
        self.client = bot.VerifyBot(bot.Settings(1, 2, 3, 4, 5, 6, None, None), self.store)
        self.client.started = True
        self.row = self.store.start(1, 7)
        self.key = self.row["id"]

    async def test_duplicate(self):
        rows = await asyncio.gather(*(asyncio.to_thread(self.store.start, 1, 7) for _ in range(8)))
        self.assertEqual({r["id"] for r in rows}, {self.key})

    async def test_single_decision(self):
        self.store.change(self.key, "awaiting", "pending")
        results = await asyncio.gather(*(asyncio.to_thread(
            self.store.change, self.key, "pending", state
        ) for state in ("approving", "rejected")))
        self.assertEqual(sum(results), 1)

    def test_instance(self):
        with self.assertRaises(RuntimeError):
            with self.store.instance():
                self.fail()

    def test_panel_ip(self):
        with patch.dict("os.environ", PANEL_IP="192.168.1.10"), patch(
            "panel.socket.gethostbyname_ex", side_effect=AssertionError
        ):
            self.assertEqual(panel.lan_ip(), "192.168.1.10")

    async def test_failed_read(self):
        client = self.client
        client.review_channel = AsyncMock(return_value=Mock(id=5))
        client.member = AsyncMock(return_value=Mock())
        client.dm = AsyncMock()
        client.recover_upload = AsyncMock()
        attachment = Mock(size=20, read=AsyncMock(side_effect=TimeoutError))
        msg = Mock(id=10, attachments=[attachment], author=Mock(id=7))
        await client.upload_recording(msg, Mock(filesize_limit=100), self.row)
        client.recover_upload.assert_not_awaited()
        self.assertEqual(self.store.active(1, 7)["status"], "awaiting")

    async def check_timeout(self, applied):
        self.store.change(self.key, "awaiting", "pending", channel_id=5, message_id=9)
        client = self.client
        client.can_moderate = Mock(return_value=True)
        client.approval_notice = AsyncMock(return_value=(True, False))
        client.finish_review = AsyncMock()
        member = Mock(roles=[], edit=AsyncMock(side_effect=TimeoutError))
        guild = Mock(id=1)
        guild.me.top_role = 8
        guild.me.guild_permissions.manage_roles = True
        class Role(int):
            managed = False
        guild.get_role.return_value = Role(3)
        member.get_role.return_value = Role(2)
        checked = Mock()
        checked.get_role.side_effect = lambda key: key if key == (3 if applied else 2) else None
        client.member = AsyncMock(side_effect=[Mock(id=11), member, checked])
        interaction = Mock(guild=guild, channel_id=5, response=AsyncMock(), followup=AsyncMock())
        await client.decide(interaction, Mock(id=9))
        member.edit.assert_awaited_once()
        self.assertEqual(self.store.by_message(1, 5, 9)["status"], "approved" if applied else "pending")

    async def test_timeout_applied(self):
        await self.check_timeout(True)

    async def test_timeout_unapplied(self):
        await self.check_timeout(False)

    async def test_server_returns(self):
        client = self.client
        client.started = False
        guild = Mock(id=1, unavailable=False)
        client.is_ready = Mock(return_value=True)
        client.get_guild = Mock(return_value=guild)
        await client.on_guild_available(guild)
        self.assertTrue(client.started)

    async def test_move_only_from_waiting(self):
        self.client.cfg = bot.Settings(1, 2, 3, 4, 5, 6, 8, None)
        self.client.dm = AsyncMock(return_value=True)
        member = Mock(move_to=AsyncMock(), fetch_voice=AsyncMock())
        member.fetch_voice.return_value.channel.id = 9
        await self.client.approval_notice(member)
        member.move_to.assert_not_awaited()
        member.fetch_voice.return_value.channel.id = 8
        self.assertEqual(await self.client.approval_notice(member), (True, False))
        member.move_to.assert_awaited_once()
        self.assertEqual(member.move_to.await_args.args[0].id, 6)

    async def test_upload_burst(self):
        client = self.client
        client.get_guild = Mock(return_value=Mock(unavailable=False, filesize_limit=100))
        client.dm = AsyncMock()
        channel = Mock(id=5, send=AsyncMock(return_value=Mock(id=50)))
        entered, release = asyncio.Event(), asyncio.Event()

        async def wait_for_channel(guild):
            entered.set()
            await release.wait()
            return channel

        client.review_channel = AsyncMock(side_effect=wait_for_channel)
        client.member = AsyncMock(return_value=Mock())
        audio = Mock(size=80, read=AsyncMock(return_value=b'audio'))
        msg = Mock(channel=Mock(spec=bot.discord.DMChannel), id=20,
                   author=Mock(id=7, bot=False), attachments=[audio],
                   created_at=bot.discord.utils.utcnow())
        first = asyncio.create_task(client.on_message(msg))
        await asyncio.wait_for(entered.wait(), 2)
        others = [asyncio.create_task(client.on_message(msg)) for _ in range(2)]
        await asyncio.sleep(0.1)
        release.set()
        await asyncio.gather(first, *others)
        channel.send.assert_awaited_once()
        audio.read.assert_awaited_once()
        self.assertEqual(client.review_channel.await_count + client.member.await_count, 4)
        self.assertEqual(self.store.active(1, 7)['status'], 'pending')

    async def test_oversized(self):
        self.client.review_channel = AsyncMock()
        self.client.dm = AsyncMock()
        audio = Mock(size=101, read=AsyncMock())
        await self.client.upload_recording(Mock(attachments=[audio]), Mock(filesize_limit=100), self.row)
        audio.read.assert_not_awaited()
        self.client.dm.assert_awaited_once()
        self.client.review_channel.assert_not_awaited()

    async def test_retry_after_cancel(self):
        self.client.get_guild = Mock(return_value=Mock(unavailable=False))
        self.client.upload_recording = AsyncMock(side_effect=[asyncio.CancelledError(), None])
        msg = Mock(channel=Mock(spec=bot.discord.DMChannel), author=Mock(id=7, bot=False),
                   attachments=[Mock()])
        with self.assertRaises(asyncio.CancelledError):
            await self.client.on_message(msg)
        await self.client.on_message(msg)
        self.assertEqual(self.client.upload_recording.await_count, 2)
        self.assertFalse(self.client.uploading)
