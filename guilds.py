"""Local guild configuration. No credentials are accepted here."""
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parent
FIELDS = ('GUILD_ID', 'REQUIRED_ROLE_ID', 'VERIFIED_ROLE_ID', 'MODERATOR_ROLE_ID',
          'MODERATION_CHANNEL_ID', 'MAIN_VOICE_CHANNEL_ID', 'WAITING_VOICE_CHANNEL_ID',
          'REMINDER_VOICE_CHANNEL_ID', 'VERIFY_MODE', 'UPLOAD_LIMIT', 'QUEUE_LIMIT',
          'AWAIT_MINUTES', 'REAPPLY_SECONDS', 'ALERT_MINUTES', 'AUDIO_RETENTION_HOURS',
          'HISTORY_DAYS', 'APPROVE_TEXT', 'REJECT_TEXT', 'REVIEW_TITLE', 'HELP_TEXT',
          'REJECTION_HINT', 'MIN_ACCOUNT_DAYS', 'MIN_SERVER_MINUTES')


def extras(primary, root=ROOT):
    path = root / 'data' / 'servers.json'
    if not path.exists():
        return {}
    values = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(values, list):
        raise ValueError('servers.json должен содержать массив серверов.')
    result = {}
    primary = str(int(primary))
    for item in values:
        if not isinstance(item, dict) or set(item).difference(FIELDS):
            raise ValueError('В servers.json есть неизвестные параметры.')
        if any(type(value) not in (str, int) for value in item.values()):
            raise ValueError('В servers.json допустимы только строки и целые числа.')
        row = {k: str(v) for k, v in item.items()}
        for name in FIELDS[:6]:
            if not row.get(name,'').isascii() or not row[name].isdigit() or not 0<int(row[name])<2**63:
                raise ValueError(f'Проверьте {name} в servers.json')
        for key in FIELDS[9:16] + FIELDS[-2:]:
            if key in row and not (row[key].isascii() and row[key].isdigit() and int(row[key])<=1000000):
                raise ValueError(f'Некорректное число {key}')
        guild = str(int(row['GUILD_ID']))
        if guild in result or guild == primary:
            raise ValueError('Повтор GUILD_ID в servers.json')
        row['GUILD_ID'] = guild
        result[guild] = row
    return result
