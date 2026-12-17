"""Minute samples in SQLCipher, without user identifiers or message contents."""
from contextlib import closing
import logging
import json
import time

import vault

WINDOW = 7 * 86400
PERIODS = (1, 6, 24, 72, 168)


class ErrorCounter(logging.Handler):
    def __init__(self):
        super().__init__(logging.ERROR)
        self.total = 0

    def emit(self, record):
        self.total += 1


def collect(store, metrics, tasks, disconnects, errors):
    stamp = int(time.time()) // 60 * 60
    record = {key: metrics.get(key) for key in (
        "online", "cpu", "ram", "ping", "backup_error", "sweep_late", "born", "backup")}
    record.update(tasks=tasks, disconnects=disconnects, errors=errors,
                  db_mib=round(store.path.stat().st_size/1048576, 2))
    for name, values in metrics["performance"].items():
        record[name+"_p95"] = values['p95']
    with store.open() as db:
        record["stuck"] = db.execute("""SELECT count(*) FROM requests
            WHERE status IN ('sending','approving') AND changed_at<unixepoch()-300""").fetchone()[0]
        db.execute("INSERT OR REPLACE INTO stability VALUES(?,?)", (stamp,json.dumps(record)))
        db.execute("DELETE FROM stability WHERE stamp<=?", (stamp-WINDOW,))


def summarize(samples, now):
    current = int(now)//60*60
    result = []
    for hours in PERIODS:
        rows = [(stamp, data) for stamp,data in samples if current-hours*3600 < stamp <= current]
        if not rows:
            continue
        values = [data for _,data in rows]
        def peak(name):
            return max((r[name] for r in values if r.get(name) is not None),default=None)
        def increments(name):
            total = 0
            for before,after in zip(values, values[1:]):
                previous = before[name] if before['born']==after['born'] else 0
                total += max(0,after[name]-previous)
            return total
        result.append(dict(hours=hours, samples=len(rows), missing=hours*60-len(rows),
                           first=rows[0][0], last=rows[-1][0],
                           online=sum(bool(r['online']) for r in values),
                           cpu_max=peak('cpu'), ram_max=peak('ram'), ram_start=values[0]['ram'],
                           ram_end=values[-1]['ram'], gateway_max=peak('ping'),
                           tasks_max=peak('tasks'), db_mib=values[-1]['db_mib'],
                           disconnects=increments('disconnects'), errors=increments('errors'),
                           backup_errors=sum(bool(r['backup_error']) for r in values),
                           latest_backup=values[-1]['backup'], stuck_max=peak('stuck'),
                           late=sum(bool(r['sweep_late']) for r in values),
                           p95_max={k:peak(k) for k in sorted({k for r in values for k in r if k.endswith('_p95')})}))
    return result


def report():
    import admin_tools
    root = admin_tools.ROOT
    path = root / (admin_tools.config().get('DATABASE_PATH') or 'data/verify.sqlite3')
    if not path.is_file():
        return []
    with closing(vault.connect(path, vault.master(root), readonly=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='stability'").fetchone():
            return []
        rows = [(stamp,json.loads(body)) for stamp,body in db.execute(
            "SELECT stamp,body FROM stability ORDER BY stamp DESC LIMIT 10080")]
    return summarize(rows[::-1], time.time())
