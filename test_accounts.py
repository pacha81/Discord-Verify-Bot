from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pyotp

import accounts
from sessions import COOKIE, Sessions


class AccountTests(TestCase):
    def test_isolated_otp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch('accounts.vault.master',return_value=b'a'*32))
        secrets = [pyotp.random_base32(), pyotp.random_base32()]
        for name,role,key in zip(['alice','bob'],['admin','moderator'],secrets):
            accounts.update(name,role,key,root)
            self.assertNotIn(key,(root/'data/accounts.enc').read_text())
        extra = accounts.credentials(root)
        auth = Sessions('main',extra=extra)
        with patch('sessions.time.time',return_value=1800000000):
            for name,(role,pw,key) in extra.items():
                form = dict(username=name,password=pw)
                self.assertEqual(auth.login('local',form)[0],401)
                form['otp']=pyotp.TOTP(key).at(1800000000)
                code,token=auth.login('local',form)
                self.assertEqual(code,303)
                self.assertEqual(auth.check(COOKIE+'='+token,'local'),role)
                self.assertEqual(auth.login('local',form)[0],401)
        with self.assertRaises(ValueError):
            accounts.update('admin','admin',secrets[0],root)
        accounts.update('bob','delete',root=root)
        self.assertNotIn('bob',accounts.load(root))
