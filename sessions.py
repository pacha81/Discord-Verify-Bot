import hmac
import secrets
import threading
import time
from http.cookies import SimpleCookie, CookieError

import pyotp

COOKIE = '__Host-verify'
LIFETIME = 8 * 3600


class Sessions:
    def __init__(self, password, otp=None, moderator=None, extra=None):
        self.moderator = moderator.encode() if moderator else None
        self.password = password.encode()
        self.otp = pyotp.TOTP(otp) if otp else None
        self.extra = {name: (role, pw.encode(), pyotp.TOTP(secret))
                      for name,(role,pw,secret) in (extra or {}).items()}
        self.last_steps = {}
        self.active = {}
        self.failures = {}
        self.lock = threading.Lock()

    def login(self, ip, form):
        with self.lock:
            now = time.monotonic()
            self.failures = {k: v for k, v in self.failures.items() if v[1] > now}
            count, end = self.failures.get(ip, (0, now + 60))
            if count >= 5 or len(self.failures) >= 1024:
                return 429, None
            username = role = form.get('username')
            otp = self.otp
            expected = self.password if role == 'admin' else self.moderator if role == 'moderator' else None
            if username in self.extra:
                role, expected, otp = self.extra[username]
            ok = expected is not None and hmac.compare_digest(
                form.get('password', '').encode(), expected)
            if ok and otp:
                step = int(time.time()) // 30
                code = form.get('otp', '')
                ok = (step > self.last_steps.get(username, -1) and code.isascii() and code.isdigit()
                      and otp.verify(code, for_time=step * 30))
                if ok:
                    self.last_steps[username] = step
            if not ok:
                self.failures[ip] = (count + 1, end)
                return 401, None
            self.failures.pop(ip, None)
            self.active = {k: v for k, v in self.active.items() if v[1] > now}
            if len(self.active) >= 16:
                self.active.pop(next(iter(self.active)))
            token = secrets.token_urlsafe(32)
            self.active[token] = [ip, now + LIFETIME, now, role, secrets.token_hex(8), username]
            return 303, token

    def check(self, cookie, ip, logout=False, touch=True):
        try:
            token = SimpleCookie(cookie)[COOKIE].value
        except (CookieError, KeyError):
            return None
        with self.lock:
            now = time.monotonic()
            row = self.active.get(token)
            if not row or row[0] != ip:
                return None
            if row[1] <= now or now-row[2] >= 1800:
                del self.active[token]
                return None
            if logout:
                del self.active[token]
            elif touch:
                row[2] = now
            return row[3]

    def overview(self):
        with self.lock:
            now = time.monotonic()
            return [[r[3] if r[5] == r[3] else f"{r[5]} ({r[3]})", r[0], int(now-r[2]), r[4]] for r in self.active.values()
                    if r[1]>now and now-r[2]<1800]

    def revoke(self, identifier):
        with self.lock:
            for token, row in self.active.items():
                if row[4] == identifier:
                    del self.active[token]
                    return True
            return False
