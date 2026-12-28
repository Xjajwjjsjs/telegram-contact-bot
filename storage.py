"""SQLite metadata only. Neither message bodies nor Telegram names are stored."""
import sqlite3
import time


class Store:
    def __init__(self, path, bot_id, owner):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS binding (
                id INTEGER PRIMARY KEY CHECK(id=1), bot INTEGER, owner INTEGER
            );
            CREATE TABLE IF NOT EXISTS people (
                id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL UNIQUE,
                state TEXT NOT NULL DEFAULT 'new', last_in INTEGER, last_out INTEGER,
                original INTEGER, anchor INTEGER, notified INTEGER DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS by_state ON people(state, last_in DESC);
            CREATE TABLE IF NOT EXISTS routes (
                message INTEGER PRIMARY KEY, person INTEGER, original INTEGER, stamp INTEGER, used INTEGER DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS recent_routes ON routes(stamp);
            CREATE TABLE IF NOT EXISTS events (
                update_id INTEGER PRIMARY KEY, stamp INTEGER, state TEXT
            );
            CREATE INDEX IF NOT EXISTS recent_events ON events(stamp);
            CREATE TABLE IF NOT EXISTS guard_people (
                uid INTEGER PRIMARY KEY, trusted INTEGER DEFAULT 0, verified INTEGER DEFAULT 0,
                changed INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS icons (role TEXT PRIMARY KEY, value TEXT);
        """)
        self.db.execute("INSERT OR IGNORE INTO binding VALUES(1,?,?)", (bot_id, owner))
        if tuple(self.db.execute("SELECT bot,owner FROM binding").fetchone()) != (bot_id, owner):
            self.db.close()
            raise ValueError("本地会话与机器人或管理员不匹配")
        self.db.execute("UPDATE events SET state='unknown' WHERE state='started'")
        self.last_cleanup = 0

    def claim(self, update):
        # Durable reservation before any external side effect. On an interrupted
        # send the API has no idempotency key, so we never replay blindly.
        now = int(time.time())
        if now - self.last_cleanup >= 3600:
            self.db.execute("DELETE FROM events WHERE stamp<?", (now - 2 * 86400,))
            self.db.execute("DELETE FROM routes WHERE stamp<?", (now - 30 * 86400,))
            self.db.execute("""DELETE FROM people WHERE state!='blocked'
                               AND NOT EXISTS (SELECT 1 FROM guard_people g WHERE g.uid=people.uid AND g.trusted=1)
                               AND max(coalesce(last_in,0),coalesce(last_out,0))<?""",
                            (now - 90 * 86400,))
            self.last_cleanup = now
        return self.db.execute("INSERT OR IGNORE INTO events VALUES (?,?,'started')",
                               (update, now)).rowcount == 1

    def finish(self, update, status):
        self.db.execute("UPDATE events SET state=? WHERE update_id=?", (status, update))

    def user(self, uid):
        return self.db.execute("SELECT * FROM people WHERE uid=?", (uid,)).fetchone()

    def person(self, number):
        return self.db.execute("SELECT * FROM people WHERE id=?", (number,)).fetchone()

    def ensure(self, uid):
        found = self.user(uid)
        if found is None:
            self.db.execute("INSERT INTO people(uid) VALUES(?)", (uid,))
            found = self.user(uid)
        return found

    def route(self, mid, person, original):
        self.db.execute("INSERT INTO routes(message,person,original,stamp) VALUES(?,?,?,?)",
                        (mid, person, original, int(time.time())))

    def resolve(self, mid):
        return self.db.execute("""SELECT p.*, r.original AS target FROM routes r
                                JOIN people p ON r.person=p.id WHERE r.message=?""", (mid,)).fetchone()

    def received(self, number, original, anchor):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.route(anchor, number, original)
            self.db.execute("""UPDATE people SET state='open', last_in=?, original=?, anchor=?
                               WHERE id=?""", (int(time.time()), original, anchor, number))
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def replied(self, number, original):
        # Quoting an older message must not clear a newer pending inquiry.
        self.db.execute("""UPDATE people SET last_out=?,
                           state=CASE WHEN original=? THEN 'replied' ELSE state END WHERE id=?""",
                        (int(time.time()), original, number))

    def mark(self, number, state):
        self.db.execute("UPDATE people SET state=? WHERE id=?", (state, number))

    def notified(self, number):
        self.db.execute("UPDATE people SET notified=? WHERE id=?", (int(time.time()), number))

    def page(self, state, offset):
        return self.db.execute("""SELECT * FROM people WHERE state=? ORDER BY last_in DESC,id DESC
                               LIMIT 7 OFFSET ?""", (state, offset)).fetchall()

    def uncertain(self):
        return self.db.execute("SELECT count(*) FROM events WHERE state='unknown'").fetchone()[0]

    def set_icon(self, role, value):
        self.db.execute("INSERT OR REPLACE INTO icons VALUES(?,?)", (role, value))

    def reset_icons(self):
        self.db.execute("DELETE FROM icons")

    def icons(self):
        return dict(self.db.execute("SELECT role,value FROM icons"))

    def consume(self, mid):
        return self.db.execute("UPDATE routes SET used=1 WHERE message=? AND used=0",
                               (mid,)).rowcount == 1
