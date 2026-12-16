"""Local key storage, purpose-separated keys and encrypted SQLite connections."""
from contextlib import closing
import base64
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import sqlite3
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import sqlcipher3 as cipher

ROOT = Path(__file__).resolve().parent
PREFIX = 'sealed.v1.'


def atomic(path, payload):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / 'staged'
        with staged.open('xb') as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        staged.chmod(0o600)
        staged.replace(path)


def key_path(identifier):
    if not re.fullmatch(r'[a-f0-9]{32}', identifier):
        raise ValueError('Повреждён идентификатор ключа.')
    base = Path(os.environ['LOCALAPPDATA']) if os.name == 'nt' else Path.home() / '.local' / 'share'
    return base / 'VerifyBot' / (identifier + '.key')


def install_key(identifier, key):
    path = key_path(identifier)
    if path.exists() or len(key) != 32:
        raise ValueError('Файл ключа уже существует или ключ неверен.')
    if os.name == 'nt':
        import win32crypt
        key = win32crypt.CryptProtectData(key, 'VerifyBot', None, None, None, 1)
    atomic(path, key)


def master(root=ROOT):
    marker = root / 'data/security.id'
    if not marker.exists():
        return None
    path = key_path(marker.read_text('ascii').strip())
    if not path.is_file():
        raise RuntimeError('Нужен ключ восстановления. См. SECURITY-RU.md.')
    key = path.read_bytes()
    if os.name == 'nt':
        import win32crypt
        key = win32crypt.CryptUnprotectData(key, None, None, None, 1)[1]
    if len(key) != 32:
        raise RuntimeError('Ключ повреждён.')
    return key


def derive(key, purpose):
    return hmac.digest(key, b'VerifyBot/1/' + purpose.encode(), hashlib.sha256)


def seal(key, purpose, text):
    nonce = secrets.token_bytes(12)
    data = AESGCM(derive(key, purpose)).encrypt(nonce, text.encode(), purpose.encode())
    return PREFIX + base64.urlsafe_b64encode(nonce + data).decode()


def unseal(key, purpose, text):
    if not key or not text.startswith(PREFIX):
        raise ValueError('Ожидались зашифрованные данные.')
    raw = base64.urlsafe_b64decode(text[len(PREFIX):])
    return AESGCM(derive(key, purpose)).decrypt(raw[:12], raw[12:], purpose.encode()).decode()


def connect(path, key, *, readonly=False):
    driver = cipher if key else sqlite3
    target = path.resolve().as_uri() + '?mode=ro' if readonly else str(path)
    db = driver.connect(target, uri=readonly, timeout=2 if readonly else 5)
    try:
        if key:
            raw = derive(key, 'database').hex()
            db.execute(f"""PRAGMA key="x'{raw}'" """)
            if not db.execute('PRAGMA cipher_version').fetchone():
                raise RuntimeError('SQLCipher недоступен.')
            db.execute('PRAGMA temp_store=MEMORY')
        db.row_factory = driver.Row
        db.execute('SELECT count(*) FROM sqlite_master').fetchone()
        return db
    except BaseException:
        db.close()
        raise


def verify(db):
    if [r[0] for r in db.execute('PRAGMA integrity_check')] != ['ok']:
        raise RuntimeError('Ошибка проверки SQLite.')
    return db.execute('SELECT count(*) FROM requests').fetchone()[0]


def migrate_db(path, key):
    if not path.is_file():
        return
    with path.open('rb') as f:
        plain = f.read(16) == b'SQLite format 3\x00'
    if not plain and path.stat().st_size:
        with closing(connect(path, key, readonly=True)) as db:
            verify(db)
        return
    if not path.stat().st_size:
        return
    for suffix in ('-wal', '-shm', '-journal'):
        if Path(str(path) + suffix).exists():
            raise RuntimeError('Закройте приложения SQLite и завершите восстановление журнала.')
    with TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / 'encrypted.sqlite3'
        with closing(cipher.connect(str(path))) as source:
            source.execute('PRAGMA temp_store=MEMORY')
            count = verify(source)
            raw = derive(key, 'database').hex()
            source.execute(f"""ATTACH DATABASE ? AS secured KEY "x'{raw}'" """, (str(staged),))
            source.execute("SELECT sqlcipher_export('secured')").fetchone()
            source.execute("DETACH DATABASE secured")
        with closing(connect(staged, key, readonly=True)) as out:
            if verify(out) != count:
                raise RuntimeError('Количество заявок изменилось при переносе.')
        staged.chmod(0o600)
        os.utime(staged, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns))
        staged.replace(path)
