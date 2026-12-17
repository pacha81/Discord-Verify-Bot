import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import admin_tools as admin
import panel
from storage import Requests


class AdminTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(admin, 'ROOT', self.root))
        (self.root / '.env').write_text('DISCORD_TOKEN=example\nGUILD_ID=1\nDATABASE_PATH=db\nMAIN_VOICE_CHANNEL_ID=4\n')

    def test_settings(self):
        values = admin.settings()
        self.assertNotIn('DISCORD_TOKEN', values)
        admin.save(dict(values, VERIFY_MODE='waiting_room', WAITING_VOICE_CHANNEL_ID='9'))
        self.assertEqual(admin.config()['DISCORD_TOKEN'], 'example')
        self.assertEqual(admin.settings()['WAITING_VOICE_CHANNEL_ID'], '9')

    def test_invalid(self):
        for invalid in (dict(UPLOAD_LIMIT='6'), dict(DISCORD_TOKEN='bad'),
                        dict(VERIFY_MODE='waiting_room', WAITING_VOICE_CHANNEL_ID='4')):
            with self.assertRaises(ValueError):
                admin.save(dict(admin.settings(), **invalid))
        self.assertEqual(admin.config()['DISCORD_TOKEN'], 'example')

    def test_history(self):
        store = Requests(self.root / 'db')
        with store.instance():
            for guild in [1, 2]:
                key = store.start(guild, 123456789012345678)['id']
                store.change(key, 'awaiting', 'rejected', moderator_id=5, reason='test')
            row, = admin.decisions()
            self.assertEqual(row['member'], '123456789012345678')
            self.assertTrue(row['stamp'])

    def test_events(self):
        with patch.dict(os.environ, DISCORD_TOKEN='example'):
            event = logging.makeLogRecord(dict(msg='example https://test.invalid/file'))
            self.assertNotIn('example', admin.EventFormatter().format(event))

    def test_restart(self):
        with patch.object(panel,'service_state',return_value=10), patch.object(panel,'read_status',return_value={'pid':10}), patch('panel.subprocess.run') as run:
            panel.restart()
            self.assertEqual(run.call_args.args[0], ['systemctl','--user','restart','verify-bot.service'])

class ComparisonTests(unittest.TestCase):
    def test_utc_comparison(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(admin,'ROOT',root))
        (root/'.env').write_text('GUILD_ID=1\nDATABASE_PATH=db\n')
        store = Requests(root/'db')
        with store.instance(), store.open() as con:
            for guild,days,status in [(1,0,'approved'),(1,7,'rejected'),(2,0,'approved')]:
                con.execute("""INSERT INTO requests(guild_id,user_id,status,created_at,decided_at)
                    VALUES(?,9,?,unixepoch()-?-120,datetime(unixepoch()-?,'unixepoch'))""",
                    (guild,status,days*86400,days*86400))
        self.assertEqual(admin.comparison(7),[[1,1,2.0],[1,0,2.0]])
        with self.assertRaises(ValueError):
            admin.comparison(90)

class SettingsRestoreTests(unittest.TestCase):
    def test_previous_and_injection(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(admin,'ROOT',root))
        self.enterContext(patch('admin_tools.vault.master',return_value=b'x'*32))
        (root/'.env').write_text('GUILD_ID=1\nMAIN_VOICE_CHANNEL_ID=5\nDISCORD_TOKEN=private\n')
        old = admin.settings()
        admin.save(dict(old, HELP_TEXT="test 'ok' #1", MIN_ACCOUNT_DAYS='3'))
        self.assertEqual(admin.settings()['HELP_TEXT'], "test 'ok' #1")
        self.assertEqual(admin.previous(), old)
        self.assertNotIn('DISCORD_TOKEN',admin.previous())
        for value in ('\nGUILD_ID=2', '${DISCORD_TOKEN}', 'x'*251):
            with self.assertRaises(ValueError):
                admin.save(dict(old,HELP_TEXT=value))
        admin.save(admin.previous())
        self.assertEqual(admin.settings(),old)

class SupportTests(unittest.TestCase):
    def test_export_allowlist(self):
        import diagnostics
        import json
        with patch('diagnostics.DATA',Path.cwd()), patch('monitoring.read_status',return_value={
                'guild_counts':{'private':{}},'logs':['private'],
                'performance':{'api':{'p95':30},'gateway':{'p95':'private'}}}):
            data = diagnostics.support_report()
            self.assertEqual(data['api_p95_ms'],30)
            self.assertNotIn('private',json.dumps(data))

    def test_restore_without_overwriting_active_database(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(admin,'ROOT',root))
        self.enterContext(patch('admin_tools.vault.master',return_value=b'x'*32))
        (root/'.env').write_text('GUILD_ID=1\nDATABASE_PATH=db\n')
        store = Requests(root/'db',b'x'*32)
        with store.instance():
            store.start(1,7)
            admin.backup_now(True)
            store.start(1,8)
            before=(root/'db').read_bytes()
            admin.backup_now(False)
            self.assertEqual(before,(root/'db').read_bytes())
            self.assertFalse(list(root.rglob('restore.sqlite3')))
