"""On-demand checks. No tokens, message text or account IDs in reports."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time
from urllib.request import Request, urlopen

from cryptography import x509
import vault

ROOT=Path(__file__).resolve().parent
DATA=ROOT/'data'


def latest():
    current=(ROOT/'VERSION').read_text().strip()
    request=Request('https://api.github.com/repos/pacha81/Discord-Verify-Bot/releases/latest',
                    headers={'Accept':'application/vnd.github+json','User-Agent':'Discord-Verify-Bot'})
    with urlopen(request,timeout=6) as response:
        tag=json.loads(response.read(500000))['tag_name']
    if not re.fullmatch(r'v[0-9]+(?:\.[0-9]+){1,2}',tag):
        raise ValueError('Неверный формат версии')
    newer=tuple(map(int,tag[1:].split('.')))>tuple(map(int,current.split('.')))
    return f"v{current} · GitHub {tag} · "+('Есть обновление' if newer else 'Новее нет')


def local():
    import admin_tools
    import monitoring
    rows=[]
    def check(title,fn):
        try:
            rows.append([title,str(fn())])
        except Exception as err:
            rows.append([title,'Ошибка • '+type(err).__name__])
    def database():
        path=ROOT/(admin_tools.config().get('DATABASE_PATH') or 'data/verify.sqlite3')
        key=vault.master(ROOT)
        if not key:
            raise ValueError
        with closing(vault.connect(path,key,readonly=True)) as db:
            vault.verify(db)
            count=db.execute("""SELECT count(*) FROM requests WHERE guild_id=?
              AND status IN ('sending','approving') AND changed_at<unixepoch()-300""",
              (int(admin_tools.config()['GUILD_ID']),)).fetchone()[0]
            return f'SQLCipher OK · > 5 мин — {count}'
    def tls():
        cert=x509.load_pem_x509_certificate((DATA/'tls/server.pem').read_bytes())
        days=(cert.not_valid_after_utc-datetime.now(timezone.utc)).days
        return ('⚠ ' if days<=30 else '')+f'{days} дн.'
    check('HTTPS',tls)
    check('База',database)
    check('Копия',lambda: admin_tools.backup_now(False))
    check('Свободное место', lambda: str(support_report()['free_mib'])+' MiB')
    rows.append(['Discord','Онлайн' if monitoring.read_status().get('online') else 'Нет подключения'])
    report=DATA/'health.json'
    if report.exists() and 0 <= time.time()-report.stat().st_mtime < 150:
        check_data=json.loads(report.read_text())
        rows.extend(check_data)
    else:
        rows.append(['Права Discord','Ожидание проверки службой'])
    return rows


async def permissions(client):
    import discord
    cfg=client.cfg
    guild=client.get_guild(cfg.guild)
    if not guild or not guild.me:
        return [['Сервер','Недоступен']]
    rows=[]
    me=guild.me
    roles=[guild.get_role(v) for v in (cfg.required,cfg.verified)]
    valid=me.guild_permissions.manage_roles and all(r and not r.managed and me.top_role>r for r in roles)
    rows.append(['Управление ролями','OK' if valid and guild.get_role(cfg.moderator) else 'Проверьте роли'])
    try:
        await client.review_channel(guild)
        rows.append(['Канал заявок','OK'])
    except (ValueError,discord.DiscordException,OSError):
        rows.append(['Канал заявок','Нет доступа или нарушена приватность'])
    for label,channel_id in [('Основной канал',cfg.main),('Комната ожидания',cfg.waiting)]:
        if channel_id is None:
            continue
        channel=guild.get_channel(channel_id)
        good=isinstance(channel,discord.VoiceChannel)
        if good:
            rights=channel.permissions_for(me)
            good=rights.view_channel and (not cfg.waiting or rights.connect and rights.move_members)
        rows.append([label,'OK' if good else 'Проверьте права'])
    return rows


def support_report():
    """Build an allowlisted report. Never copy log lines, paths or Discord names."""
    import platform
    import shutil
    import monitoring
    status = monitoring.read_status()
    result = {
        "version": (ROOT/'VERSION').read_text().strip(),
        "python": platform.python_version(),
        "platform": platform.system(),
        "free_mib": shutil.disk_usage(DATA).free // 1048576,
        "connected": bool(status.get("online")),
        "backup_error": bool(status.get("backup_error")),
        "maintenance_late": bool(status.get("sweep_late")),
    }
    for metric in ("gateway", "api", "loop", "db"):
        value = status.get("performance", {}).get(metric, {}).get("p95")
        if type(value) in (int,float):
            result[metric+"_p95_ms"] = value
    return result
