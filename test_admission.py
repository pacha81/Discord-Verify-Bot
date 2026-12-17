from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import discord
import admission
from storage import Requests


class AdmissionTests(unittest.TestCase):
    def test_burst_expiry_and_capacity(self):
        limit = admission.BurstLimit(2, 60, 2)
        with patch('admission.time.monotonic', return_value=1):
            self.assertTrue(limit.allow(1))
            self.assertTrue(limit.allow(1))
            self.assertFalse(limit.allow(1))
            self.assertTrue(limit.allow(2))
            self.assertFalse(limit.allow(3))
        with patch('admission.time.monotonic', return_value=61):
            self.assertTrue(limit.allow(3))
            self.assertTrue(limit.allow(1))
            self.assertEqual(len(limit.users), 2)

    def test_optional_age(self):
        member = Mock(created_at=discord.utils.utcnow()-timedelta(days=1), joined_at=None)
        self.assertIsNone(admission.eligibility(member,0,0))
        self.assertTrue(admission.eligibility(member,2,0))
        self.assertTrue(admission.eligibility(member,0,30))

    def test_scoped_ban_and_expiration(self):
        db = Requests(Path(self.enterContext(TemporaryDirectory()))/'test.db')
        self.enterContext(db.instance())
        db.start(1,7)
        db.set_block(1,7,10,'test',8)
        self.assertIsNone(db.active(1,7))
        self.assertIsNone(db.start(1,7))
        self.assertIsNotNone(db.start(2,7))
        with db.open() as con:
            con.execute("UPDATE verification_blocks SET expires=0")
        db.maintain(1,0,0)
        self.assertIsNone(db.blocked_until(1,7))
        db.set_block(1,7,10,'test',8)
        db.set_block(1,7,0,'test',8)
        self.assertIsNotNone(db.start(1,7))
