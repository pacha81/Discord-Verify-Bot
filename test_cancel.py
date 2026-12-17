from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

import discord
from bot import Settings, VerifyBot
from commands import answer
from storage import Requests


class CancellationTests(IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.db = Requests(root / 'db')
        self.enterContext(self.db.instance())
        self.bot = VerifyBot(Settings(1,2,3,4,5,6,None,None), self.db)
        self.bot._connection.user = Mock(id=99)
        self.it = Mock(guild_id=1, user=Mock(id=7))
        self.key = self.db.start(1,7)['id']
        self.message = Mock(id=8,author=Mock(id=99),delete=AsyncMock(),edit=AsyncMock(),
                            content=f'Заявка №{self.key}\nУчастник: <@7>\nID: 7')
        self.channel = Mock(fetch_message=AsyncMock(return_value=self.message))
        self.bot.get_guild = Mock(return_value=Mock(unavailable=False, get_channel=Mock(return_value=self.channel)))

    def pending(self):
        self.assertTrue(self.db.change(self.key,'awaiting','pending',channel_id=5,message_id=8))

    async def test_claimed_cancel(self):
        self.pending()
        self.db.claim(self.key,20)
        self.assertIn('отменена', await answer(self.bot,self.it,'cancel'))
        self.message.delete.assert_not_awaited()
        self.message.edit.assert_awaited_once()
        edit = self.message.edit.await_args.kwargs
        self.assertEqual(edit['embed'].title, 'Отменена пользователем')
        self.assertNotIn('content', edit)
        self.assertIsNone(edit['view'])
        self.assertEqual(edit['attachments'], [])
        self.assertIsNone(self.db.active(1,7))
        self.assertFalse(self.db.cancelled_cards(1,5))
        self.assertFalse(self.db.change(self.key,'pending','approved'))

    async def test_waiting_without_card(self):
        await answer(self.bot,self.it,'cancel')
        self.channel.fetch_message.assert_not_awaited()

    async def test_failed_edit_retried_after_restart(self):
        self.pending()
        self.message.edit.side_effect=[TimeoutError(),None]
        with self.assertLogs('verify','WARNING'):
            self.assertIn('повторит',await answer(self.bot,self.it,'cancel'))
        self.assertIsNone(self.db.active(1,7))
        await self.bot.reconcile()
        await self.bot.reconcile()
        self.assertEqual(self.message.edit.await_count,2)
        self.assertFalse(self.db.cancelled_cards(1,5))

    async def test_old_cancelled_card_and_wrong_author(self):
        self.pending()
        self.db.change(self.key,'pending','cancelled')
        self.message.author.id=77
        with self.assertLogs('verify','WARNING'):
            await self.bot.reconcile()
        self.message.delete.assert_not_awaited()
        self.message.edit.assert_not_awaited()
        self.message.author.id=99
        await self.bot.reconcile()
        self.message.delete.assert_not_awaited()
        self.message.edit.assert_awaited_once()

    async def test_missing_message(self):
        self.pending()
        self.channel.fetch_message.side_effect=discord.NotFound(Mock(status=404),dict(code=10008,message='gone'))
        await answer(self.bot,self.it,'cancel')
        self.assertFalse(self.db.cancelled_cards(1,5))

    async def test_concurrent_approval_wins(self):
        self.pending()
        stale=self.db.active(1,7)
        self.db.change(self.key,'pending','approving')
        self.bot.approving.add(self.key)
        self.assertFalse(self.db.cancel(stale))
        self.assertIn("выполняется",await answer(self.bot,self.it,"cancel"))
        await self.bot.reconcile()
        self.message.delete.assert_not_awaited()
        self.message.edit.assert_not_awaited()

    async def test_previous_version_deleted_card_stays_gone(self):
        self.pending()
        self.db.change(self.key,'pending','cancelled')
        with self.db.open() as db:
            db.execute("UPDATE requests SET card_removed=1 WHERE id=?", (self.key,))
        await self.bot.reconcile()
        self.channel.fetch_message.assert_not_awaited()
