import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, AsyncMock

import bot
from storage import Requests


class ReleaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Requests(Path(folder)/'db', b'X'*32)
        self.enterContext(self.db.instance())
        self.client = bot.VerifyBot(bot.Settings(1,2,3,4,5,6,None,None),self.db)
        self.client.get_guild = Mock(return_value=Mock(unavailable=False))
        self.row = self.db.start(1,7)
        self.key = self.row['id']

    async def test_recovery_without_restart(self):
        self.db.change(self.key,'awaiting','approving',moderator_id=4)
        self.client.member = AsyncMock(side_effect=[TimeoutError(),None])
        await self.client.on_ready()
        self.client.approving.add(self.key)
        await self.client.reconcile()
        self.assertEqual(self.client.member.await_count,1)
        self.client.approving.clear()
        await self.client.on_ready()
        self.assertEqual(self.db.active(1,7)['status'],'pending')

    async def test_expiry_is_scoped(self):
        self.db.start(2,7)
        with self.db.open() as db:
            db.execute("UPDATE requests SET changed_at=0")
        self.db.maintain(1,1,0)
        self.assertIsNone(self.db.active(1,7))
        self.assertIsNotNone(self.db.active(2,7))

    async def test_claim_and_retry(self):
        self.db.change(self.key,'awaiting','pending',message_id=21,channel_id=5)
        self.assertTrue(self.db.claim(self.key,12))
        self.assertFalse(self.db.claim(self.key,13))
        self.assertFalse(self.db.change(self.key,'pending','approving',moderator_id=13))
        self.assertTrue(self.db.change(self.key,'pending','awaiting',moderator_id=12))
        self.assertIsNone(self.db.by_message(1,5,21))

    async def test_commands(self):
        import commands
        it=Mock(guild_id=1,user=Mock(id=7))
        self.assertIn('№',await commands.answer(self.client,it,'status'))
        self.client.member=AsyncMock(return_value=None)
        self.assertIn('модератора',await commands.answer(self.client,it,'queue'))
        await commands.answer(self.client,it,'cancel')
        self.assertIsNone(self.db.active(1,7))

    async def test_reports(self):
        from unittest.mock import patch
        import admin_tools
        with patch.object(admin_tools,'config',return_value={'DATABASE_PATH':str(self.db.path),'GUILD_ID':'1'}), patch('vault.master',return_value=self.db.key):
            self.db.change(self.key,'awaiting','pending',channel_id=5,message_id=9)
            self.assertEqual(admin_tools.report_data('queue')[0][-1],'https://discord.com/channels/1/5/9')
            self.db.change(self.key,'pending','approved',moderator_id=88)
            self.assertEqual(admin_tools.report_data('moderators'),[['88',1,1,0]])

    async def test_chart(self):
        import admin_tools
        from unittest.mock import patch
        self.db.change(self.key,'awaiting','approved')
        self.db.change(self.db.start(2,7)['id'],'awaiting','rejected')
        with patch.object(admin_tools,'config',return_value={'DATABASE_PATH':str(self.db.path),'GUILD_ID':'1'}), patch('vault.master',return_value=self.db.key):
            for days,n in [(1,24),(7,7),(30,30)]:
                data=admin_tools.analytics(days)
                self.assertEqual(len(data),n)
                self.assertEqual(sum(r[1] for r in data),1)
                self.assertEqual(sum(r[2] for r in data),0)
            with self.assertRaises(ValueError):
                admin_tools.analytics(0)
