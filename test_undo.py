from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock
import discord
import bot
import undo
from storage import Requests


class Role(int):
    managed = False
    permissions = discord.Permissions.none()

    @property
    def id(self):
        return int(self)

    def is_default(self):
        return False


class UndoTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Requests(Path(self.enterContext(TemporaryDirectory()))/'test.db')
        self.enterContext(self.db.instance())
        self.worker = bot.VerifyBot(bot.Settings(1,2,3,4,5,6,None,None),self.db)
        self.worker.started = True
        self.worker.review_channel = AsyncMock()
        self.worker.dm = AsyncMock()
        self.guild = Mock(id=1)
        self.guild.me.top_role = 20
        self.guild.get_role.side_effect = Role
        self.member = Mock(id=7,roles=[Role(2),Role(9)],top_role=9,edit=AsyncMock())
        self.message = Mock(id=8,edit=AsyncMock())
        self.worker.member = AsyncMock(side_effect=lambda guild,user: self.member if user==7 else Mock())
        self.key = self.db.start(1,7)['id']
        self.db.change(self.key,'awaiting','pending',channel_id=5,message_id=8)

    def decide(self,status):
        self.db.change(self.key,'pending',status,moderator_id=10,
                       original_roles=undo.snapshot(self.member,self.worker.cfg))
        if status=='approved':
            self.member.roles=[Role(3),Role(9)]
        return self.db.by_message(1,5,8)

    async def test_approve_reversal(self):
        row=self.decide('approved')
        await undo.reverse(self.worker,self.guild,self.message,row)
        self.assertEqual(set(self.member.edit.await_args.kwargs['roles']),{2,9})
        self.assertEqual(self.db.active(1,7)['status'],'pending')
        self.assertFalse(self.db.reserve_undo(row))
        self.worker.dm.assert_awaited_once()

    async def test_rejection_reversal(self):
        row=self.decide('rejected')
        await undo.reverse(self.worker,self.guild,self.message,row)
        self.member.edit.assert_not_awaited()
        self.assertEqual(self.db.active(1,7)['status'],'pending')

    async def test_manual_changes(self):
        row=self.decide('approved')
        self.member.roles.append(Role(11))
        await undo.reverse(self.worker,self.guild,self.message,row)
        self.member.edit.assert_not_awaited()
        self.assertEqual(self.db.by_message(1,5,8)['status'],'approved')

    def test_timeout(self):
        self.decide('approved')
        with self.db.open() as db:
            db.execute("UPDATE requests SET decided_at=datetime('now','-16 minutes')")
        self.assertFalse(self.db.reserve_undo(self.db.by_message(1,5,8)))

    def test_newer_application(self):
        row=self.decide('rejected')
        self.db.start(1,7)
        self.assertFalse(self.db.reserve_undo(row))

    async def test_reconnect_does_not_repeat_role_edit(self):
        row=self.decide('approved')
        self.assertTrue(self.db.reserve_undo(row))
        self.assertFalse(self.db.reserve_undo(row))
        self.member.roles=[Role(2),Role(9)]
        await undo.recover(self.worker,self.guild,self.member,self.db.interrupted_row(self.key))
        self.assertEqual(self.db.active(1,7)['status'],'pending')
        self.member.edit.assert_not_awaited()
