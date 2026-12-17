import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import threading
import sqlite3
import vault
from contextlib import closing, contextmanager
from pathlib import Path


class Requests:
    def __init__(self, path: Path, key=None):
        self.key = key
        self.path = path
        self._local = threading.local()
        self._executor = None

    def _execute(self, method, *args, **kwargs):
        # This connection is created, used and closed on the same thread.
        if not hasattr(self._local, "db"):
            self._local.db = vault.connect(self.path, self.key)
        return method(*args, **kwargs)

    def _close(self):
        if hasattr(self._local, "db"):
            self._local.db.close()
            del self._local.db

    async def run(self, method, *args, **kwargs):
        if self._executor is None:
            raise RuntimeError("Нет активного экземпляра базы")
        call = partial(self._execute, method, *args, **kwargs)
        return await asyncio.get_running_loop().run_in_executor(self._executor, call)

    @contextmanager
    def open(self):
        if hasattr(self._local, "db"):
            with self._local.db as db:
                yield db
            return
        with closing(vault.connect(self.path, self.key)) as db, db:
            yield db

    @contextmanager
    def instance(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(f"{self.path}.instance", timeout=0)) as lock:
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as error:
                raise RuntimeError("База уже используется или недоступна.") from error
            with self.open() as db:
                if [r[0] for r in db.execute("PRAGMA integrity_check")] != ["ok"]:
                    raise RuntimeError("База не прошла проверку целостности.")
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS stability (
                        stamp INTEGER PRIMARY KEY, body TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS verification_blocks (
                        guild INTEGER NOT NULL, user INTEGER NOT NULL, expires INTEGER NOT NULL,
                        reason TEXT NOT NULL, actor INTEGER NOT NULL, PRIMARY KEY(guild,user)
                    );
                    CREATE TABLE IF NOT EXISTS requests (
                        id INTEGER PRIMARY KEY,
                        guild_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL,
                        status TEXT NOT NULL CHECK (status IN (
                            'awaiting', 'sending', 'pending', 'approving',
                            'approved', 'rejected', 'cancelled'
                        )),
                        source_message_id INTEGER,
                        channel_id INTEGER,
                        message_id INTEGER UNIQUE,
                        moderator_id INTEGER,
                        reason TEXT
                    );
                    CREATE INDEX IF NOT EXISTS requests_by_guild_status
                    ON requests(guild_id, status);
                    CREATE UNIQUE INDEX IF NOT EXISTS one_active_request
                    ON requests(guild_id, user_id)
                    WHERE status IN ('awaiting', 'sending', 'pending', 'approving');
                """)
                if "decided_at" not in {r[1] for r in db.execute("PRAGMA table_info(requests)")}:
                    db.execute("ALTER TABLE requests ADD COLUMN decided_at TEXT")
                columns = {r[1] for r in db.execute("PRAGMA table_info(requests)")}
                for field in ("note", "appeal", "original_roles", "undo_from"):
                    if field not in columns:
                        db.execute(f"ALTER TABLE requests ADD COLUMN {field} TEXT")
                for field in ("card_removed", "card_marked", "note_actor", "resolved_by", "created_at", "changed_at", "owner", "lease", "reminded", "audio_cleared", "prompt_id"):
                    if field not in columns:
                        db.execute(f"ALTER TABLE requests ADD COLUMN {field} INTEGER")
                db.execute("""CREATE INDEX IF NOT EXISTS cancelled_cards ON requests(guild_id, channel_id)
                              WHERE status='cancelled' AND message_id IS NOT NULL AND card_removed IS NULL""")
                db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS prompt_route ON requests(prompt_id)
                              WHERE prompt_id IS NOT NULL""")
                db.execute("UPDATE requests SET changed_at=unixepoch() WHERE changed_at IS NULL")
                db.execute("""CREATE INDEX IF NOT EXISTS decision_history
                              ON requests(guild_id, decided_at DESC, id DESC)
                              WHERE status IN ('approved','rejected')""")
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="requests") as executor:
                self._executor = executor
                try:
                    yield
                finally:
                    self._executor = None
                    executor.submit(self._close).result()

    def start(self, guild_id, user_id):
        with self.open() as db:
            if db.execute("""SELECT 1 FROM verification_blocks WHERE guild=? AND user=?
                             AND expires>unixepoch()""", (guild_id,user_id)).fetchone():
                return None
            db.execute("""
                INSERT INTO requests (guild_id, user_id, status, created_at, changed_at)
                VALUES (?, ?, 'awaiting', unixepoch(), unixepoch()) ON CONFLICT DO NOTHING
            """, (guild_id, user_id))
            return self.active(guild_id, user_id, db)

    def active(self, guild_id, user_id, db=None):
        if db is None:
            with self.open() as connection:
                return self.active(guild_id, user_id, connection)
        return db.execute("""
            SELECT * FROM requests WHERE guild_id = ? AND user_id = ?
            AND status IN ('awaiting', 'sending', 'pending', 'approving')
        """, (guild_id, user_id)).fetchone()

    def by_message(self, guild_id, channel_id, message_id):
        with self.open() as db:
            return db.execute("""
                SELECT * FROM requests
                WHERE guild_id = ? AND channel_id = ? AND message_id = ?
            """, (guild_id, channel_id, message_id)).fetchone()

    def change(self, request_id, before, after, *, source_message_id=None,
               channel_id=None, message_id=None, moderator_id=None, reason=None, original_roles=None):
        with self.open() as db:
            cursor = db.execute("""
                UPDATE requests SET status = ?, changed_at=unixepoch(),
                    source_message_id = COALESCE(?, source_message_id),
                    channel_id = COALESCE(?, channel_id),
                    message_id = CASE WHEN ?='awaiting' THEN NULL ELSE COALESCE(?, message_id) END,
                    prompt_id = CASE WHEN status='pending' THEN NULL ELSE prompt_id END,
                    owner = NULL, lease = NULL, reminded = NULL,
                    moderator_id = ?, reason = ?, original_roles = ?,
                    decided_at = CASE WHEN ? IN ('approved','rejected')
                        THEN strftime('%Y-%m-%dT%H:%M:%fZ','now') ELSE decided_at END
                WHERE id = ? AND status = ?
                AND (? != 'pending' OR ? = 'cancelled' OR owner IS NULL OR owner=? OR lease<=unixepoch())
            """, (after, source_message_id, channel_id, after, message_id, moderator_id,
                  reason, original_roles, after, request_id, before, before, after, moderator_id))
            return cursor.rowcount == 1

    def interrupted(self, guild_id, status):
        with self.open() as db:
            return db.execute("""
                SELECT * FROM requests WHERE guild_id = ? AND status = ?
            """, (guild_id, status)).fetchall()

    def interrupted_row(self, request_id):
        with self.open() as db:
            return db.execute("SELECT * FROM requests WHERE id = ?", (request_id,)).fetchone()



    def maintain(self, guild, minutes, days):
        with self.open() as db:
            db.execute("DELETE FROM verification_blocks WHERE guild=? AND expires<=unixepoch()", (guild,))
            if minutes:
                db.execute("""UPDATE requests SET status='cancelled', changed_at=unixepoch()
                    WHERE guild_id=? AND status='awaiting' AND changed_at<=unixepoch()-?""",
                           (guild, minutes*60))
            if days:
                db.execute("""DELETE FROM requests WHERE guild_id=?
                    AND status IN ('approved','rejected','cancelled')
                    AND changed_at<unixepoch()-?""", (guild, days*86400))

    def report(self, guild, kind):
        from commands import LABELS
        with self.open() as db:
            if kind == 'stats':
                lines = [f"{LABELS[r[0]]} — {r[1]}" for r in db.execute(
                    'SELECT status,count(*) FROM requests WHERE guild_id=? GROUP BY status',(guild,))]
            elif kind == 'queue':
                lines = [f"№{r['id']} • <t:{r['changed_at']}:R> • https://discord.com/channels/{guild}/{r['channel_id']}/{r['message_id']}"
                         for r in db.execute("SELECT * FROM requests WHERE guild_id=? AND status='pending' ORDER BY changed_at LIMIT 10",(guild,))]
            else:
                lines = [f"№{r['id']} • {LABELS[r['status']]} • {r['user_id']} • модератор {r['moderator_id']}"
                         for r in db.execute("SELECT * FROM requests WHERE guild_id=? AND status IN ('approved','rejected') ORDER BY decided_at DESC LIMIT 10",(guild,))]
        return '\n'.join(lines) or 'Записей нет.'

    def claim(self, key, moderator):
        with self.open() as db:
            return db.execute("""UPDATE requests SET owner=?,lease=unixepoch()+900 WHERE id=? AND status='pending'
                AND (owner IS NULL OR owner=? OR lease<=unixepoch())""",(moderator,key,moderator)).rowcount==1

    def recently_rejected(self, guild, user, seconds):
        with self.open() as db:
            return db.execute("""SELECT 1 FROM requests WHERE guild_id=? AND user_id=?
                AND status='rejected' AND changed_at>unixepoch()-? LIMIT 1""",(guild,user,seconds)).fetchone() is not None

    def overdue(self,guild,minutes):
        with self.open() as db:
            return db.execute("""SELECT * FROM requests WHERE guild_id=? AND status='pending'
                AND reminded IS NULL AND changed_at<=unixepoch()-? ORDER BY changed_at LIMIT 5""",(guild,minutes*60)).fetchall()

    def mark_reminded(self,key,message):
        with self.open() as db:
            db.execute('UPDATE requests SET reminded=1 WHERE id=? AND message_id=?',(key,message))

    def expired_audio(self, guild, channel, hours):
        with self.open() as db:
            return db.execute("""SELECT id,message_id FROM requests WHERE guild_id=? AND channel_id=?
                AND message_id IS NOT NULL AND status IN ('approved','rejected','cancelled')
                AND changed_at<=unixepoch()-? AND audio_cleared IS NULL LIMIT 10""",(guild,channel,hours*3600)).fetchall()

    def audio_removed(self,key):
        with self.open() as db:
            db.execute('UPDATE requests SET audio_cleared=1 WHERE id=?',(key,))

    def bind_prompt(self, key, guild, user, prompt):
        with self.open() as db:
            return db.execute("""UPDATE requests SET prompt_id=? WHERE id=? AND guild_id=?
                AND user_id=? AND status='awaiting'""",(prompt,key,guild,user)).rowcount == 1

    def prompt_target(self, user, prompt):
        with self.open() as db:
            return db.execute("""SELECT id,guild_id FROM requests WHERE user_id=? AND prompt_id=?
                AND status='awaiting'""",(user,prompt)).fetchone()

    def set_block(self, guild, user, minutes, reason, actor):
        with self.open() as db:
            if not minutes:
                db.execute("DELETE FROM verification_blocks WHERE guild=? AND user=?", (guild,user))
                return
            db.execute("INSERT OR REPLACE INTO verification_blocks VALUES(?,?,unixepoch()+?,?,?)",
                       (guild,user,minutes*60,reason,actor))
            db.execute("""UPDATE requests SET status='cancelled',changed_at=unixepoch()
                          WHERE guild_id=? AND user_id=? AND status='awaiting'""", (guild,user))

    def blocked_until(self, guild, user):
        with self.open() as db:
            row = db.execute("""SELECT expires FROM verification_blocks
                                WHERE guild=? AND user=? AND expires>unixepoch()""", (guild,user)).fetchone()
            return row[0] if row else None

    def note(self, guild, key, actor, text):
        with self.open() as db:
            return db.execute("UPDATE requests SET note=?,note_actor=? WHERE guild_id=? AND id=?",
                              (text, actor, guild, key)).rowcount == 1

    def cases(self, guild, user):
        with self.open() as db:
            return db.execute("""SELECT id,status,note FROM requests WHERE guild_id=? AND user_id=?
                                 ORDER BY id DESC LIMIT 5""", (guild, user)).fetchall()

    def appeal(self, guild, user, text):
        with self.open() as db:
            row = db.execute("""UPDATE requests SET appeal=? WHERE guild_id=? AND user_id=?
                AND status='rejected' AND appeal IS NULL AND id=(
                    SELECT max(id) FROM requests WHERE guild_id=? AND user_id=?)
                RETURNING id""", (text, guild, user, guild, user)).fetchone()
            return row[0] if row else None

    def appeals(self, guild):
        with self.open() as db:
            return db.execute("""SELECT id,user_id,appeal FROM requests WHERE guild_id=?
                AND appeal IS NOT NULL AND resolved_by IS NULL ORDER BY id LIMIT 3""", (guild,)).fetchall()

    def resolve(self, guild, key, actor):
        with self.open() as db:
            return db.execute("""UPDATE requests SET resolved_by=? WHERE guild_id=? AND id=?
                AND appeal IS NOT NULL AND resolved_by IS NULL""", (actor,guild,key)).rowcount == 1

    def has_active_requests(self, guild):
        with self.open() as db:
            return db.execute("""SELECT 1 FROM requests WHERE guild_id=?
                AND status IN ('awaiting','sending','pending','approving') LIMIT 1""",
                (guild,)).fetchone() is not None

    def reserve_undo(self, row):
        with self.open() as db:
            return db.execute("""UPDATE requests SET undo_from=status, status='approving'
                WHERE id=? AND guild_id=? AND message_id=? AND status=? AND moderator_id=?
                AND status IN ('approved','rejected') AND decided_at=?
                AND unixepoch(decided_at) BETWEEN unixepoch()-899 AND unixepoch()
                AND audio_cleared IS NULL AND original_roles IS NOT NULL
                AND NOT EXISTS (SELECT 1 FROM requests r WHERE r.guild_id=requests.guild_id
                                AND r.user_id=requests.user_id AND r.id>requests.id)""",
                (row['id'], row['guild_id'], row['message_id'], row['status'],
                 row['moderator_id'], row['decided_at'])).rowcount == 1

    def end_undo(self, key, success):
        with self.open() as db:
            if not success:
                return db.execute("""UPDATE requests SET status=undo_from,undo_from=NULL
                    WHERE id=? AND status='approving' AND undo_from IS NOT NULL""", (key,)).rowcount == 1
            return db.execute("""UPDATE requests SET status='pending',undo_from=NULL,
                original_roles=NULL,reason=NULL,moderator_id=NULL,decided_at=NULL,
                changed_at=unixepoch(),appeal=NULL,resolved_by=NULL,reminded=NULL
                WHERE id=? AND status='approving' AND undo_from IS NOT NULL""",(key,)).rowcount == 1

    def cancel(self, row):
        with self.open() as db:
            return db.execute("""UPDATE requests SET status='cancelled', changed_at=unixepoch(),
                    owner=NULL, lease=NULL, reminded=NULL, prompt_id=NULL
                WHERE id=? AND guild_id=? AND user_id=? AND status=?
                AND status IN ('awaiting','pending') AND message_id IS ?""",
                (row['id'],row['guild_id'],row['user_id'],row['status'],row['message_id'])).rowcount == 1

    def cancelled_cards(self, guild, channel):
        with self.open() as db:
            return db.execute("""SELECT id,guild_id,user_id,channel_id,message_id FROM requests
                WHERE guild_id=? AND channel_id=? AND status='cancelled'
                AND message_id IS NOT NULL AND card_removed IS NULL AND card_marked IS NULL
                ORDER BY id LIMIT 10""", (guild,channel)).fetchall()

    def finish_card_update(self, key, message, missing):
        with self.open() as db:
            db.execute("""UPDATE requests SET card_marked=1,card_removed=?,audio_cleared=1
                          WHERE id=? AND message_id=? AND status='cancelled'""", (1 if missing else None,key,message))
