import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from monitoring import counts, snapshot
from storage import Requests


class MonitoringTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = Requests(self.root / 'test.db')
        self.enterContext(self.db.instance())
        self.db.start(1, 7)
        self.db.start(2, 8)

    def test_one_guild(self):
        self.assertEqual(counts(self.db, 1), {'awaiting': 1})

    def test_restore_and_daily_limit(self):
        now = time.time()
        snapshot(self.db, self.root, now)
        self.db.start(1, 9)
        snapshot(self.db, self.root, now + 60)
        path, = self.root.rglob('snapshot-*.sqlite3')
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM requests').fetchone()[0], 2)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_retention(self):
        now = time.time()
        for day in range(9):
            snapshot(self.db, self.root, now + day * 90000)
        self.assertEqual(len(list(self.root.rglob('snapshot-*.sqlite3'))), 7)
