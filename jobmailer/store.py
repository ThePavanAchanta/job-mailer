"""SQLite record of posts, leads, API calls and runs — the source for guardrails and the dashboard."""
import sqlite3
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    url TEXT PRIMARY KEY,
    found_at TEXT NOT NULL,
    provider TEXT, role_key TEXT, query_city TEXT, city TEXT,
    title TEXT, excerpt TEXT, full_text INTEGER DEFAULT 0,
    emails_found INTEGER DEFAULT 0,
    outcome TEXT            -- leads | no_email | comment_emails_only | too_many_emails | page_blocked | excluded_company
                            -- | not_target_company | job_seeker
                            -- | not_hiring | wrong_city | skipped_words
);
CREATE TABLE IF NOT EXISTS leads (
    email TEXT PRIMARY KEY,
    role_key TEXT, role_title TEXT, city TEXT, greeting TEXT,
    post_url TEXT, company_key TEXT,
    found_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',   -- new | sent | failed | skipped
    sent_at TEXT, note TEXT,
    source TEXT             -- post (author's own text) | snippet (Google snippet, context-checked)
);
CREATE TABLE IF NOT EXISTS api_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL, ts TEXT NOT NULL,
    query TEXT, page INTEGER, http_status INTEGER, results INTEGER
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL, finished_at TEXT,
    where_run TEXT, command TEXT,
    search_calls INTEGER DEFAULT 0, posts_checked INTEGER DEFAULT 0,
    new_leads INTEGER DEFAULT 0, sent INTEGER DEFAULT 0, failed INTEGER DEFAULT 0,
    billed_minutes REAL DEFAULT 0, outcome TEXT
);
CREATE TABLE IF NOT EXISTS radar_items (
    key TEXT PRIMARY KEY,   -- careers job id, or the LinkedIn post URL
    kind TEXT NOT NULL,     -- job (careers site) | referral (employee post to DM)
    company TEXT, title TEXT, city TEXT, url TEXT,
    posted_on TEXT, found_at TEXT NOT NULL,
    notified_at TEXT        -- when it went out in your digest email
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL, level TEXT, message TEXT
);
"""


def now():
    return datetime.now(IST)


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        # Databases made before the comment fix have no leads.source column. Their unsent leads
        # may have come from comments, so they are re-checked (see requeue_unsent_leads).
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(leads)")]
        self.needs_recheck = "source" not in cols
        if self.needs_recheck:
            self.db.execute("ALTER TABLE leads ADD COLUMN source TEXT")
            self.db.commit()

    def q(self, sql, args=()):
        return self.db.execute(sql, args).fetchall()

    # ---- posts ----
    def seen_post(self, url):
        return self.db.execute("SELECT 1 FROM posts WHERE url=?", (url,)).fetchone() is not None

    def add_post(self, post, city, outcome, emails_found):
        self.db.execute(
            "INSERT OR IGNORE INTO posts VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (post["url"], now().isoformat(), post.get("provider"), post["role_key"],
             post.get("query_city"), city, post.get("title", "")[:300],
             " ".join(post["body"].split())[:600],
             int(post.get("full_text", False)), emails_found, outcome))
        self.db.commit()

    # ---- leads ----
    def add_lead(self, lead):
        cur = self.db.execute(
            "INSERT OR IGNORE INTO leads (email, role_key, role_title, city, greeting, post_url, company_key,"
            " found_at, source) VALUES (?,?,?,?,?,?,?,?,?)",
            (lead["email"], lead["role_key"], lead["role_title"], lead["city"], lead["greeting"],
             lead["post_url"], lead["company_key"], now().isoformat(), lead.get("source")),
        )
        self.db.commit()
        return cur.rowcount == 1

    def requeue_unsent_leads(self):
        """Delete unsent leads and forget their posts, so the next search re-reads those posts with
        the current rules. Sent emails are kept so nobody is emailed twice. Returns how many."""
        rows = self.q("SELECT email, post_url FROM leads WHERE status IN ('new', 'skipped')")
        urls = {r["post_url"] for r in rows}
        self.db.execute("DELETE FROM leads WHERE status IN ('new', 'skipped')")
        self.db.executemany("DELETE FROM posts WHERE url=?", [(u,) for u in urls])
        self.db.commit()
        return len(rows)

    def post_info(self, url):
        row = self.db.execute("SELECT title, excerpt FROM posts WHERE url=?", (url,)).fetchone()
        return dict(row) if row else {}

    def pending_leads(self, max_age_days):
        cutoff = (now() - timedelta(days=max_age_days)).isoformat()
        return self.q("SELECT * FROM leads WHERE status='new' AND found_at>=? ORDER BY found_at", (cutoff,))

    def mark(self, email, status, note=None):
        sent_at = now().isoformat() if status == "sent" else None
        self.db.execute("UPDATE leads SET status=?, sent_at=?, note=? WHERE email=?",
                        (status, sent_at, note, email))
        self.db.commit()

    def sent_today(self):
        start = now().replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        return self.db.execute(
            "SELECT COUNT(*) FROM leads WHERE status='sent' AND sent_at>=?", (start,)).fetchone()[0]

    def company_contacted_recently(self, company_key, days):
        cutoff = (now() - timedelta(days=days)).isoformat()
        return self.db.execute(
            "SELECT 1 FROM leads WHERE company_key=? AND status='sent' AND sent_at>=?",
            (company_key, cutoff)).fetchone() is not None

    def stats(self):
        return {r["status"]: r["n"] for r in self.q("SELECT status, COUNT(*) n FROM leads GROUP BY status")}

    def all_leads(self):
        return self.q("SELECT * FROM leads ORDER BY found_at DESC")

    # ---- API calls ----
    def add_api_call(self, provider, query, page):
        cur = self.db.execute("INSERT INTO api_calls (provider, ts, query, page) VALUES (?,?,?,?)",
                              (provider, now().isoformat(), query, page))
        self.db.commit()
        return cur.lastrowid

    def finish_api_call(self, call_id, http_status, results):
        self.db.execute("UPDATE api_calls SET http_status=?, results=? WHERE id=?",
                        (http_status, results, call_id))
        self.db.commit()

    def api_calls_since(self, provider, since):
        if since is None:
            sql, args = "SELECT COUNT(*) FROM api_calls WHERE provider=?", (provider,)
        else:
            sql, args = "SELECT COUNT(*) FROM api_calls WHERE provider=? AND ts>=?", (provider, since.isoformat())
        return self.db.execute(sql, args).fetchone()[0]

    # ---- runs ----
    def start_run(self, where_run, command):
        cur = self.db.execute("INSERT INTO runs (started_at, where_run, command) VALUES (?,?,?)",
                              (now().isoformat(), where_run, command))
        self.db.commit()
        return cur.lastrowid

    def finish_run(self, run_id, **fields):
        fields["finished_at"] = now().isoformat()
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE runs SET {cols} WHERE id=?", (*fields.values(), run_id))
        self.db.commit()

    def github_minutes_since(self, since):
        return self.db.execute(
            "SELECT COALESCE(SUM(billed_minutes),0) FROM runs WHERE where_run='github' AND started_at>=?",
            (since.isoformat(),)).fetchone()[0]

    # ---- opportunity radar ----
    def add_radar_item(self, kind, company, title, city, url, key, posted_on):
        cur = self.db.execute(
            "INSERT OR IGNORE INTO radar_items (key, kind, company, title, city, url, posted_on, found_at)"
            " VALUES (?,?,?,?,?,?,?,?)", (key, kind, company, title, city, url, posted_on, now().isoformat()))
        self.db.commit()
        return cur.rowcount == 1

    def radar_seen(self, key):
        return self.db.execute("SELECT 1 FROM radar_items WHERE key=?", (key,)).fetchone() is not None

    def radar_unnotified(self):
        return self.q("SELECT * FROM radar_items WHERE notified_at IS NULL ORDER BY kind, company, found_at")

    def radar_mark_notified(self, keys):
        ts = now().isoformat()
        self.db.executemany("UPDATE radar_items SET notified_at=? WHERE key=?", [(ts, k) for k in keys])
        self.db.commit()

    # ---- events ----
    def add_event(self, level, message):
        self.db.execute("INSERT INTO events (ts, level, message) VALUES (?,?,?)",
                        (now().isoformat(), level, message))
        self.db.commit()
