import stability
import discord_catalog
"""Локальная панель управления одним процессом бота."""
import accounts
import admin_tools
import localize
import diagnostics
import time
import sqlite3
from monitoring import read_status
import vault
from sessions import Sessions, COOKIE, LIFETIME
from urllib.parse import parse_qsl
import re
import ipaddress
import secrets
import socket
import ssl
from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

import json
import logging
import os
import subprocess
import sys
import threading
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT = 8443
actions_lock = threading.Lock()


def lan_ip():
    configured = os.getenv("PANEL_IP")
    if configured:
        hosts = [configured]
    else:
        hosts = socket.gethostbyname_ex(socket.gethostname())[2]
        if not any(not ipaddress.ip_address(ip).is_loopback for ip in hosts):
            import psutil
            hosts = [a.address for group in psutil.net_if_addrs().values()
                     for a in group if a.family == socket.AF_INET]
    addresses = [ipaddress.IPv4Address(ip) for ip in hosts]
    for ip in addresses:
        if any(ip in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            return str(ip)
    sys.exit("Укажите локальный IPv4-адрес компьютера в переменной PANEL_IP.")


def create_identity(folder, ip, password):
    now = datetime.now(timezone.utc)
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Discord Panel Local CA")])
    root_key = ec.generate_private_key(ec.SECP256R1())
    root = (x509.CertificateBuilder().subject_name(issuer).issuer_name(issuer)
            .public_key(root_key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=730))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(root_key.public_key()), False)
            .sign(root_key, hashes.SHA256()))
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ip)]))
            .issuer_name(issuer).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=365))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), True)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()), False)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip))]), False)
            .sign(root_key, hashes.SHA256()))
    (folder / "panel-ca.cer").write_bytes(root.public_bytes(serialization.Encoding.DER))
    (folder / "server.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "server.key").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.BestAvailableEncryption(password)))


def configure_tls(ip):
    password = vault.derive(vault.master(ROOT), 'tls').hex().encode()
    folder = ROOT / "data" / "tls"
    folder.parent.mkdir(exist_ok=True)
    if not folder.exists():
        with TemporaryDirectory(dir=folder.parent) as tmp:
            staged = Path(tmp) / "tls"
            staged.mkdir(mode=0o700)
            create_identity(staged, ip, password)
            try:
                staged.rename(folder)
            except OSError:
                if not folder.is_dir():
                    raise
    cert = x509.load_pem_x509_certificate((folder / "server.pem").read_bytes())
    addresses = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    if (ipaddress.ip_address(ip) not in addresses.get_values_for_type(x509.IPAddress)
            or datetime.now(timezone.utc) >= cert.not_valid_after_utc):
        sys.exit("IP изменился или сертификат истёк. Для замены сертификата см. README.")
    remaining = (cert.not_valid_after_utc - datetime.now(timezone.utc)).days
    if remaining <= 30:
        print(f"До истечения сертификата осталось дней: {remaining}. См. SECURITY-RU.md.")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(folder / "server.pem"), str(folder / "server.key"), password=password)
    return context, cert.fingerprint(hashes.SHA256()).hex(':').upper()


process = None
reader = None
lines = deque(maxlen=400)
log_index = 0
lock = threading.Lock()
logger = logging.getLogger("panel")


class EncryptedLog(logging.Formatter):
    def __init__(self, key):
        super().__init__()
        self.key = key

    def format(self, entry):
        return vault.seal(self.key, 'log', entry.getMessage())


def record(line):
    global log_index
    line = re.sub(r'https?://\S+|[\w.-]{32,}', '[скрыто]', line)[:1000]
    with lock:
        log_index += 1
        lines.append(line)
        logger.info("%s", line)


def read_output(child):
    with child.stdout as stream:
        for line in stream:
            record(line.rstrip())
    record(f"Процесс завершён. Код выхода: {child.wait()}")


# Local opt-in for this VM. Never control an unrelated unit or PID.
def service_state():
    if not sys.platform.startswith("linux") or not (ROOT / "data/managed-service").exists():
        return None
    result = subprocess.run(
        ["systemctl", "--user", "show", "verify-bot.service", "-p",
         "WorkingDirectory,MainPID,ActiveState,Transient,LoadState"],
        capture_output=True, text=True, timeout=4)
    info = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if info.get("LoadState") == "not-found":
        return 0
    if (result.returncode or info.get("WorkingDirectory") != str(ROOT)
            or info.get("Transient") != "yes"):
        raise OSError("Невозможно подтвердить принадлежность службы")
    return int(info["MainPID"]) or -1


def control_service(pid, launch):
    if launch:
        if pid or read_status():
            raise OSError("Бот уже работает или перезапускается")
        cmd = ["systemd-run", "--user", "--unit=verify-bot",
               "--working-directory=" + str(ROOT), "--property=Restart=on-failure",
               "--property=RestartSec=10", "--property=UMask=0077",
               sys.executable, "-u", str(ROOT / "bot.py")]
    else:
        if pid <= 0 or read_status().get("pid") != pid:
            raise OSError("Не удалось подтвердить процесс бота")
        cmd = ["systemctl", "--user", "stop", "verify-bot.service"]
    subprocess.run(cmd, check=True, capture_output=True, timeout=12)
    record("Служба бота запущена." if launch else "Служба бота остановлена.")


def restart():
    pid = service_state()
    if pid is None:
        if process is None or process.poll() is not None:
            raise OSError("Бот не запущен панелью")
        stop()
        start()
    else:
        if pid <= 0 or read_status().get("pid") != pid:
            raise OSError("Не удалось подтвердить процесс бота")
        subprocess.run(["systemctl", "--user", "restart", "verify-bot.service"],
                       check=True, timeout=12, capture_output=True)
    record("Бот перезапущен.")


def start():
    global process, reader
    if process is not None and process.poll() is None:
        return
    if reader:
        reader.join()
    process = subprocess.Popen(
        [sys.executable, "-u", str(ROOT / "bot.py"), "--panel-child"], cwd=ROOT,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
    )
    record(f"Запущен процесс бота, PID {process.pid}.")
    reader = threading.Thread(target=read_output, args=(process,), daemon=True)
    reader.start()


def stop():
    if process and process.poll() is None:
        try:
            process.stdin.write("stop\n")
            process.stdin.close()
        except (OSError, ValueError):
            process.terminate()
        try:
            process.wait(timeout=9)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    if reader:
        reader.join()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    server_version = "VerifyPanel"
    sys_version = ""
    timeout = 12

    def respond(self, code, body, kind="text/plain", cookie=None):
        nonce = secrets.token_urlsafe(20)
        if kind == "text/html":
            if "ui=en" in self.headers.get("Cookie", "").split("; "):
                body = localize.english(body)
            body = body.replace("<script>", f'<script nonce="{nonce}">').replace(
                "<style>", f'<style nonce="{nonce}">')
        data = body.encode("utf-8")
        self.send_response(code)
        if cookie is not None:
            age = LIFETIME if cookie else 0
            self.send_header("Set-Cookie", f"{COOKIE}={cookie}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={age}")
            self.send_header("Location", "/")
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Content-Security-Policy",
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def login_page(self, code=200):
        msg = {401: "Проверьте данные входа и код.", 429: "Повторите через минуту."}.get(code, "")
        page = (ROOT / "login.html").read_text("utf8").replace("MESSAGE", msg)
        return self.respond(code, page.replace("OTPHIDDEN", "" if self.server.auth.otp or self.server.auth.extra else "hidden"), "text/html")

    def authorized(self):
        self.role = self.server.auth.check(self.headers.get("Cookie", ""), self.client_address[0],
            self.command == "POST" and self.path == "/logout",
            touch=self.path != "/status" or self.headers.get("X-Active") == "1")
        return bool(self.role)

    def do_GET(self):
        if self.headers.get("Host") != self.server.panel_host:
            return self.respond(403, "Доступ запрещён")
        if not self.authorized():
            if self.path == "/":
                return self.login_page()
            return self.respond(401, "Войдите в панель")
        if self.path == "/":
            return self.respond(200, (ROOT / "panel.html").read_text("utf-8"), "text/html")
        guild = self.headers.get("X-Guild", "")
        if self.path == "/guilds" and self.role != "admin":
            return self.respond(200, "[]", "application/json")
        if guild and self.role != "admin":
            return self.respond(403, "Доступ запрещён")
        if self.role != "admin" and self.path not in ("/status","/history","/queue","/members","/moderators","/analytics/1","/analytics/7","/analytics/30","/comparison/1","/comparison/7","/comparison/30"):
            return self.respond(403,"Требуется администратор.")
        if self.path == "/catalog":
            if not read_status().get("online"):
                return self.respond(503, "Запустите бота для выбора ролей и каналов.")
            try:
                profile = admin_tools.selected(guild)
                result = discord_catalog.request(ROOT, profile['GUILD_ID'])
                return self.respond(200, json.dumps(result), "application/json")
            except (OSError, ValueError, KeyError, RuntimeError):
                return self.respond(503, "Список недоступен. Проверьте подключение бота.")
        if self.path == "/sessions":
            return self.respond(200,json.dumps(self.server.auth.overview()),"application/json")
        read = {"/stability": stability.report, "/support": diagnostics.support_report, "/guilds": admin_tools.servers,
                "/settings": lambda: admin_tools.settings(guild),
                "/previous": lambda: admin_tools.previous(guild),
                "/history": lambda: admin_tools.decisions(guild),
                "/events": admin_tools.events}.get(self.path)
        if self.path in ("/queue","/members","/moderators"):
            read = lambda: admin_tools.report_data(self.path[1:], guild)
        if self.path in ("/analytics/1","/analytics/7","/analytics/30"):
            read = lambda: admin_tools.analytics(self.path.split("/")[-1], guild)
        if self.path in ("/comparison/1","/comparison/7","/comparison/30"):
            read = lambda: admin_tools.comparison(self.path.split("/")[-1], guild)
        if read:
            try:
                return self.respond(200, json.dumps(read(), ensure_ascii=False), "application/json")
            except (OSError, sqlite3.Error, vault.cipher.Error, ValueError, KeyError):
                return self.respond(503, "Данные временно недоступны")
        if self.path == "/status":
            running = process is not None and process.poll() is None
            metrics = read_status().copy()
            by_server = metrics.pop("guild_counts", {})
            if guild and by_server:
                metrics["counts"] = by_server.get(guild, {})
            try:
                pid = service_state()
            except (OSError, subprocess.SubprocessError):
                return self.respond(503, "Служба недоступна")
            external = bool(metrics) and not running and metrics["pid"] != pid
            running = running or bool(pid)
            if pid and metrics.get("pid") != pid:
                external = True
            with lock:
                cursor = self.headers.get("X-Log-Cursor", "")
                offset = int(cursor) if re.fullmatch("[0-9]{1,16}",cursor) else -1
                end = log_index
                reset = offset < 0 or offset > end or end-offset > len(lines)
                history = list(lines) if reset else list(lines)[len(lines)-(end-offset):]
            return self.respond(200, json.dumps(dict(role=self.role,managed=pid is not None, running=running or external, external=external, metrics=metrics, cursor=end, reset=reset, lines=history if self.role=="admin" else []), ensure_ascii=False), "application/json")
        self.respond(404, "Страница не найдена")

    def do_POST(self):
        if (self.headers.get("Host") != self.server.panel_host or
                self.headers.get("Origin") != "https://" + self.server.panel_host):
            return self.respond(403, "Доступ запрещён")
        if self.path == "/login":
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 1024 or self.headers.get_content_type() != "application/x-www-form-urlencoded":
                    return self.respond(400, "Ошибка формы")
                form = dict(parse_qsl(self.rfile.read(size).decode(), max_num_fields=3))
                code, cookie = self.server.auth.login(self.client_address[0], form)
            except ValueError:
                return self.respond(400, "Ошибка формы")
            if code != 429:
                record(f"{datetime.now(timezone.utc).isoformat()} • {self.client_address[0]} • " +
                       ("Вход выполнен • " + form["username"] if cookie else "Неудачная попытка входа"))
            if not cookie:
                return self.login_page(code)
            return self.respond(303, "", cookie=cookie)
        if not self.authorized():
            return self.respond(401, "Войдите в панель")
        if self.path == "/logout":
            return self.respond(303, "", cookie="")
        if self.role != "admin":
            return self.respond(403,"Требуется администратор.")
        if re.fullmatch("/revoke/[a-f0-9]{16}", self.path):
            if not self.server.auth.revoke(self.path.split("/")[-1]):
                return self.respond(404,"Сессия завершена")
            record(f"Сессия завершена администратором с {self.client_address[0]}")
            return self.respond(200,"OK")
        if self.path in ("/diagnostics", "/latest"):
            try:
                with actions_lock:
                    if self.path == "/latest":
                        return self.respond(200, diagnostics.latest())
                    if read_status().get("online"):
                        trigger = diagnostics.DATA / "health.request"
                        trigger.touch()
                        previous = diagnostics.DATA / "health.json"
                        stamp = previous.stat().st_mtime_ns if previous.exists() else 0
                        for _ in range(50):
                            if previous.exists() and previous.stat().st_mtime_ns > stamp:
                                break
                            time.sleep(.1)
                    report = diagnostics.local()
                return self.respond(200, json.dumps(report), "application/json")
            except Exception:
                return self.respond(503, "Проверка недоступна")
        if self.path in ("/backup", "/check-backup"):
            try:
                with actions_lock:
                    message = admin_tools.backup_now(self.path == "/backup")
                record(f"{self.client_address[0]} • {message}")
                return self.respond(200,message)
            except Exception:
                return self.respond(503,"Не удалось проверить копию. Проверьте базу и ключ.")
        if self.path in ("/settings", "/check-routing"):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 8192 or self.headers.get_content_type() != "application/json":
                    return self.respond(400, "Неверный формат настроек")
                values = json.loads(self.rfile.read(size))
                with actions_lock:
                    if self.server.closing:
                        return self.respond(503, "Панель закрывается")
                    guild = self.headers.get("X-Guild")
                    checking = self.path == "/check-routing"
                    admin_tools.check_routing(values, guild, checking)
                    if checking:
                        return self.respond(200, "Роли, каналы и права проверены.")
                    admin_tools.save(values, guild)
                record("Настройки сохранены. Требуется перезапуск бота.")
                return self.respond(200, "Сохранено. Примените настройки перезапуском бота.")
            except ValueError as error:
                return self.respond(400, str(error))
            except OSError:
                return self.respond(500, "Ошибка сохранения настроек")
        action = {"/start": start, "/stop": stop, "/restart": restart}.get(self.path)
        if not action:
            return self.respond(404, "Действие не найдено")
        try:
            with actions_lock:
                if self.server.closing:
                    return self.respond(503, "Панель закрывается")
                if action is start and read_status():
                    return self.respond(409, "Бот уже работает")
                pid = service_state()
                if pid is None or action is restart:
                    action()
                else:
                    control_service(pid, action is start)
        except (OSError, subprocess.SubprocessError) as error:
            record(f"Ошибка управления процессом: {error}")
            return self.respond(500, "Ошибка управления процессом")
        record(f"{datetime.now(timezone.utc).isoformat()} • {self.client_address[0]} • {self.path}")
        self.respond(200, "Готово")


class PanelServer(ThreadingHTTPServer):
    slots = threading.BoundedSemaphore(32)
    allowed = set()

    def verify_request(self, request, client_address):
        return not self.allowed or client_address[0] in self.allowed

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        error = sys.exc_info()[1]
        if isinstance(error, ssl.SSLError) and error.reason in {
            "SSLV3_ALERT_CERTIFICATE_UNKNOWN", "TLSV1_ALERT_UNKNOWN_CA",
            "SSLV3_ALERT_BAD_CERTIFICATE",
        }:
            return
        super().handle_error(request, client_address)

    def service_actions(self):
        super().service_actions()
        if not sys.stdin or not sys.stdin.isatty():
            return
        if os.name == "nt":
            import msvcrt
            if msvcrt.kbhit() and msvcrt.getwch() == "\r":
                self.show_login()
        else:
            import select
            if select.select([sys.stdin], [], [], 0)[0] and sys.stdin.readline():
                self.show_login()


def main():
    key = vault.master(ROOT)
    if not key:
        sys.exit("Выполните protect.py перед запуском.")
    otp_file = ROOT / "data/otp.enc"
    otp = vault.unseal(key, "otp", otp_file.read_text("ascii")) if otp_file.exists() else None
    ip = lan_ip()
    url = f"https://{ip}:{PORT}"
    context, fingerprint = configure_tls(ip)
    password = secrets.token_urlsafe(18)
    try:
        server = PanelServer((ip, PORT), Handler)
    except OSError:
        sys.exit(f"Не удалось открыть {url}. Проверьте, не запущена ли панель.")
    with server:
        server.closing = False
        server.panel_host = f"{ip}:{PORT}"
        config = admin_tools.config()
        addresses = config.get("PANEL_ALLOW") or ""
        if addresses.strip():
            server.allowed = {str(ipaddress.IPv4Address(a.strip())) for a in addresses.split(",")} | {ip}
        moderator = secrets.token_urlsafe(18) if config.get("PANEL_MODERATOR")=="1" and not otp else None
        extra = accounts.credentials(ROOT)
        server.auth = Sessions(password, otp, moderator, extra)
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        def show_login():
            for name, (role, pw, _) in extra.items():
                print(f"{name} ({role}) • {pw}", flush=True)
            if moderator:
                print(f"moderator • {moderator}",flush=True)
            print(f"Адрес: {url}\nПользователь: admin\nПароль: {password}\n"
                  f"Отпечаток сертификата SHA-256: {fingerprint}\n"
                  "Нажмите Enter в этом окне, чтобы снова показать данные входа.", flush=True)

        server.show_login = show_login
        show_login()
        path = ROOT / "data" / "bot.log"
        path.parent.mkdir(exist_ok=True)
        if path.exists():
            with path.open(encoding="utf-8", errors="replace") as previous:
                for line in deque(previous, maxlen=400):
                    try:
                        lines.append(vault.unseal(key, "log", line.strip()))
                    except Exception:
                        lines.append("Не удалось прочитать запись журнала.")
        sink = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        sink.setFormatter(EncryptedLog(key))
        logger.addHandler(sink)
        logger.setLevel(logging.INFO)
        try:
            print(f"Панель открыта по адресу {url}. Для завершения нажмите Ctrl+C.", flush=True)
            webbrowser.open(url)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            with actions_lock:
                server.closing = True
                stop()
            logger.removeHandler(sink)
            sink.close()


if __name__ == "__main__":
    main()



