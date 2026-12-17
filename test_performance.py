import asyncio
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from bot import Settings, VerifyBot
from performance import Performance
from storage import Requests


class Diagnostics(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Requests(Path(folder)/'test.db', secrets.token_bytes(32))
        self.enterContext(self.store.instance())
        self.bot = VerifyBot(Settings(1,2,3,4,5,6,None,None), self.store)
        self.bot.started = True
        self.interaction = Mock(response=AsyncMock(),followup=AsyncMock())
        self.member = Mock(id=9,send=AsyncMock())
        self.member.get_role.side_effect = lambda key: key if key==2 else None
        self.bot.member = AsyncMock(return_value=self.member)

    def test_bounded_window(self):
        perf = Performance()
        with patch('performance.time.monotonic',return_value=0):
            for i in range(1,101):
                perf.add('db',i/1000)
            self.assertEqual(perf.snapshot()['db']['p95'],95)
        with patch('performance.time.monotonic',return_value=3601):
            self.assertFalse(perf.snapshot())

    async def test_no_action_on_failed_ack(self):
        self.interaction.response.defer.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            await self.bot.verify(self.interaction)
        self.assertIsNone(self.store.active(1,9))
        self.member.send.assert_not_awaited()

    async def test_missing_role(self):
        self.member.get_role.side_effect = lambda key: None
        await self.bot.verify(self.interaction)
        self.assertIsNone(self.store.active(1,9))
        self.member.send.assert_not_awaited()

    async def test_overlap(self):
        event = asyncio.Event()

        async def wait(**kwargs):
            await asyncio.wait_for(event.wait(), 2)

        async def fetch(*args):
            event.set()
            return self.member

        self.interaction.response.defer.side_effect = wait
        self.bot.member.side_effect = fetch
        await self.bot.verify(self.interaction)
        self.member.send.assert_awaited_once()
        self.assertEqual(set(self.bot.performance.snapshot()), {'ack','db','verify'})

    async def test_atomic_decision(self):
        row = await self.store.run(self.store.start,1,9)
        choices = await asyncio.gather(*(self.store.run(self.store.change,row['id'],'awaiting',status)
                                         for status in ('approved','rejected')))
        self.assertEqual(sum(choices),1)
        self.assertIsNone(await self.store.run(self.store.active,1,9))

    async def test_upload_checks_overlap_and_fail_closed(self):
        member_started = asyncio.Event()

        async def channel(guild):
            await asyncio.wait_for(member_started.wait(), 1)
            raise ValueError("closed")

        async def member(*args):
            member_started.set()
            return self.member

        self.bot.review_channel = channel
        self.bot.member = member
        with self.assertRaisesRegex(ValueError, "closed"):
            await self.bot.upload_checks(Mock(), 9)

    async def test_command_metric(self):
        import commands
        self.interaction.guild_id = 1
        await commands.callback(self.bot, 'version')(self.interaction)
        self.assertEqual(self.bot.performance.snapshot()['version']['n'], 1)
