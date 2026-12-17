import stability
"""Локальные показатели процесса и проверенные снимки SQLite."""
import asyncio
import hashlib
import json
import logging
import math
import sqlite3
import vault
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import psutil

DATA = Path(__file__).resolve().parent / "data"
STATUS = DATA / "status.json"
log = logging.getLogger("verify.monitor")


def snapshot(store, root, now, force=False):
    key = hashlib.sha256(str(store.path.resolve()).encode()).hexdigest()[:16]
    folder = root / "backups" / key
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    copies = sorted(folder.glob("snapshot-????????T??????Z.sqlite3"))
    if not force and copies and 0 <= now - copies[-1].stat().st_mtime < 86400:
        return copies[-1].stat().st_mtime
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = folder / f"snapshot-{stamp}.sqlite3"
    with TemporaryDirectory(dir=folder) as tmp:
        staged = Path(tmp) / "copy.db"
        with store.open() as src, closing(vault.connect(staged, store.key)) as out:
            src.backup(out, pages=128)
            if [r[0] for r in out.execute("PRAGMA quick_check")] != ["ok"]:
                raise sqlite3.DatabaseError("Ошибка проверки снимка")
        staged.chmod(0o600)
        staged.replace(dest)
    for old in sorted(folder.glob("snapshot-????????T??????Z.sqlite3"))[:-7]:
        old.unlink(missing_ok=True)
    return dest.stat().st_mtime


def counts(store, guild):
    with store.open() as db:
        return dict(db.execute(
            "SELECT status, COUNT(*) FROM requests WHERE guild_id=? GROUP BY status", (guild,)
        ))


def process_identity(process):
    if psutil.LINUX:
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        start = Path(f'/proc/{process.pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
        return boot + '/' + start
    return str(process.create_time())


def read_status(path=STATUS):
    try:
        data = json.loads(path.read_text(encoding="utf8"))
        if abs(time.time() - data["updated"]) < 20 and process_identity(psutil.Process(data["pid"])) == data["identity"]:
            return data
    except (OSError, ValueError, TypeError, KeyError, psutil.Error):
        pass
    return {}


def write_status(data):
    DATA.mkdir(exist_ok=True)
    tmp = STATUS.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf8")
    tmp.replace(STATUS)


async def monitor(client):
    process = psutil.Process()
    process.cpu_percent()
    data = dict(pid=process.pid, born=process.create_time(), identity=process_identity(process))
    next_copy = next_counts = 0
    sampled = None
    while True:
        now = time.time()
        if now >= next_copy:
            try:
                data["backup"] = await asyncio.to_thread(snapshot, client.store, DATA, now)
                data["backup_error"] = False
                next_copy = min(now + 3600, data["backup"] + 86400)
            except Exception:
                log.exception("Ошибка создания резервной копии")
                data["backup_error"] = True
                next_copy = now + 300
        try:
            if now >= next_counts:
                data["guild_counts"] = {
                    str(g): await asyncio.to_thread(counts, client.store, g)
                    for g in client.servers
                }
                data["counts"] = data["guild_counts"][str(client.cfg.guild)]
                next_counts = now + 30
            latency = client.latency
            if client.is_ready():
                client.performance.add("gateway", latency)
            data["restarts"] = dict(client.failures)
            data["sweep_late"] = bool(client.is_ready() and client.last_sweep is not None
                                      and time.monotonic() - client.last_sweep > 180)
            data["performance"] = client.performance.snapshot()
            data.update(updated=time.time(), cpu=process.cpu_percent(),
                        ram=round(process.memory_info().rss / 1048576, 1),
                        online=client.is_ready() and any(w.started for w in client.servers.values()),
                        ping=round(latency * 1000) if client.is_ready() and math.isfinite(latency) else None)
            await asyncio.to_thread(write_status, data.copy())
            if sampled != int(now)//60:
                sampled = int(now)//60
                await client.store.run(stability.collect, client.store, data.copy(), len(asyncio.all_tasks()),
                                       client.disconnects, client.error_counter.total)
        except Exception:
            log.exception("Ошибка обновления показателей")
        await asyncio.sleep(5)
