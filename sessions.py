import hmac
import secrets
import threading
import time
from http.cookies import SimpleCookie, CookieError

import pyotp

COOKIE = '__Host-verify'
LIFETIME = 8 * 3600


class Sessions:
    def __init__(self, password, otp=None):
        self.password = password.encode()
        self.otp = pyotp.TOTP(otp) if otp else None
        self.last_step = -1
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
            ok = form.get('username') == 'admin' and hmac.compare_digest(
                form.get('password', '').encode(), self.password)
            if ok and self.otp:
                step = int(time.time()) // 30
                code = form.get('otp', '')
                ok = (step > self.last_step and code.isascii() and code.isdigit()
                      and self.otp.verify(code, for_time=step * 30))
                if ok:
                    self.last_step = step
            if not ok:
                self.failures[ip] = (count + 1, end)
                return 401, None
            self.failures.pop(ip, None)
            self.active = {k: v for k, v in self.active.items() if v[1] > now}
            if len(self.active) >= 16:
                self.active.pop(next(iter(self.active)))
            token = secrets.token_urlsafe(32)
            self.active[token] = (ip, now + LIFETIME)
            return 303, token

    def check(self, cookie, ip, logout=False):
        try:
            token = SimpleCookie(cookie)[COOKIE].value
        except (CookieError, KeyError):
            return False
        with self.lock:
            owner, end = self.active.get(token, (None, 0))
            valid = owner == ip and end > time.monotonic()
            if valid and logout:
                del self.active[token]
            return valid
