"""Local provisioning of additional panel accounts. Keep secrets out of process arguments."""
import json
from pathlib import Path
import re
import secrets

import pyotp
import vault

ROOT = Path(__file__).resolve().parent


def load(root=ROOT):
    path = root / 'data/accounts.enc'
    if not path.is_file():
        return {}
    return json.loads(vault.unseal(vault.master(root), 'accounts', path.read_text('ascii')))


def update(name, role, secret=None, root=ROOT):
    if not re.fullmatch('[a-z][a-z0-9_]{2,31}', name) or name in ('admin', 'moderator'):
        raise ValueError('Используйте 3–32 символа a–z, 0–9 и _. Первой должна быть буква.')
    key = vault.master(root)
    if key is None:
        raise ValueError('Сначала выполните защиту данных.')
    users = load(root)
    if role == 'delete':
        if name not in users:
            raise ValueError('Нет такого пользователя.')
        del users[name]
    elif role in ('admin', 'moderator') and secret and name not in users and len(users) < 12:
        users[name] = [role, secret]
    else:
        raise ValueError('Проверьте роль, уникальность имени и лимит 12 учётных записей.')
    payload = vault.seal(key, 'accounts', json.dumps(users))
    vault.atomic(root / 'data/accounts.enc', payload.encode('ascii'))


def credentials(root=ROOT):
    return {name: (role, secrets.token_urlsafe(18), otp)
            for name, (role, otp) in load(root).items()}


def main():
    name = input('Имя пользователя: ').strip()
    role = input('Роль admin, moderator или delete для удаления: ').strip()
    if role == 'delete':
        if input('Повторите имя для удаления: ').strip() == name:
            update(name, role)
        return
    secret = pyotp.random_base32()
    print('Добавьте этот ключ в приложение для кодов входа и сохраните его в тайне.', secret)
    if not pyotp.TOTP(secret).verify(input('Введите текущий код: ').strip()):
        raise ValueError('Неверный код.')
    update(name, role, secret)
    print('Учётная запись создана. Пароль появится при запуске панели.')


if __name__ == '__main__':
    main()
