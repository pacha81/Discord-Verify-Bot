import discord_catalog
import guilds
import json
import vault
import logging
import os
import re
import sqlite3
from collections import deque
from contextlib import closing
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import dotenv_values, set_key
from cryptography.exceptions import InvalidTag

ROOT = Path(__file__).resolve().parent
FIELDS = ('VERIFY_MODE', 'MAIN_VOICE_CHANNEL_ID', 'WAITING_VOICE_CHANNEL_ID',
          'REMINDER_VOICE_CHANNEL_ID', 'UPLOAD_LIMIT')


LIMITS = {"MIN_ACCOUNT_DAYS": "0", "MIN_SERVER_MINUTES": "0", "QUEUE_LIMIT": "20",
          "AWAIT_MINUTES": "1440", "REAPPLY_SECONDS": "0", "ALERT_MINUTES": "0",
          "AUDIO_RETENTION_HOURS": "0", "HISTORY_DAYS": "0"}
TEXT_FIELDS = ("HELP_TEXT", "REJECT_TEXT", "APPROVE_TEXT", "REVIEW_TITLE", "REJECTION_HINT")
FIELDS += tuple(LIMITS) + TEXT_FIELDS + discord_catalog.ROLES + ('MODERATION_CHANNEL_ID',)


def config():
    return dotenv_values(ROOT / '.env', interpolate=False)


def servers():
    primary = config().get('GUILD_ID')
    return [primary, *guilds.extras(primary, ROOT)] if primary else []


def selected(guild):
    cfg = config()
    if not guild or guild == cfg.get('GUILD_ID'):
        return cfg
    profile = guilds.extras(cfg.get('GUILD_ID'), ROOT).get(guild)
    if profile is None:
        raise ValueError('Сервер не настроен.')
    return dict(profile, DATABASE_PATH=cfg.get('DATABASE_PATH'))


def settings(guild=None):
    values = selected(guild)
    return {key: values.get(key) or {'VERIFY_MODE': 'self_join', 'UPLOAD_LIMIT': '3', **LIMITS}.get(key, '')
            for key in FIELDS}


def previous(guild=None):
    profile = selected(guild).get("GUILD_ID")
    if not profile or not re.fullmatch("[0-9]{1,19}", profile):
        raise ValueError("Проверьте GUILD_ID.")
    path = ROOT / "data" / f"settings-{profile}.enc"
    if not path.exists():
        raise ValueError("Предыдущие настройки не найдены.")
    try:
        return json.loads(vault.unseal(vault.master(ROOT), "settings/"+profile, path.read_text("ascii")))
    except InvalidTag:
        raise ValueError("Копия настроек повреждена.") from None


def save(values, guild=None):
    if not isinstance(values, dict) or set(values) != set(FIELDS):
        raise ValueError('Неверный набор настроек.')
    if any(not isinstance(v, str) for v in values.values()):
        raise ValueError('Ожидались текстовые значения.')
    for field in (*discord_catalog.ROLES, 'MODERATION_CHANNEL_ID'):
        if values[field] and not re.fullmatch('[1-9][0-9]{0,18}', values[field]):
            raise ValueError('Проверьте ID роли или канала.')
    for field in LIMITS:
        if not re.fullmatch(r"[0-9]{1,7}", values[field]) or not (int(field=="QUEUE_LIMIT") <= int(values[field]) <= 1000000):
            raise ValueError("Проверьте ограничение " + field)
    for field in TEXT_FIELDS:
        value = values[field]
        if len(value) > (100 if field == "REJECTION_HINT" else 250) or not value.isprintable() or "$" in value or chr(92) in value:
            raise ValueError("Проверьте текст " + field)
    mode = values['VERIFY_MODE']
    if mode not in ('waiting_room', 'self_join'):
        raise ValueError('Выберите режим проверки.')
    if values['UPLOAD_LIMIT'] not in ('1', '2', '3', '4', '5'):
        raise ValueError('Допустимо от 1 до 5 загрузок.')
    for key in FIELDS[1:4]:
        value = values[key]
        if not value and (key == FIELDS[3] or (key == FIELDS[2] and mode == 'self_join')):
            continue
        if not re.fullmatch('[1-9][0-9]{0,18}', value) or int(value) >= 2**63:
            raise ValueError('Проверьте ID голосовых каналов.')
    if mode == 'waiting_room' and values[FIELDS[1]] == values[FIELDS[2]]:
        raise ValueError('Выберите разные каналы ожидания и назначения.')
    profile = selected(guild).get("GUILD_ID")
    key_bytes = vault.master(ROOT)
    if key_bytes and profile and re.fullmatch("[0-9]{1,19}", profile):
        current = settings(guild)
        if current != values:
            sealed = vault.seal(key_bytes, "settings/"+profile, json.dumps(current))
            vault.atomic(ROOT / "data" / f"settings-{profile}.enc", sealed.encode("ascii"))
    if guild and guild != (primary := config().get('GUILD_ID')):
        path = ROOT / 'data' / 'servers.json'
        original = path.read_bytes()
        profiles = guilds.extras(primary, ROOT)
        if guild not in profiles:
            raise ValueError('Сервер не настроен.')
        profiles[guild].update(values)
        if path.read_bytes() != original:
            raise ValueError('Настройки изменились. Обновите страницу.')
        vault.atomic(path, json.dumps(list(profiles.values()), ensure_ascii=False, indent=2).encode())
        return
    path = ROOT / '.env'
    original = path.read_bytes()
    with TemporaryDirectory(dir=ROOT) as tmp:
        staged = Path(tmp) / '.env'
        staged.write_bytes(original)
        for key, value in values.items():
            set_key(str(staged), key, value, quote_mode='always' if key in TEXT_FIELDS else 'never')
        staged.chmod(0o600)
        if original != path.read_bytes():
            raise ValueError('Настройки изменились. Обновите страницу.')
        staged.replace(path)


def decisions(guild=None):
    cfg = selected(guild)
    path = ROOT / (cfg.get('DATABASE_PATH') or 'data/verify.sqlite3')
    if not path.is_file():
        return []
    with closing(vault.connect(path, vault.master(ROOT), readonly=True)) as db:
        date = 'decided_at' if 'decided_at' in {r[1] for r in db.execute('pragma table_info(requests)')} else 'NULL'
        rows = db.execute(f"""SELECT id, CAST(user_id AS TEXT) AS member,
            CAST(moderator_id AS TEXT) AS moderator, status, reason, {date} AS stamp
            FROM requests WHERE guild_id=? AND status IN ('approved','rejected')
            ORDER BY stamp DESC, id DESC LIMIT 100""", (int(cfg['GUILD_ID']),))
        return [dict(r) for r in rows]


class EventFormatter(logging.Formatter):
    def format(self, record):
        text = record.getMessage().splitlines()
        message = text[0] if text else ''
        token = os.environ.get('DISCORD_TOKEN', '').strip()
        if token:
            message = message.replace(token, '[скрыто]')
        message = re.sub(r'https?://\S+|[\w.-]{32,}', '[скрыто]', message)
        text = json.dumps(dict(time=datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
                               level=record.levelname, source=record.name, message=message[:400]),
                          ensure_ascii=False)
        key = getattr(self, "key", None)
        return vault.seal(key, "log", text) if key else text


def enable_events():
    folder = ROOT / 'data'
    folder.mkdir(mode=0o700, exist_ok=True)
    sink = RotatingFileHandler(folder / 'events.jsonl', maxBytes=500000, backupCount=2, encoding='utf8')
    sink.setLevel(logging.INFO)
    sink.addFilter(lambda record: record.levelno >= logging.WARNING or record.name == 'verify.undo')
    formatter = EventFormatter()
    formatter.key = vault.master(ROOT)
    sink.setFormatter(formatter)
    logging.getLogger().addHandler(sink)


def events():
    items = deque(maxlen=200)
    for name in ('events.jsonl.2', 'events.jsonl.1', 'events.jsonl'):
        try:
            with (ROOT / 'data' / name).open(encoding='utf8') as stream:
                items.extend(stream)
        except FileNotFoundError:
            continue
    result = []
    key = vault.master(ROOT)
    for line in reversed(items):
        try:
            if key:
                line = vault.unseal(key, "log", line.strip())
            result.append(json.loads(line))
        except (ValueError, InvalidTag):
            continue
    return result


def report_data(section, guild=None):
    cfg = selected(guild)
    path = ROOT / (cfg.get('DATABASE_PATH') or 'data/verify.sqlite3')
    if not path.is_file():
        return []
    guild = int(cfg['GUILD_ID'])
    with closing(vault.connect(path,vault.master(ROOT),readonly=True)) as db:
        if section == 'queue':
            return [[r[0], str(r[1]), str(r[2] or '—'), max(0,r[3]),
                     f'https://discord.com/channels/{guild}/{r[4]}/{r[5]}']
                    for r in db.execute("""SELECT id,user_id,CASE WHEN lease>unixepoch() THEN owner END,
                        (unixepoch()-changed_at)/60,channel_id,message_id FROM requests
                        WHERE guild_id=? AND status='pending' ORDER BY changed_at LIMIT 100""",(guild,))]
        column = {'members':'user_id','moderators':'moderator_id'}[section]
        return [[str(r[0]),r[1],r[2],r[3]] for r in db.execute(f"""
            SELECT {column},count(*),sum(status='approved'),sum(status='rejected')
            FROM requests WHERE guild_id=? AND status IN ('approved','rejected')
            AND {column} IS NOT NULL GROUP BY {column} ORDER BY count(*) DESC LIMIT 100""",(guild,))]


def analytics(period, guild=None):
    """Group completed decisions by UTC hour/day. Exclude unknown submission times."""
    import time
    period = int(period)
    if period not in (1, 7, 30):
        raise ValueError("Некорректный период")
    step = 3600 if period == 1 else 86400
    size = 24 if period == 1 else period
    start = int(time.time()) // step * step - (size-1)*step
    cfg = selected(guild)
    path = ROOT / (cfg.get("DATABASE_PATH") or "data/verify.sqlite3")
    bins = [[start+i*step, 0, 0, None] for i in range(size)]
    if not path.exists():
        return bins
    with closing(vault.connect(path, vault.master(ROOT), readonly=True)) as db:
        for row in db.execute("""SELECT (unixepoch(decided_at)-?)/?,sum(status='approved'),
                 sum(status='rejected'), round(avg(CASE WHEN created_at<=unixepoch(decided_at)
                 THEN (unixepoch(decided_at)-created_at)/60.0 END),1)
                 FROM requests WHERE guild_id=? AND status IN ('approved','rejected')
                 AND unixepoch(decided_at)>=? AND unixepoch(decided_at)<? GROUP BY 1""",
                 (start,step,int(cfg["GUILD_ID"]),start,start+size*step)):
            bins[row[0]][1:] = list(row)[1:]
    return bins


def backup_now(create):
    from datetime import datetime
    import hashlib
    import time
    import monitoring
    from storage import Requests
    cfg = config()
    db = (ROOT / (cfg.get('DATABASE_PATH') or 'data/verify.sqlite3')).resolve()
    key = vault.master(ROOT)
    if not key or not db.is_file():
        raise ValueError('База недоступна')
    folder = ROOT / 'data' / 'backups' / hashlib.sha256(str(db).encode()).hexdigest()[:16]
    if create:
        monitoring.snapshot(Requests(db,key),ROOT/'data',time.time(),force=True)
    copies = sorted(folder.glob('snapshot-????????T??????Z.sqlite3'))
    if not copies:
        return 'Копий пока нет.'
    if create:
        with closing(vault.connect(copies[-1],key,readonly=True)) as con:
            vault.verify(con)
    else:
        import shutil
        with TemporaryDirectory(dir=folder) as tmp:
            restored = Path(tmp) / 'restore.sqlite3'
            shutil.copyfile(copies[-1], restored)
            with closing(vault.connect(restored,key)) as con:
                vault.verify(con)
                con.execute("BEGIN IMMEDIATE")
                con.execute("CREATE TABLE restore_probe_39 (id INTEGER)")
                con.rollback()
    return 'Копия проверена • '+copies[-1].name


def comparison(period, guild=None):
    """Compare equal UTC intervals, including the elapsed portion of today's bin."""
    import time
    days = int(period)
    if days not in (1, 7, 30):
        raise ValueError('Недопустимый период')
    cfg = selected(guild)
    path = ROOT / (cfg.get('DATABASE_PATH') or 'data/verify.sqlite3')
    if not path.is_file():
        return []
    step = 3600 if days == 1 else 86400
    end = int(time.time()) + 1
    start = (end-1)//step*step - days*86400 + step
    with closing(vault.connect(path,vault.master(ROOT),readonly=True)) as db:
        result = []
        for offset in (0, days*86400):
            row = db.execute("""SELECT count(*),coalesce(sum(status='approved'),0),
                round(avg(CASE WHEN created_at<=unixepoch(decided_at)
                  THEN (unixepoch(decided_at)-created_at)/60.0 END),1)
                FROM requests WHERE guild_id=? AND status IN ('approved','rejected')
                AND unixepoch(decided_at)>=? AND unixepoch(decided_at)<?""",
                (int(cfg['GUILD_ID']),start-offset,end-offset)).fetchone()
            result.append(list(row))
        return result

def check_routing(values, guild, force=False):
    if not isinstance(values, dict) or set(values) != set(FIELDS) or not all(
            isinstance(v,str) for v in values.values()):
        raise ValueError('Неверный формат настроек. Обновите страницу.')
    current = settings(guild)
    if force or any(values[k] != current[k] for k in discord_catalog.ROUTING):
        from monitoring import read_status
        if not read_status().get('online'):
            raise ValueError('Для проверки ролей и каналов запустите бота.')
        selected_ids = {k: values[k] for k in discord_catalog.ROUTING}
        discord_catalog.request(ROOT, selected(guild)['GUILD_ID'], selected_ids)
