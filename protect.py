"""Run locally with the panel and bot stopped."""
from contextlib import closing
from getpass import getpass
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from dotenv import dotenv_values, set_key
import pyotp

import vault
from vault import ROOT, atomic, master, seal, unseal

DATA = ROOT / 'data'
OTP = DATA / 'otp.enc'


def protect_token(path, key):
    value = (dotenv_values(path, interpolate=False).get('DISCORD_TOKEN') or '').strip()
    if value.startswith(vault.PREFIX):
        unseal(key, 'token', value)
    elif value:
        with TemporaryDirectory(dir=path.parent) as tmp:
            staged = Path(tmp) / 'config'
            staged.write_bytes(path.read_bytes())
            set_key(str(staged), 'DISCORD_TOKEN', seal(key, 'token', value), quote_mode='never')
            if value in staged.read_text('utf8'):
                raise ValueError('Удалите дополнительные копии токена из .env.')
            atomic(path, staged.read_bytes())


def protect_tls(path, key):
    if not path.exists():
        return
    pem = path.read_bytes()
    password = vault.derive(key, 'tls').hex().encode()
    if b'ENCRYPTED PRIVATE KEY' in pem:
        serialization.load_pem_private_key(pem, password)
        return
    obj = serialization.load_pem_private_key(pem, None)
    encoded = obj.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.BestAvailableEncryption(password))
    serialization.load_pem_private_key(encoded, password)
    atomic(path, encoded)


def protect_logs(key):
    for pattern in ('events.jsonl*', 'bot.log*', 'launch.log'):
        for path in DATA.glob(pattern):
            if not path.is_file() or path.is_symlink():
                continue
            rows = path.read_text('utf8', errors='replace').splitlines()
            if any(not line.startswith(vault.PREFIX) for line in rows):
                protected = [line if line.startswith(vault.PREFIX) else seal(key, 'log', line)
                             for line in rows]
                atomic(path, ('\n'.join(protected)+'\n').encode())


def protect():
    path = ROOT / '.env'
    if not path.is_file():
        raise SystemExit('Создайте .env из .env.example.')
    cfg = dotenv_values(path, interpolate=False)
    db = ROOT / (cfg.get('DATABASE_PATH') or 'data/verify.sqlite3')
    db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    DATA.mkdir(mode=0o700, exist_ok=True)
    if os.name != 'nt':
        DATA.chmod(0o700)
        path.chmod(0o600)
    with closing(sqlite3.connect(str(db) + '.instance', timeout=0)) as lock:
        lock.execute('BEGIN EXCLUSIVE')
        key = master()
        if key is None:
            if (cfg.get('DISCORD_TOKEN') or '').startswith(vault.PREFIX):
                raise SystemExit('Сначала восстановите ключ.')
            if db.is_file() and db.stat().st_size:
                with db.open('rb') as source:
                    if source.read(16) != b'SQLite format 3\x00':
                        raise SystemExit('Неизвестный формат базы. Проверьте ключ восстановления.')
            key = secrets.token_bytes(32)
            identifier = secrets.token_hex(16)
            vault.install_key(identifier, key)
            atomic(DATA / 'security.id', identifier.encode())
            if master() != key:
                raise RuntimeError('Ошибка проверки ключа.')
        vault.migrate_db(db, key)
        for p in list(DATA.glob('pre-admin-*.sqlite3')) + list(DATA.glob('backups/*/snapshot-*.sqlite3')):
            if not p.is_symlink():
                vault.migrate_db(p, key)
        protect_token(path, key)
        protect_tls(DATA / 'tls/server.key', key)
        protect_logs(key)
    print('Защита включена. Сохраните файл восстановления ключа отдельно.')


def password_key(password, salt):
    return Scrypt(salt=salt, length=32, n=2**17, r=8, p=1).derive(password.encode())


def export_key(key, password):
    if len(password) < 14:
        raise ValueError('Минимум 14 символов.')
    salt = secrets.token_bytes(16)
    return json.dumps(dict(salt=salt.hex(), data=seal(password_key(password, salt), 'recovery',
                                                      key.hex()))).encode()


def import_key(payload, password):
    fields = json.loads(payload)
    k = password_key(password, bytes.fromhex(fields['salt']))
    return bytes.fromhex(unseal(k, 'recovery', fields['data']))


def two_factor(key):
    secret = pyotp.random_base32()
    print('Введите этот секрет вручную в приложение аутентификации. TOTP, 6 цифр, 30 секунд.')
    print(secret)
    if not pyotp.TOTP(secret).verify(input('Код из приложения: ').strip()):
        raise SystemExit('Код неверен. Настройки не изменены.')
    atomic(OTP, seal(key, 'otp', secret).encode())
    print('Второй фактор включён. Перезапустите панель.')


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else 'protect'
    if command == 'protect':
        protect()
        return
    if command == 'restore':
        payload = Path(input('Путь к файлу восстановления: ').strip().strip('"')).read_bytes()
        k = import_key(payload, getpass('Пароль восстановления: '))
        marker = DATA / 'security.id'
        if marker.exists() and vault.key_path(marker.read_text('ascii').strip()).exists():
            raise SystemExit('Уже есть локальный ключ. Восстанавливайте в отдельной папке.')
        cfg = dotenv_values(ROOT / '.env', interpolate=False)
        db = ROOT / (cfg.get('DATABASE_PATH') or 'data/verify.sqlite3')
        if db.is_file():
            with closing(vault.connect(db, k, readonly=True)) as con:
                vault.verify(con)
        identifier = secrets.token_hex(16)
        vault.install_key(identifier, k)
        atomic(marker, identifier.encode())
        print('Ключ восстановлен.')
        return
    key = master()
    if not key:
        raise SystemExit('Сначала включите защиту.')
    if command == 'otp':
        two_factor(key)
    elif command == 'export':
        password = getpass('Пароль восстановления, минимум 14 символов: ')
        if password != getpass('Повторите пароль: '):
            raise SystemExit('Пароли не совпали.')
        payload = export_key(key, password)
        if import_key(payload, password) != key:
            raise RuntimeError('Ошибка проверки экспорта.')
        target = ROOT / ('recovery-' + secrets.token_hex(4) + '.enc')
        atomic(target, payload)
        print('Перенесите файл на отдельный носитель:', target)


if __name__ == '__main__':
    main()
