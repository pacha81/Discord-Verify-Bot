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
