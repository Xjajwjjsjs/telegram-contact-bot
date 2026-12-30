"""Additive moderation schema and state transitions on the inbox's SQLite connection."""
from collections import OrderedDict
from contextlib import contextmanager
import hmac
import secrets

from risk import EMPTY_SCAN, Context, Decision, HOLD, WINDOW, digest, evaluate, extract

DAY = 86400
MAX_QUEUE = 8
CHALLENGE_TTL = 120
ACTIVE = ("verify", "hold", "review")


class GuardStore:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.recent = OrderedDict()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS guard_secret (
                id INTEGER PRIMARY KEY CHECK(id=1), secret BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS guard_cases (
                id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL,
                created INTEGER NOT NULL, changed INTEGER NOT NULL, phase TEXT NOT NULL,
                peak INTEGER NOT NULL, until_at INTEGER NOT NULL, manual INTEGER DEFAULT 0,
                appeal_mid INTEGER, appealed INTEGER, explain_until INTEGER DEFAULT 0,
                notice INTEGER DEFAULT 0, version INTEGER NOT NULL DEFAULT 1
            );
            CREATE UNIQUE INDEX IF NOT EXISTS guard_active ON guard_cases(uid)
                WHERE phase IN ('verify','hold','review');
            CREATE INDEX IF NOT EXISTS guard_user_cases ON guard_cases(uid, id DESC);
            CREATE INDEX IF NOT EXISTS guard_queue ON guard_cases(phase, changed DESC);
            CREATE TABLE IF NOT EXISTS guard_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, mid INTEGER NOT NULL,
                stamp INTEGER NOT NULL, score INTEGER NOT NULL, reasons TEXT NOT NULL,
                action TEXT NOT NULL, exact TEXT NOT NULL, pattern TEXT NOT NULL, image TEXT NOT NULL,
                destination TEXT NOT NULL, sequence TEXT NOT NULL,
                scan TEXT NOT NULL, case_id INTEGER, delivery TEXT NOT NULL,
                UNIQUE(uid,mid)
            );
            CREATE INDEX IF NOT EXISTS guard_per_user ON guard_events(uid,stamp DESC);
            CREATE INDEX IF NOT EXISTS guard_patterns ON guard_events(pattern,stamp DESC) WHERE pattern!='';
            CREATE INDEX IF NOT EXISTS guard_images ON guard_events(image,stamp DESC) WHERE image!='';
            CREATE INDEX IF NOT EXISTS guard_destinations ON guard_events(destination,stamp DESC) WHERE destination!='';
            CREATE INDEX IF NOT EXISTS guard_sequences ON guard_events(sequence,stamp DESC) WHERE sequence!='';
            CREATE INDEX IF NOT EXISTS guard_per_case ON guard_events(case_id,id);
            CREATE INDEX IF NOT EXISTS guard_recent ON guard_events(stamp);
            CREATE TABLE IF NOT EXISTS guard_strikes (
                uid INTEGER NOT NULL, case_id INTEGER NOT NULL, stamp INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS guard_strike_times ON guard_strikes(uid,stamp DESC);
            CREATE TABLE IF NOT EXISTS guard_challenges (
                nonce TEXT PRIMARY KEY, uid INTEGER NOT NULL, case_id INTEGER NOT NULL,
                purpose TEXT NOT NULL, issued INTEGER NOT NULL, answer TEXT NOT NULL,
                card INTEGER, result TEXT
            );
            CREATE INDEX IF NOT EXISTS guard_attempts ON guard_challenges(uid,issued DESC);
            CREATE TABLE IF NOT EXISTS guard_feedback (
                event_id INTEGER PRIMARY KEY, uid INTEGER NOT NULL, exact TEXT NOT NULL,
                verdict TEXT NOT NULL, stamp INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS guard_reviewed ON guard_feedback(exact,stamp DESC);
        """)
        self.db.execute("INSERT OR IGNORE INTO guard_secret VALUES (1,?)", (secrets.token_bytes(32),))
        self.secret = self.one("SELECT secret FROM guard_secret")[0]
        # A crash after a Telegram request leaves the result uncertain. Never
        # automatically copy an original again after an interrupted release.
        self.db.execute("UPDATE guard_events SET delivery='unknown' WHERE delivery='sending'")
        self.db.execute("UPDATE guard_events SET delivery='failed' WHERE delivery='ready'")
        self.last_cleanup = 0

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def clean(self, now):
        if now - self.last_cleanup >= 3600:
            with self.transaction():
                self.db.execute("DELETE FROM guard_challenges WHERE issued<?", (now - DAY,))
                self.db.execute("DELETE FROM guard_strikes WHERE stamp<?", (now - 7 * DAY,))
                self.db.execute("DELETE FROM guard_feedback WHERE stamp<?", (now - 90 * DAY,))
                self.db.execute("DELETE FROM guard_events WHERE stamp<?", (now - 30 * DAY,))
                self.db.execute("DELETE FROM guard_cases WHERE changed<?", (now - 30 * DAY,))
                self.db.execute("DELETE FROM guard_people WHERE trusted=0 AND changed<?", (now - DAY,))
                self.db.execute("""UPDATE guard_cases SET phase='expired',version=version+1,explain_until=0
                                   WHERE phase IN ('verify','hold','review') AND max(until_at,explain_until)<=?""", (now,))
            self.last_cleanup = now
        self.expire_trails(now)

    def expire_trails(self, now):
        while self.recent:
            first = next(iter(self.recent))
            if len(self.recent) <= 1024 and self.recent[first][-1][0] > now - WINDOW:
                break
            del self.recent[first]

    def case(self, number):
        return self.one("SELECT * FROM guard_cases WHERE id=?", number)

    def active(self, uid, now):
        result = self.one("""SELECT * FROM guard_cases WHERE uid=?
                             AND phase IN ('verify','hold','review')""", uid)
        if result and max(result["until_at"], result["explain_until"]) <= now:
            self.db.execute("""UPDATE guard_cases SET phase='expired',version=version+1,explain_until=0
                               WHERE id=?""", (result["id"],))
            return None
        return result

    def trusted(self, uid):
        return bool(self.one("SELECT 1 FROM guard_people WHERE uid=? AND trusted=1", uid))

    def trust(self, uid, enabled, now):
        self.db.execute("""INSERT INTO guard_people(uid,trusted,changed) VALUES(?,?,?)
                           ON CONFLICT(uid) DO UPDATE SET trusted=excluded.trusted,changed=excluded.changed""",
                        (uid, int(enabled), now))

    def block(self, uid, now):
        person = self.store.ensure(uid)
        self.store.mark(person["id"], "blocked")
        self.db.execute("DELETE FROM guard_people WHERE uid=?", (uid,))
        self.db.execute("UPDATE guard_challenges SET result='replaced' WHERE uid=? AND result IS NULL", (uid,))
        self.db.execute("""UPDATE guard_cases SET phase='denied',changed=?,version=version+1,
                           explain_until=0 WHERE uid=? AND phase IN ('verify','hold','review')""", (now, uid))
        self.recent.pop(uid, None)

    def unblock(self, uid, now):
        self.db.execute("UPDATE people SET state='done' WHERE uid=? AND state='blocked'", (uid,))
        self.db.execute("DELETE FROM guard_strikes WHERE uid=?", (uid,))
        self.db.execute("""UPDATE guard_cases SET phase='closed',changed=?,version=version+1,explain_until=0
                           WHERE uid=? AND phase IN ('verify','hold','review','denied')""", (now, uid))
        self.recent.pop(uid, None)

    def strikes(self, uid, now):
        return self.one("SELECT count(*),max(stamp) FROM guard_strikes WHERE uid=? AND stamp>?",
                        uid, now - 7 * DAY)

    def sequence(self, uid, f, now):
        if not f.template or not f.short:
            return ""
        prev = self.one("""SELECT pattern FROM guard_events WHERE uid=? AND stamp>=?
                           ORDER BY stamp DESC,id DESC LIMIT 1""", uid, now - 8)
        if not prev or not prev[0] or prev[0] == f.template:
            return ""
        return digest(self.secret, "pair:", prev[0] + f.template)

    def context(self, uid, f, now, replied):
        recent = self.one("""SELECT coalesce(sum(stamp>?),0),coalesce(sum(pattern=? AND pattern!=''),0)
                             FROM guard_events WHERE uid=? AND stamp>?""",
                          now - 15, f.template, uid, now - 600)
        others = self.one("""SELECT count(DISTINCT uid) FROM guard_events
                             WHERE pattern!='' AND pattern=? AND stamp>? AND uid!=?""",
                          f.template, now - 3 * DAY, uid)[0] if f.template else 0
        images = self.one("""SELECT 1 FROM guard_events WHERE image!='' AND image=? AND stamp>?
                             LIMIT 1""", f.image, now - 3 * DAY) if f.image else None
        review = self.one("""SELECT verdict FROM guard_feedback WHERE exact=? AND stamp>?
                             ORDER BY stamp DESC,event_id DESC LIMIT 1""", f.exact, now - 90 * DAY) if f.exact else None
        profile = self.one("SELECT verified FROM guard_people WHERE uid=?", uid)
        sequence = self.sequence(uid, f, now)
        sequences = self.one("""SELECT 1 FROM guard_events WHERE sequence!='' AND sequence=? AND uid!=?
                                AND stamp>? LIMIT 1""", sequence, uid, now - 3 * DAY) if sequence else None
        destinations = self.one("""SELECT count(*) FROM guard_events
                                  WHERE destination!='' AND destination=? AND stamp>?""",
                                f.destination, now - 3 * DAY)[0] if f.destination else 0
        strikes = self.strikes(uid, now)[0]
        trail = "".join(value for stamp, value in self.recent.get(uid, ()) if stamp > now - WINDOW)
        return Context(trail=trail, recent=recent[0], duplicates=recent[1], others=others,
                       images=int(bool(images)), sequences=int(bool(sequences)), destinations=destinations,
                       strikes=strikes, reviewed=review[0] if review else "",
                       replied=replied, verified=bool(profile and now - profile[0] < 900))

    def assess(self, uid, msg, now, scan=EMPTY_SCAN, replied=False):
        """The identical feature extraction and causal scoring path is used in offline replay."""
        self.clean(now)
        features = extract(msg, self.secret, scan)
        decision = evaluate(features, self.context(uid, features, now, replied))
        trail = self.recent.pop(uid, [])
        self.recent[uid] = [(stamp, s) for stamp, s in trail[-3:] if stamp > now - WINDOW] + [
            (now, features.body[-120:])]
        self.expire_trails(now)
        return features, decision

    def open_case(self, uid, now, phase, score, manual=False):
        cursor = self.db.execute("""INSERT INTO guard_cases(uid,created,changed,phase,peak,until_at,manual)
                                  VALUES(?,?,?,?,?,?,?)""",
                                 (uid, now, now, phase, score, now + (DAY if manual else 900), int(manual)))
        return self.case(cursor.lastrowid)

    def manual_case(self, uid, now):
        return self.active(uid, now) or self.open_case(uid, now, "hold", 100, True)

    def record(self, uid, mid, now, features, decision, *, blocked=False, trusted=False):
        with self.transaction():
            case = self.active(uid, now)
            if not case:
                # Never authorize a stale card to forward an old message on top
                # of a later inquiry or to undo an unrelated new restriction.
                self.db.execute("""UPDATE guard_cases SET phase='closed',version=version+1
                                   WHERE uid=? AND phase='expired'""", (uid,))
            action = decision.action
            if blocked:
                case = case or self.open_case(uid, now, "hold", 100, True)
                action, decision = "blocked", Decision(100, ("manual",))
            elif trusted and not case:
                action, decision = "trusted", Decision(0, ("trusted",))
            elif action == "hold":
                case = case or self.open_case(uid, now, "hold", decision.score)
                count, last = self.strikes(uid, now)
                if last is None or last <= now - 30:
                    self.db.execute("INSERT INTO guard_strikes VALUES(?,?,?)", (uid, case["id"], now))
                    count += 1
                period = (600, 6 * 3600, DAY, 3 * DAY)[min(3, max(0, count - 1))]
                expiry = now + period
                if case["phase"] != "verify":
                    expiry = max(expiry, case["until_at"] if case["created"] != now else 0)
                self.db.execute("""UPDATE guard_cases SET phase=CASE WHEN phase='review' THEN phase ELSE 'hold' END,
                                   until_at=?,version=version+1 WHERE id=?""", (expiry, case["id"]))
            elif case:
                restricted = case["phase"] != "verify"
                action = "limited" if restricted else "verify"
                decision = Decision(decision.score, decision.reasons + ("restricted" if restricted else "pending",))
            elif action == "verify":
                case = self.open_case(uid, now, "verify", decision.score)
            cid = case["id"] if case else None
            delivery = "sending"
            if case:
                self.db.execute("""UPDATE guard_cases SET changed=?,peak=max(peak,?),version=version+1
                                   WHERE id=?""", (now, decision.score, cid))
                queued = self.one("SELECT count(*) FROM guard_events WHERE case_id=? AND delivery='queued'", cid)[0]
                delivery = "queued" if queued < MAX_QUEUE else "overflow"
            self.db.execute("""INSERT INTO guard_events(uid,mid,stamp,score,reasons,action,exact,pattern,
                              image,destination,sequence,scan,case_id,delivery) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (uid, mid, now, decision.score, ",".join(decision.reasons), action, features.exact,
                             features.template, features.image, features.destination, self.sequence(uid, features, now),
                             features.scan, cid, delivery))
        return self.event(uid, mid), self.case(cid) if case else None

    def event(self, uid, mid):
        return self.one("SELECT * FROM guard_events WHERE uid=? AND mid=?", uid, mid)

    def primary(self, cid):
        return self.one("""SELECT * FROM guard_events WHERE case_id=?
                           ORDER BY score DESC,id LIMIT 1""", cid)

    def finish(self, uid, mid, result):
        self.db.execute("UPDATE guard_events SET delivery=? WHERE uid=? AND mid=? AND delivery='sending'",
                        (result, uid, mid))

    def edited(self, uid, mid):
        with self.transaction():
            row = self.event(uid, mid)
            if row and row["delivery"] == "queued":
                self.db.execute("UPDATE guard_events SET delivery='edited' WHERE id=?", (row["id"],))
                self.db.execute("UPDATE guard_cases SET version=version+1 WHERE id=?", (row["case_id"],))

    def appeal_allowed(self, uid, now):
        return self.one("""SELECT count(*) FROM guard_challenges
                           WHERE uid=? AND purpose='appeal' AND result='pass' AND issued>?""",
                        uid, now - DAY)[0] < 2

    def issue(self, case, purpose, challenge, now):
        uid = case["uid"]
        with self.transaction():
            current = self.active(uid, now)
            if (not current or current["id"] != case["id"] or current["phase"] == "review"
                    or (purpose == "verify" and current["phase"] != "verify")):
                return "closed"
            if purpose == "appeal" and not self.appeal_allowed(uid, now):
                return "limit"
            count, last = self.one("""SELECT count(*),max(issued) FROM guard_challenges
                                      WHERE uid=? AND issued>?""", uid, now - 600)
            switching = purpose == "appeal" and self.one(
                "SELECT 1 FROM guard_challenges WHERE uid=? AND issued=? AND purpose='verify'", uid, last)
            if count >= 4 or (last and last > now - 3 and not switching):
                return "later"
            self.db.execute("UPDATE guard_challenges SET result='replaced' WHERE uid=? AND result IS NULL",
                            (uid,))
            self.db.execute("""INSERT INTO guard_challenges(nonce,uid,case_id,purpose,issued,answer)
                               VALUES(?,?,?,?,?,?)""",
                            (challenge.nonce, uid, case["id"], purpose, now, challenge.answer))
        return "issued"

    def bind(self, nonce, mid):
        self.db.execute("UPDATE guard_challenges SET card=? WHERE nonce=? AND card IS NULL", (mid, nonce))

    def solve(self, uid, mid, nonce, choice, now):
        with self.transaction():
            chal = self.one("""SELECT * FROM guard_challenges WHERE uid=? AND nonce=?
                               AND card=? AND result IS NULL""", uid, nonce, mid)
            current = self.active(uid, now)
            if not chal:
                return "invalid", None
            purpose = chal["purpose"]
            if (not current or current["id"] != chal["case_id"] or current["phase"] == "review"
                    or (purpose == "verify" and current["phase"] != "verify")
                    or now < chal["issued"] or now >= chal["issued"] + CHALLENGE_TTL):
                result = "expired"
            elif not hmac.compare_digest(chal["answer"], choice):
                result = "wrong"
            else:
                result = "pass"
            self.db.execute("UPDATE guard_challenges SET result=? WHERE nonce=?", (result, nonce))
            if result != "pass":
                return result, purpose
            if purpose == "appeal":
                self.db.execute("UPDATE guard_cases SET explain_until=? WHERE id=?", (now + 600, current["id"]))
            else:
                self.db.execute("""INSERT INTO guard_people(uid,verified,changed) VALUES(?,?,?)
                                   ON CONFLICT(uid) DO UPDATE SET verified=excluded.verified,changed=excluded.changed""",
                                (uid, now, now))
            return "pass", purpose

    def appeal(self, case, mid, now, safe):
        with self.transaction():
            current = self.active(case["uid"], now)
            if (not current or current["id"] != case["id"] or current["explain_until"] <= now
                    or current["phase"] == "review"):
                return None
            low = (safe and current["phase"] == "verify" and current["peak"] < 60
                   and not current["manual"] and not self.strikes(current["uid"], now)[0])
            # Asking for a review must not turn a short hold into a week-long
            # penalty. Only an existing manual ban persists pending review.
            deadline = now + 7 * DAY if current["manual"] else current["until_at"]
            if low:
                # Keep the already valid explanation window until release() claims
                # the originals in this update. Manual review keeps the old deadline.
                deadline = max(deadline, current["explain_until"])
            self.db.execute("""UPDATE guard_cases SET phase='review',appeal_mid=?,appealed=?,
                               changed=?,until_at=?,explain_until=0,version=version+1 WHERE id=?""",
                            (mid, now, now, deadline, current["id"]))
            self.db.execute("UPDATE guard_challenges SET result='replaced' WHERE uid=? AND result IS NULL",
                            (case["uid"],))
        return "auto" if low else "review"

    def reviewable(self, case, now):
        """Validate the current revision, including late manual corrections."""
        uid, cid = case["uid"], case["id"]
        current = self.active(uid, now)
        if current:
            return current if current["id"] == cid and current["version"] == case["version"] else None
        current = self.case(cid)
        if (not current or current["version"] != case["version"]
                or current["phase"] not in ("denied", "expired")
                or current["changed"] <= now - 7 * DAY
                or self.one("SELECT 1 FROM guard_cases WHERE uid=? AND id>?", uid, cid)):
            return None
        person = self.store.user(uid)
        blocked = bool(person and person["state"] == "blocked")
        if blocked != (current["phase"] == "denied" or bool(current["manual"])):
            return None
        return current

    def release(self, case, now, phase):
        """Atomically fence the case and its pending originals before delivery."""
        with self.transaction():
            uid, cid = case["uid"], case["id"]
            current = self.reviewable(case, now)
            if not current or phase not in ("allowed", "verified", "auto"):
                return None
            person = self.store.user(uid)
            blocked = person and person["state"] == "blocked"
            if phase != "allowed" and (current["manual"] or blocked or current["peak"] >= HOLD):
                return None
            if phase == "verified" and current["phase"] != "verify":
                return None
            if phase == "auto" and (current["phase"] != "review" or current["peak"] >= 60):
                return None
            self.db.execute("""UPDATE guard_cases SET phase=?,changed=?,explain_until=0,until_at=?,
                               version=version+1 WHERE id=?""", (phase, now, now, cid))
            if phase == "allowed":
                self.unblock(uid, now)
                self.feedback(self.primary(cid), "ok", now)
            items = self.db.execute("""SELECT mid FROM guard_events WHERE case_id=? AND delivery='queued'
                                       ORDER BY id""", (cid,)).fetchall()
            self.db.execute("UPDATE guard_events SET delivery='ready' WHERE case_id=? AND delivery='queued'",
                            (cid,))
        return [row["mid"] for row in items]

    def start_copy(self, cid, mid):
        return self.db.execute("""UPDATE guard_events SET delivery='sending'
                                  WHERE case_id=? AND mid=? AND delivery='ready'""", (cid, mid)).rowcount == 1

    def feedback(self, event, verdict, now):
        if event is None or event["delivery"] in ("overflow", "edited"):
            return
        self.db.execute("""INSERT INTO guard_feedback(event_id,uid,exact,verdict,stamp) VALUES(?,?,?,?,?)
                           ON CONFLICT(event_id) DO UPDATE SET verdict=excluded.verdict,stamp=excluded.stamp""",
                        (event["id"], event["uid"], event["exact"], verdict, now))

    def deny(self, case, now):
        with self.transaction():
            current = self.reviewable(case, now)
            if not current or current["phase"] == "denied":
                return False
            if current["phase"] == "expired":
                self.db.execute("""UPDATE guard_cases SET phase='denied',changed=?,version=version+1
                                   WHERE id=?""", (now, current["id"]))
            self.feedback(self.primary(current["id"]), "ad", now)
            self.block(current["uid"], now)
        return True

    def pending(self, now, page=None):
        clause = """ FROM guard_cases WHERE phase='review'
                     OR (phase='expired' AND appealed>?)"""
        since = now - 7 * DAY
        if page is None:
            return self.one("SELECT count(*)" + clause, since)[0]
        return self.db.execute("SELECT *" + clause + " ORDER BY appealed DESC,id DESC LIMIT 7 OFFSET ?",
                               (since, page * 6)).fetchall()

    def stats(self, now):
        since = now - 7 * DAY
        counts = dict(self.db.execute("""SELECT action,count(*) FROM guard_events
                                        WHERE stamp>=? GROUP BY action""", (since,)))
        phases = dict(self.db.execute("""SELECT phase,count(*) FROM guard_cases
                                        WHERE changed>=? GROUP BY phase""", (since,)))
        labels = dict(self.db.execute("""SELECT verdict,count(*) FROM guard_feedback
                                        WHERE stamp>=? GROUP BY verdict""", (since,)))
        return counts, phases, labels
