"""Question bank: every question JobGrab meets on an application form, a proposed answer for each,
and the answers you approved — reused on every later form without asking again.

Flow
  1. collect   every field seen while applying (label, kind, dropdown options, required, which jobs)
  2. propose   the Answer agent drafts an answer per question from Settings, your resume and fixed rules
               (status "proposed"); questions only you can answer stay "needs answer"
  3. approve   you approve / edit / reject on the Answer bank page (one by one or a whole type at once)
  4. reuse     approved answers fill forms unattended; similar wording matches through local similarity
               search (no internet, no AI needed); {company} {title} {city} are filled in per job
  5. release   jobs that stopped only for missing answers ("waiting for answers") go back in the queue
               as soon as every question they need is approved
"""
import json
import math
import re
from collections import Counter

from . import config, db

SCHEMA = """
CREATE TABLE IF NOT EXISTS qa (
  label_norm TEXT PRIMARY KEY, label TEXT, qtype TEXT, kind TEXT, options TEXT, required INTEGER DEFAULT 0,
  seen_count INTEGER DEFAULT 0, jobs TEXT, first_seen TEXT, last_seen TEXT,
  answer TEXT, status TEXT DEFAULT 'new', source TEXT, confidence REAL, note TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS qa_wait (job_id TEXT, label_norm TEXT, since TEXT, PRIMARY KEY (job_id, label_norm));
"""
STATUSES = ("new", "proposed", "approved", "rejected")

# question type, first match wins (order matters: sanctions mention "citizen", EEO before generic yes/no)
TYPES = [
    ("sanctions", r"cuba|iran|north korea|syria|crimea|sanction|embargo"),
    ("eeo", r"\bgender\b|pronoun|\brace\b|ethnic|veteran|disabilit|sexual orientation|transgender|hispanic|latin[oa]"),
    ("consent", r"consent|privacy (policy|notice)|i (agree|acknowledge|confirm|certify|understand)|terms (and|&) conditions|"
                r"data (processing|protection)|gdpr|background (check|verification)|information (provided )?is (true|accurate)"),
    ("restrictions", r"non-?compete|post-?employment|restrictive covenant|employment agreement|non-?solicit"),
    ("worked_here", r"(previously|ever|before)\s+(been\s+)?(worked|employed)\s+(for|at|by)|former (employee|intern)|"
                    r"have you (ever )?(worked|been employed) (for|at|by)"),
    ("relatives", r"relative|family member|related to (any|an) employee|know anyone (who )?work"),
    ("how_heard", r"how did you (hear|find|learn|come across)|source of (this )?(application|referral)|where did you (see|find)"),
    ("sponsorship", r"sponsor"),
    ("work_auth", r"authori[sz]ed to work|work authori[sz]ation|right to work|work permit|eligible to work|legally (able|allowed)"),
    ("citizenship", r"citizen(ship)?|nationality"),
    ("relocation", r"relocat"),
    ("current_pay", r"current (ctc|salary|compensation|package|fixed|annual)"),
    ("expected_pay", r"expected (ctc|salary|compensation)|salary expectation|desired (salary|pay|compensation)|"
                     r"compensation expectation|expectations? (on|for) (salary|compensation)"),
    ("pay_other", r"\b(ctc|salary|compensation|lpa|esops?|variable pay|bonus|lakhs?)\b"),
    ("notice", r"notice period|how soon|earliest (start|joining|date)|joining date|available to (start|join)|start date|"
               r"availability"),
    ("experience_years", r"years? of (relevant |total |professional |overall )?experience|how many years|total experience|"
                         r"experience \(in years\)|experience in years"),
    ("location", r"current(ly)? (location|city|based|residing)|where are you (currently )?(located|based|living)|"
                 r"are you (currently )?(located|based|living|residing) in|preferred location"),
    ("company_current", r"current (company|employer|organi[sz]ation|designation|title|role)|present employer"),
    ("education", r"\bdegree\b|university|college|graduat|education|highest qualification|\bgpa\b|cgpa|percentage in"),
    ("language", r"\blanguages?\b|english proficiency|fluen"),
    ("shift_travel", r"\bshifts?\b|night|travel|on-?site|hybrid|work from office|\bwfo\b|office \d|days a week"),
    ("motivation", r"why (do|would) you|why (this|our|are you)|interest(ed)? in (this|our|joining)|cover letter|"
                   r"tell us about yourself|motivat|what excites you|why should we"),
    ("tool_experience", r"(experience|worked|hands[- ]on|proficien\w*|familiar|knowledge|exposure|expertise)\s+(with|in|of|on|using)|"
                        r"have you (used|implemented|built|designed|worked)"),
    ("contact", r"\b(name|e-?mail|phone|mobile|linkedin|github|portfolio|website|address|pin ?code|zip|postal)\b"),
    ("other", r"."),
]
TYPE_RX = [(t, re.compile(rx, re.I)) for t, rx in TYPES]
TYPE_LABEL = {
    "sanctions": "Sanctions / export control", "eeo": "Equal-opportunity (voluntary)", "consent": "Consent & declarations",
    "restrictions": "Non-compete / restrictions", "worked_here": "Worked here before", "relatives": "Relatives at company",
    "how_heard": "How did you hear", "sponsorship": "Visa sponsorship", "work_auth": "Work authorisation",
    "citizenship": "Citizenship", "relocation": "Relocation", "current_pay": "Current pay", "expected_pay": "Expected pay",
    "pay_other": "Other pay questions", "notice": "Notice / start date", "experience_years": "Years of experience",
    "location": "Location", "company_current": "Current employer", "education": "Education", "language": "Languages",
    "shift_travel": "Shifts / travel / office", "motivation": "Motivation / why us", "tool_experience": "Tool & skill experience",
    "contact": "Contact details", "other": "Other",
}
# answered per job by a rule (shown so you can approve the rule itself)
RULE_TYPES = {
    "how_heard": "⟨auto⟩ the job board the job came from (Indeed, LinkedIn, Naukri…), else 'Company website'",
    "worked_here": "⟨auto⟩ Yes if the company is on your resume, otherwise No",
    "sponsorship": "⟨auto⟩ No for roles in India; your Settings answer for roles abroad",
}
STOP = set("a an the of to in on for and or with your you are is do does did have has been be by at as this that "
           "please any if what which how who when where will would can could should our we us it its from".split())


def _ensure():
    with db.tx() as c:
        c.executescript(SCHEMA)


def norm(label):
    t = re.sub(r"\s+", " ", (label or "").lower().replace("*", " "))
    t = re.sub(r"^\s*(mandatory|optional|required)?\s*question\s*\d*\s*[:.)-]?\s*", "", t)
    t = re.sub(r"^\s*(yes|no)\s*:\s*", "", t)
    t = re.sub(r"^\s*\d+[.)]\s*", "", t)
    return re.sub(r"[^a-z0-9 ]+", "", t).strip()[:200]


def qtype(label):
    return next(t for t, rx in TYPE_RX if rx.search(label or ""))


def _stem(w):
    for suf in ("ations", "ation", "ing", "ies", "ed", "es", "s"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


def _tokens(s):
    return [_stem(w) for w in re.findall(r"[a-z0-9+#{}]+", (s or "").lower()) if w not in STOP and len(w) > 1]


def generalise(label, company):
    """'Why do you want to join Acme?' -> 'Why do you want to join {company}?' so one answer fits every employer."""
    c = (company or "").strip()
    if len(c) < 2 or not label:
        return label
    names = {c} | {re.sub(r"\b(inc|ltd|llc|pvt|private|limited|technologies|corp(oration)?)\b\.?", "", c, flags=re.I).strip(" ,.")}
    for n in sorted((n for n in names if len(n) > 1), key=len, reverse=True):
        label = re.sub(rf"\b{re.escape(n)}\b", "{company}", label, flags=re.I)
    return label


# questions of these types mean the same thing however they're worded: match more loosely
TYPE_SIM = {"motivation": 0.45, "sanctions": 0.45, "restrictions": 0.5, "how_heard": 0.5, "worked_here": 0.5,
            "relocation": 0.6, "notice": 0.6, "expected_pay": 0.6, "current_pay": 0.6, "citizenship": 0.6,
            "work_auth": 0.6, "sponsorship": 0.6, "relatives": 0.55}


# ---------------------------------------------------------------- collect
def record(job_id, fields):
    """fields: [{label, kind, options, required, answered}] seen on one application."""
    if not fields:
        return
    _ensure()
    now = db.now()
    j = db.one("SELECT company FROM jobs WHERE id=?", (job_id,)) if job_id else None
    for f in fields:
        f = dict(f, label=generalise(f.get("label"), j["company"] if j else ""))
        k = norm(f.get("label"))
        if len(k) < 3:
            continue
        row = db.one("SELECT jobs, options, seen_count FROM qa WHERE label_norm=?", (k,))
        opts = [o for o in (f.get("options") or []) if o and o.strip()][:60]
        if row:
            jobs = json.loads(row["jobs"] or "[]")
            if job_id and job_id not in jobs:
                jobs = (jobs + [job_id])[-50:]
            old = json.loads(row["options"] or "[]")
            db.exec_("UPDATE qa SET seen_count=?, jobs=?, last_seen=?, options=?, required=MAX(required, ?) WHERE label_norm=?",
                     (len(jobs), json.dumps(jobs), now, json.dumps(old or opts), 1 if f.get("required") else 0, k))
        else:
            a, lab, sim = lookup(f.get("label")) if f.get("answered") else (None, None, 0)
            if a and sim < 1:      # answered on the form through a similar approved question: nothing to review
                st, ans, src, note = "approved", a, "matched", f"Same answer as the approved question: {lab} ({int(sim * 100)}% similar)"
            else:
                st, ans, src, note = "new", None, None, None
            db.exec_("INSERT INTO qa (label_norm, label, qtype, kind, options, required, seen_count, jobs, first_seen, "
                     "last_seen, status, answer, source, note, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (k, (f.get("label") or "")[:400], qtype(f.get("label")), f.get("kind") or "text", json.dumps(opts),
                      1 if f.get("required") else 0, 1 if job_id else 0, json.dumps([job_id] if job_id else []),
                      now, now, st, ans, src, note, now))


def hold(job_id, labels):
    """The job stopped only because these questions have no approved answer: park it until they do."""
    _ensure()
    now = db.now()
    j = db.one("SELECT company FROM jobs WHERE id=?", (job_id,))
    for lab in labels:
        lab = generalise(lab, j["company"] if j else "")
        k = norm(lab)
        if len(k) >= 3:
            db.exec_("INSERT OR IGNORE INTO qa_wait (job_id, label_norm, since) VALUES (?,?,?)", (job_id, k, now))
            if not db.one("SELECT 1 FROM qa WHERE label_norm=?", (k,)):
                record(job_id, [{"label": lab, "required": True}])
    db.exec_("UPDATE jobs SET status='waiting_answers' WHERE id=?", (job_id,))


# ---------------------------------------------------------------- lookup (used while filling forms)
_INDEX = None


def _index():
    global _INDEX
    if _INDEX is None:
        _ensure()
        rows = db.rows("SELECT label_norm, label, qtype, answer FROM qa WHERE status='approved' AND answer IS NOT NULL "
                       "AND answer!=''")
        docs = [(r, Counter(_tokens(r["label"]))) for r in rows]
        df = Counter(t for _, c in docs for t in c)
        n = max(len(docs), 1)
        idf = {t: math.log((n + 1) / (v + 0.5)) + 1 for t, v in df.items()}
        vecs = []
        for r, c in docs:
            v = {t: c[t] * idf.get(t, 1.0) for t in c}
            vecs.append((r, v, math.sqrt(sum(x * x for x in v.values())) or 1.0))
        _INDEX = (vecs, idf)
    return _INDEX


def invalidate():
    global _INDEX
    _INDEX = None


def lookup(label, job=None, min_sim=0.78):
    """Approved answer for this question: exact wording first, then the most similar approved question of the
    same type. Returns (answer, matched_label, similarity) or (None, None, 0)."""
    label = generalise(label, (job or {}).get("company"))
    k = norm(label)
    if len(k) < 3:
        return None, None, 0
    _ensure()
    row = db.one("SELECT answer, label FROM qa WHERE label_norm=? AND status='approved'", (k,))
    if row and row["answer"]:
        return fill_placeholders(row["answer"], job), row["label"], 1.0
    vecs, idf = _index()
    if not vecs:
        return None, None, 0
    c = Counter(_tokens(label))
    q = {t: c[t] * idf.get(t, 1.0) for t in c}
    qn = math.sqrt(sum(x * x for x in q.values())) or 1.0
    t = qtype(label)
    best, sim = None, 0.0
    for r, v, vn in vecs:
        if r["qtype"] != t:
            continue
        s = sum(q[w] * v.get(w, 0) for w in q) / (qn * vn)
        if s > sim:
            best, sim = r, s
    if best and sim >= min(min_sim, TYPE_SIM.get(t, min_sim)):
        return fill_placeholders(best["answer"], job), best["label"], round(sim, 2)
    return None, None, round(sim, 2)


def fill_placeholders(answer, job):
    job = job or {}
    city = job.get("city") or (job.get("location") or "").split(",")[0]
    return (answer or "").replace("{company}", job.get("company") or "your company") \
        .replace("{title}", job.get("title") or "this role").replace("{city}", city or "the role's location")


# ---------------------------------------------------------------- propose (the Answer agent)
DECLINE = "Decline to self-identify"


def propose_one(row, cfg, prof_ok=True):
    """(answer, source, confidence, note) or (None, reason, 0, note) for questions only you can answer."""
    from .agents import SCREENING
    from . import answerer
    label, t = row["label"], row["qtype"]
    ans = cfg["answers"]
    opts = json.loads(row["options"] or "[]")
    if t in RULE_TYPES:
        return RULE_TYPES[t], "rule", 0.9, "Worked out per job — approve to use the rule"
    key = next((k for rx, k in SCREENING if re.search(rx, label, re.I)), None)
    val = ans.get(key) if key else None
    if t == "eeo":
        pick = next((o for o in opts if re.search(r"decline|prefer not|don.?t wish|not to (say|disclose)|rather not", o, re.I)), None)
        return pick or DECLINE, "rule", 0.7, "Voluntary question — declining is always allowed. Change it if you prefer to answer"
    if t == "consent":
        pick = next((o for o in opts if re.search(r"^(yes|i agree|i accept|i acknowledge|i confirm|i consent)", o, re.I)), None)
        return pick or "Yes", "rule", 0.6, "Approving means JobGrab agrees to this employer statement on your behalf on every form"
    if t in ("sanctions", "restrictions", "citizenship", "education", "language", "shift_travel", "company_current"):
        if val:
            return str(val), "settings", 0.9, "From your Settings"
        return None, "needs your answer", 0, {
            "sanctions": "Legal declaration — only you can answer (usually 'No')",
            "restrictions": "Depends on your current / earlier employment contracts",
            "citizenship": "Your nationality / citizenships",
            "education": "Degree, university, year — not on the resume in a form JobGrab can read reliably",
            "language": "Languages you speak and your level",
            "shift_travel": "Your preference for shifts, travel or office days",
            "company_current": "What to say while you're between roles",
        }[t]
    if t == "relatives":
        return "No", "rule", 0.5, "Assumed No — change it if you have a relative working at a company you apply to"
    if val not in (None, ""):
        if t in ("current_pay", "expected_pay") and re.search(r"lakh|lpa|inr|₹", label, re.I) is None and str(val).isdigit():
            return f"{val} LPA", "settings", 0.85, "From your Settings (₹ lakhs per year)"
        return str(val), "settings", 0.9, "From your Settings"
    if t == "experience_years":
        tools = answerer._tools_in(label) if prof_ok else []
        if not tools and ans.get("total_experience_years"):
            return str(ans["total_experience_years"]), "settings", 0.85, "Total experience from Settings"
        return None, "needs your answer", 0, f"How many years with {', '.join(tools) or 'this'} — JobGrab won't guess years per tool"
    if t == "motivation":
        from . import profile
        pr = (profile.get() or {}).get("parsed", {}) if prof_ok else {}
        yrs = pr.get("years_experience")
        top = [x for x in pr.get("skills", []) if x not in ("Agile", "Linux")][:3]
        lead = (f"With {yrs}+ years" if yrs else "With my experience") + (f" in {', '.join(top)}" if top else "")
        return (f"{lead}, the {{title}} role at {{company}} matches the platform and delivery work I do best, and I'd "
                f"like to bring that to a team that ships at scale."), \
            "template", 0.4, "A reusable template built from your resume — {title} and {company} are filled in per job. Rewrite it in your own words"
    if prof_ok and (row["kind"] in ("textarea", "text") or t == "tool_experience"):
        yn = answerer.yes_no_experience(label) if t == "tool_experience" else None
        if yn and (row["kind"] in ("radio", "select") or len(label) < 160):
            return yn, "resume", 0.75, "From your resume's skills and project lines"
        if row["kind"] == "textarea" or t == "tool_experience":
            text, src = answerer.draft(label, None, 600)
            if text:
                return text, "resume", 0.55, "Drafted from your resume — check it says what you'd say"
            return None, "needs your answer", 0, src
    if row["kind"] in ("radio", "select") and opts:
        return None, "needs your answer", 0, "Pick one of the options"
    return None, "needs your answer", 0, "No rule or setting covers this question"


def propose_all(cfg=None):
    """Draft answers for every question that has none yet. Never overwrites approved or edited answers."""
    _ensure()
    cfg = cfg or config.load()
    from . import profile
    prof_ok = bool(profile.get())
    n = 0
    for r in db.rows("SELECT * FROM qa WHERE status='new' AND (answer IS NULL OR answer='')"):
        a, src, conf, note = propose_one(r, cfg, prof_ok)
        if a:
            st = "approved" if src == "settings" else "proposed"     # your own Settings answers need no second review
            db.exec_("UPDATE qa SET answer=?, status=?, source=?, confidence=?, note=?, updated_at=? WHERE label_norm=?",
                     (a, st, src, conf, (note + " — change it in Settings") if st == "approved" else note, db.now(),
                      r["label_norm"]))
            n += 1
        else:
            db.exec_("UPDATE qa SET note=?, source=?, updated_at=? WHERE label_norm=?",
                     (note if isinstance(note, str) else src, src, db.now(), r["label_norm"]))
    invalidate()
    return n


# ---------------------------------------------------------------- review (Answer bank page)
def bank():
    _ensure()
    rows = db.rows("SELECT * FROM qa ORDER BY CASE status WHEN 'new' THEN 0 WHEN 'proposed' THEN 1 WHEN 'approved' THEN 2 "
                   "ELSE 3 END, required DESC, seen_count DESC, last_seen DESC")
    waiting = {r["label_norm"]: r["n"] for r in db.rows(
        "SELECT w.label_norm, COUNT(*) n FROM qa_wait w JOIN jobs j ON j.id=w.job_id WHERE j.status='waiting_answers' "
        "GROUP BY w.label_norm")}
    out = []
    for r in rows:
        d = dict(r)
        d["options"] = json.loads(r["options"] or "[]")
        d["jobs"] = len(json.loads(r["jobs"] or "[]"))
        d["waiting"] = waiting.get(r["label_norm"], 0)
        d["type_label"] = TYPE_LABEL.get(r["qtype"], r["qtype"])
        out.append(d)
    return {"items": out, "waiting_jobs": db.one("SELECT COUNT(*) n FROM jobs WHERE status='waiting_answers'")["n"],
            "ready_jobs": len(ready_jobs()), "types": TYPE_LABEL}


def update(items):
    """items: [{label_norm, answer?, status?}] — status approved / rejected / proposed."""
    _ensure()
    n = 0
    for it in items:
        k = it.get("label_norm")
        if not k:
            continue
        sets, args = [], []
        if "answer" in it:
            new = (it["answer"] or "").strip() or None
            cur = db.one("SELECT answer FROM qa WHERE label_norm=?", (k,))
            sets.append("answer=?")
            args.append(new)
            if cur and (cur["answer"] or None) != new:
                sets.append("source='you'")
        if it.get("status") in STATUSES:
            sets.append("status=?")
            args.append(it["status"])
        if not sets:
            continue
        sets.append("updated_at=?")
        args += [db.now(), k]
        db.exec_(f"UPDATE qa SET {', '.join(sets)} WHERE label_norm=?", args)
        n += 1
    # an approved question with no answer is not usable
    db.exec_("UPDATE qa SET status='new' WHERE status='approved' AND (answer IS NULL OR answer='')")
    invalidate()
    released = release()
    return {"updated": n, "released": released}


def release():
    """Jobs waiting only on questions that now have approved answers go back to the apply queue."""
    _ensure()
    ids = ready_jobs()
    for jid in ids:
        db.exec_("UPDATE jobs SET status='new' WHERE id=? AND status='waiting_answers'", (jid,))
        db.exec_("DELETE FROM qa_wait WHERE job_id=?", (jid,))
    return ids


def ready_jobs():
    out = []
    for r in db.rows("SELECT id FROM jobs WHERE status='waiting_answers'"):
        need = [w["label_norm"] for w in db.rows("SELECT label_norm FROM qa_wait WHERE job_id=?", (r["id"],))]
        if all(_approved(k) for k in need):
            out.append(r["id"])
    return out


def _approved(k):
    row = db.one("SELECT label, status, answer FROM qa WHERE label_norm=?", (k,))
    if not row:
        return False
    if row["status"] == "approved" and row["answer"]:
        return True
    return lookup(row["label"])[0] is not None


# ---------------------------------------------------------------- import what JobGrab already knows
def harvest():
    """One-time import: answers you typed during hand-offs (approved — they're yours), Greenhouse pre-check
    questions, and 'Needs your answer: …' reasons on past applications (those jobs start waiting)."""
    _ensure()
    from .agents import learned_answers
    n = 0
    for k, v in (learned_answers() or {}).items():
        lab = k
        if not db.one("SELECT 1 FROM qa WHERE label_norm=?", (norm(lab),)):
            record(None, [{"label": lab, "kind": "text"}])
        db.exec_("UPDATE qa SET answer=?, status='approved', source='you', confidence=1, note='Typed by you during an "
                 "application', updated_at=? WHERE label_norm=? AND status!='approved'", (v, db.now(), norm(lab)))
        n += 1
    try:
        for q in db.rows("SELECT q.job_id, q.label, q.type, q.options, q.required FROM questions q"):
            record(q["job_id"], [{"label": q["label"], "kind": "select" if q["options"] not in (None, "[]") else "text",
                                  "options": json.loads(q["options"] or "[]"), "required": q["required"]}])
    except Exception:
        pass
    for a in db.rows("SELECT a.job_id, a.detail FROM applications a JOIN jobs j ON j.id=a.job_id "
                     "WHERE a.result='needs_manual' AND a.detail LIKE 'Needs your answer:%' "
                     "AND j.status NOT IN ('applied','closed','skipped')"):
        m = re.match(r"Needs your answer:\s*(.+?)(?:\s*\((?:no single option|\+\d+ more)|\s+—\s+(?:open|not submitted)|$)",
                     a["detail"] or "")
        if m:
            hold(a["job_id"], [m.group(1).strip()])
    invalidate()
    return n
