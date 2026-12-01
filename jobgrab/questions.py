"""Pre-flight question check + answer bank.

For Greenhouse jobs the public board API lists every application question (label, type, options,
required) before any browser opens. We store them, work out which ones your saved answers already
cover, and collect the rest — de-duplicated across jobs — on the Answer bank page. Answer each once;
every job using that question becomes "ready" and can be applied to in one batch.
"""
import json
import re
import urllib.error
import urllib.request

from . import config, db
from .agents import SCREENING, _norm_label, learned_answers

GH_URL = re.compile(r"(?:job-boards|boards)\.(?:eu\.)?greenhouse\.io/(?:embed/job_app\?for=)?([\w-]+)/jobs/(\d+)", re.I)
GH_JID = re.compile(r"[?&]gh_jid=(\d+)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS questions (
  job_id TEXT, label_norm TEXT, label TEXT, type TEXT, options TEXT, required INTEGER,
  PRIMARY KEY (job_id, label_norm)
);
CREATE TABLE IF NOT EXISTS precheck (job_id TEXT PRIMARY KEY, checked_at TEXT, source TEXT, status TEXT, open_count INTEGER);
"""


def _ensure():
    with db.tx() as c:
        c.executescript(SCHEMA)


def _gh_ids(job):
    for u in (job.get("apply_url"), job.get("url")):
        m = GH_URL.search(u or "")
        if m:
            return m.group(1), m.group(2)
    src = job.get("source") or ""
    m = GH_JID.search(job.get("url") or "")
    if src.startswith("ats:") and m:
        return src.split(":", 1)[1], m.group(1)
    return None


def fetch_greenhouse(board, job_id):
    url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}?questions=true"
    req = urllib.request.Request(url, headers={"User-Agent": "JobGrab/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read())
    out = []
    for q in (data.get("questions") or []) + (data.get("location_questions") or []):
        fields = q.get("fields") or []
        visible = [f for f in fields if f.get("type") != "input_hidden"]
        if not visible:
            continue
        f = visible[0]
        out.append({"label": q.get("label") or f.get("name"), "type": f.get("type"),
                    "required": bool(q.get("required")),
                    "options": [v.get("label") for v in (f.get("values") or []) if v.get("label")]})
    return out


def answer_for(label, qtype, cfg):
    """Returns the answer we'd use, or None if this question still needs you."""
    if qtype == "input_file":
        return "resume" if re.search(r"resume|cv", label, re.I) else None
    learned = learned_answers().get(_norm_label(label))
    if learned:
        return learned
    key = next((k for rx, k in SCREENING if re.search(rx, label, re.I)), None)
    if key:
        val = cfg["answers"].get(key) or ("India" if key == "country" else None)
        if key == "requires_sponsorship_abroad":
            val = val or "No"
        if val:
            return val
    if qtype == "textarea" and cfg["apply"].get("ai_answers", "draft") != "off":
        return "(written from your resume)"
    return None


def check_job(job, cfg=None):
    """Store the job's questions and return (status, open_questions). status: ready | needs_answers | unknown."""
    _ensure()
    cfg = cfg or config.load()
    ids = _gh_ids(job)
    if not ids:
        return "unknown", []
    try:
        qs = fetch_greenhouse(*ids)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            db.exec_("UPDATE jobs SET status='closed', notes='Posting closed (Greenhouse 404)' WHERE id=?", (job["id"],))
            return "closed", []
        return "unknown", []
    except Exception as e:
        db.exec_("INSERT OR REPLACE INTO precheck VALUES (?,?,?,?,?)", (job["id"], db.now(), "greenhouse", f"error: {e}"[:200], None))
        return "unknown", []
    db.exec_("DELETE FROM questions WHERE job_id=?", (job["id"],))
    open_q = []
    for q in qs:
        n = _norm_label(q["label"])
        db.exec_("INSERT OR REPLACE INTO questions VALUES (?,?,?,?,?,?)",
                 (job["id"], n, q["label"], q["type"], json.dumps(q["options"]), int(q["required"])))
        if q["required"] and not answer_for(q["label"], q["type"], cfg):
            open_q.append(q)
    status = "ready" if not open_q else "needs_answers"
    db.exec_("INSERT OR REPLACE INTO precheck VALUES (?,?,?,?,?)", (job["id"], db.now(), "greenhouse", status, len(open_q)))
    return status, open_q


def check_all(limit=300):
    cfg = config.load()
    out = {"ready": 0, "needs_answers": 0, "unknown": 0, "closed": 0}
    for j in db.rows("SELECT * FROM jobs WHERE status NOT IN ('applied','skipped','closed') ORDER BY score DESC LIMIT ?", (limit,)):
        st, _ = check_job(db.decode(j), cfg)
        out[st] += 1
    return out


def answer_bank():
    """Unanswered required questions across all jobs, de-duplicated, most-shared first."""
    _ensure()
    cfg = config.load()
    rows = db.rows("SELECT q.*, j.title, j.company FROM questions q JOIN jobs j ON j.id=q.job_id "
                   "WHERE q.required=1 AND j.status NOT IN ('applied','skipped','closed')")
    bank = {}
    for r in rows:
        if answer_for(r["label"], r["type"], cfg):
            continue
        b = bank.setdefault(r["label_norm"], {"label_norm": r["label_norm"], "label": r["label"], "type": r["type"],
                                              "options": json.loads(r["options"] or "[]"), "jobs": []})
        b["jobs"].append(f"{r['company']} — {r['title']}")
    return sorted(bank.values(), key=lambda b: -len(b["jobs"]))


def save_answers(answers):
    """answers: {label_norm: value}. Stored with your other learned answers."""
    la = learned_answers()
    for k, v in answers.items():
        if v is not None and str(v).strip():
            la[_norm_label(k)] = str(v).strip()
    (config.DATA / "learned_answers.json").write_text(json.dumps(la, indent=2, ensure_ascii=False))
    return len(answers)


def ready_jobs():
    _ensure()
    check_ids = [r["job_id"] for r in db.rows("SELECT job_id FROM precheck WHERE source='greenhouse'")]
    cfg = config.load()
    ready = []
    for jid in check_ids:
        qs = db.rows("SELECT label, type, required FROM questions WHERE job_id=?", (jid,))
        if all(not q["required"] or answer_for(q["label"], q["type"], cfg) for q in qs):
            j = db.one("SELECT id, status FROM jobs WHERE id=?", (jid,))
            if j and j["status"] not in ("applied", "skipped", "closed"):
                ready.append(jid)
    return ready
