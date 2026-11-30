"""SQLite persistence. One file, WAL mode, safe across the server + scheduler threads."""
import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import DB_PATH

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,            -- source:native_id
  source TEXT, title TEXT, company TEXT, location TEXT, city TEXT, country TEXT,
  url TEXT, apply_url TEXT, posted TEXT, salary_text TEXT,
  est_salary_lpa_low REAL, est_salary_lpa_high REAL, salary_is_estimate INTEGER DEFAULT 1,
  description TEXT, skills TEXT, company_type TEXT,
  score REAL, score_breakdown TEXT, gaps TEXT, matched TEXT,
  status TEXT DEFAULT 'new',       -- new | shortlisted | queued | applied | needs_manual | skipped | failed
  first_seen TEXT, last_seen TEXT, notes TEXT, jd_tries INTEGER DEFAULT 0, jd_note TEXT
);
CREATE TABLE IF NOT EXISTS applications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT, portal TEXT, applied_at TEXT, mode TEXT, result TEXT, detail TEXT, screenshot TEXT,
  stage TEXT DEFAULT 'applied'     -- applied | viewed | assessment | interview | offer | rejected | ghosted
);
CREATE TABLE IF NOT EXISTS emails (
  id TEXT PRIMARY KEY,             -- Message-ID
  job_id TEXT, application_id INTEGER, received_at TEXT, sender TEXT, subject TEXT,
  snippet TEXT, category TEXT, company_guess TEXT, is_read INTEGER DEFAULT 0,
  account TEXT, to_addr TEXT, body TEXT, gmail_link TEXT
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  agent TEXT, started_at TEXT, finished_at TEXT, status TEXT, summary TEXT, log TEXT
);
CREATE TABLE IF NOT EXISTS prep (
  job_id TEXT PRIMARY KEY, generated_at TEXT, content TEXT
);
CREATE TABLE IF NOT EXISTS profile (
  id INTEGER PRIMARY KEY CHECK (id = 1), updated_at TEXT, raw_text TEXT, parsed TEXT
);
CREATE INDEX IF NOT EXISTS ix_jobs_score ON jobs(score DESC);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS ix_apps_job ON applications(job_id);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect():
    con = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con


_con = None


@contextmanager
def tx():
    global _con
    with _lock:
        if _con is None:
            _con = connect()
            _con.executescript(SCHEMA)
            # v1.0 recorded some submissions without a confirmation page: downgrade them so they get re-checked
            _con.execute("UPDATE jobs SET status='needs_manual' WHERE id IN (SELECT job_id FROM applications "
                         "WHERE result='applied' AND detail IN ('One-click apply confirmed','Submitted'))")
            _con.execute("UPDATE applications SET result='unverified', mode='unverified', "
                         "detail='Not confirmed by the site (older JobGrab) — check or re-apply' "
                         "WHERE result='applied' AND detail IN ('One-click apply confirmed','Submitted')")
            # v1.2.12: emails stored by v1.2.8–1.2.11 had headers and body swapped; drop and re-fetch them
            if _con.execute("PRAGMA user_version").fetchone()[0] < 2:
                cols = {r[1] for r in _con.execute("PRAGMA table_info(emails)")}
                for c in ("account", "to_addr", "body", "gmail_link"):
                    if c not in cols:
                        _con.execute(f"ALTER TABLE emails ADD COLUMN {c} TEXT")
                _con.execute("DELETE FROM emails")
                _con.execute("PRAGMA user_version=2")
            jcols = {r[1] for r in _con.execute("PRAGMA table_info(jobs)")}
            for c, t in (("jd_tries", "INTEGER DEFAULT 0"), ("jd_note", "TEXT")):
                if c not in jcols:
                    _con.execute(f"ALTER TABLE jobs ADD COLUMN {c} {t}")
            # v1.2.14: JD finder works on unknown layouts now — give every job without a JD fresh tries
            if _con.execute("PRAGMA user_version").fetchone()[0] < 3:
                _con.execute("UPDATE jobs SET jd_tries=0 WHERE description IS NULL OR description=''")
                _con.execute("PRAGMA user_version=3")
            # stage only means something for real submissions
            _con.execute("UPDATE applications SET stage=NULL WHERE result!='applied' AND stage='applied'")
            # titles/companies scraped as cp1252 mojibake ("â€”" for "—")
            for col in ("title", "company"):
                for r in _con.execute(f"SELECT id, {col} v FROM jobs WHERE {col} LIKE '%â€%' OR {col} LIKE '%â‚%' "
                                      f"OR {col} LIKE '%Ã%'").fetchall():
                    _con.execute(f"UPDATE jobs SET {col}=? WHERE id=?", (fix_text(r["v"]), r["id"]))
            _con.commit()
        try:
            yield _con
            _con.commit()
        except Exception:
            _con.rollback()
            raise


def rows(sql, args=()):
    with tx() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def one(sql, args=()):
    r = rows(sql, args)
    return r[0] if r else None


def exec_(sql, args=()):
    with tx() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


JSON_COLS = {"skills", "score_breakdown", "gaps", "matched", "parsed", "content"}


def decode(r):
    if r is None:
        return r
    for k in list(r):
        if k in JSON_COLS and isinstance(r[k], str):
            try:
                r[k] = json.loads(r[k])
            except json.JSONDecodeError:
                pass
    return r


def fix_text(v):
    """Undo UTF-8 read as cp1252 ('â€”' -> '—', 'Ã©' -> 'é'); leaves clean text alone."""
    if not isinstance(v, str) or not re.search(r"â€|â‚|Ã.|Â", v):
        return v
    try:
        return v.encode("cp1252").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return v.replace("â€”", "—").replace("â€“", "–").replace("â€™", "’").replace("Â", "")


def upsert_job(j):
    """Insert a newly discovered job, or refresh last_seen. Returns True if it was new."""
    ts = now()
    for k in ("title", "company", "location"):
        if k in j:
            j[k] = fix_text(j[k])
    existing = one("SELECT id, status FROM jobs WHERE id=?", (j["id"],))
    payload = {k: (json.dumps(v) if k in JSON_COLS and not isinstance(v, str) else v) for k, v in j.items()}
    if existing:
        sets = ", ".join(f"{k}=?" for k in payload if k not in ("id", "status", "first_seen"))
        exec_(f"UPDATE jobs SET {sets}, last_seen=? WHERE id=?",
              [v for k, v in payload.items() if k not in ("id", "status", "first_seen")] + [ts, j["id"]])
        return False
    payload.setdefault("first_seen", ts)
    payload["last_seen"] = ts
    cols = ", ".join(payload)
    exec_(f"INSERT INTO jobs ({cols}) VALUES ({', '.join('?' * len(payload))})", list(payload.values()))
    return True


def log_run(agent):
    return exec_("INSERT INTO runs (agent, started_at, status, log) VALUES (?,?,?,?)",
                 (agent, now(), "running", ""))


def finish_run(run_id, status, summary, log_lines):
    exec_("UPDATE runs SET finished_at=?, status=?, summary=?, log=? WHERE id=?",
          (now(), status, summary, "\n".join(log_lines)[-20000:], run_id))
