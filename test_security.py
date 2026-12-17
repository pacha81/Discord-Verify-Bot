import http.client
import json
import os
from pathlib import Path
import secrets
import sqlite3
import ssl
from contextlib import closing
from tempfile import TemporaryDirectory
import threading
import time
from urllib.parse import urlencode
import unittest
from unittest.mock import patch

from cryptography.exceptions import InvalidTag
import pyotp

import admin_tools
import monitoring
import panel
import protect
import vault
from sessions import Sessions
from storage import Requests


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.key = secrets.token_bytes(32)
        self.path = self.root / 'requests.db'
        for mod in (panel, admin_tools):
            self.enterContext(patch.object(mod, 'ROOT', self.root))
        self.enterContext(patch.object(vault, 'key_path', lambda ident: self.root / 'keys' / ident))
        self.enterContext(patch.object(panel, 'service_state', return_value=None))
        for name in ('login.html', 'panel.html'):
            (self.root/name).write_bytes((Path(__file__).parent/name).read_bytes())
        vault.install_key('1'*32, self.key)
        vault.atomic(self.root/'data/security.id', b'1'*32)

    def test_database_and_recovery(self):
        plain = Requests(self.path)
        with plain.instance():
            key = plain.start(1, 2)['id']
            plain.change(key, 'awaiting', 'rejected', moderator_id=4, reason='private-example')
        vault.migrate_db(self.path, self.key)
        vault.migrate_db(self.path, self.key)
        sealed = Requests(self.path, self.key)
        with sealed.instance():
            monitoring.snapshot(sealed, self.root, time.time())
            (self.root/'.env').write_text('GUILD_ID=1\nDATABASE_PATH=requests.db\n')
            self.assertEqual(admin_tools.decisions()[0]['reason'], 'private-example')
        backup, = self.root.rglob('snapshot-*.sqlite3')
        recovery = protect.export_key(self.key, 'test phrase for restore')
        restored = protect.import_key(recovery, 'test phrase for restore')
        with self.assertRaises(InvalidTag):
            protect.import_key(recovery, 'incorrect test phrase')
        for path in (self.path, backup):
            self.assertNotIn(b'private-example', path.read_bytes())
            with closing(sqlite3.connect(path)) as db, self.assertRaises(sqlite3.DatabaseError):
                db.execute('SELECT * FROM requests')
            with closing(vault.connect(path, restored, readonly=True)) as db:
                self.assertEqual(vault.verify(db), 1)

    def test_token(self):
        path = self.root/'.env'
        path.write_text('DISCORD_TOKEN=sample-secret-xx\nMAIN_VOICE_CHANNEL_ID=9\n')
        protect.protect_token(path,self.key)
        protect.protect_token(path,self.key)
        admin_tools.save(admin_tools.settings())
        self.assertNotIn('sample-secret-xx', path.read_text())
        value = admin_tools.config()['DISCORD_TOKEN']
        self.assertEqual(vault.unseal(self.key, 'token', value), 'sample-secret-xx')
        with self.assertRaises(InvalidTag):
            vault.unseal(self.key, 'log', value)

    def test_totp_and_throttle(self):
        otp = pyotp.random_base32()
        auth = Sessions('example', otp)
        form = dict(username='admin', password='example')
        for _ in range(5):
            self.assertEqual(auth.login('a',form)[0],401)
        self.assertEqual(auth.login('a',form)[0],429)
        with patch('sessions.time.time',return_value=1800000000):
            form['otp'] = pyotp.TOTP(otp).at(1800000000)
            self.assertEqual(auth.login('b',form)[0],303)
            self.assertEqual(auth.login('b',form)[0],401)

    def test_https(self):
        ctx,fp = panel.configure_tls('127.0.0.1')
        tls = self.root/'data/tls'
        self.assertIn(b'ENCRYPTED PRIVATE KEY',(tls/'server.key').read_bytes())
        protect.protect_tls(tls/'server.key',self.key)
        self.assertEqual(panel.configure_tls('127.0.0.1')[1],fp)
        client=ssl.create_default_context(cafile=str(tls/'server.pem'))
        client.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        srv = self.enterContext(panel.PanelServer(('127.0.0.1',0),panel.Handler))
        srv.panel_host = f'127.0.0.1:{srv.server_port}'
        srv.socket = ctx.wrap_socket(srv.socket,server_side=True,do_handshake_on_connect=False)
        srv.auth = Sessions('example')
        srv.closing = False
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        self.addCleanup(srv.shutdown)
        cookie=''
        def request(method,path,body='',origin=None,guild=''):
            c=http.client.HTTPSConnection('127.0.0.1',srv.server_port,context=client,timeout=4)
            c.request(method,path,body,{'Origin':origin or 'https://'+srv.panel_host,
                     'Content-Type':'application/x-www-form-urlencoded','Cookie':cookie,'X-Guild':guild})
            r=c.getresponse()
            payload=r.read()
            c.close()
            return r,payload
        self.assertEqual(request('GET','/history')[0].status,401)
        login_page,body=request('GET','/')
        self.assertIn(b'/login',body)
        self.assertEqual(login_page.getheader('Referrer-Policy'),'same-origin')
        self.assertEqual(request('POST','/login',origin='null')[0].status,403)
        r,_=request('POST','/login',urlencode(dict(username='admin',password='example')))
        self.assertEqual(r.status,303)
        for flag in ('Secure','HttpOnly','SameSite=Strict'):
            self.assertIn(flag,r.getheader('Set-Cookie'))
        cookie=r.getheader('Set-Cookie').split(';')[0]
        r,body=request('GET','/')
        self.assertIn(b'<script nonce=',body)
        self.assertIn('frame-ancestors',r.getheader('Content-Security-Policy'))
        self.assertEqual(request('GET','/settings')[0].status,200)
        with patch.object(srv.auth, 'check', return_value='moderator'):
            self.assertEqual(request('GET','/guilds')[1], b'[]')
            self.assertEqual(request('GET','/history',guild='11')[0].status,403)
            self.assertEqual(request('GET','/status',guild='11')[0].status,403)
            for route in ('/stability','/catalog','/previous','/support','/settings','/sessions'):
                self.assertEqual(request('GET',route)[0].status,403)
            self.assertEqual(request('GET','/comparison/1',guild='11')[0].status,403)
        self.assertEqual(request('POST','/settings',origin='https://invalid.test')[0].status,403)
        self.assertEqual(request('POST','/logout')[0].status,303)
        self.assertEqual(request('GET','/settings')[0].status,401)
