"""One final outcome per job, from its latest application attempt.

applied          confirmation page / 'Applied' state seen — the only outcome that counts as sent
waiting_answers  stopped only for questions without an approved answer; re-queues itself after you approve them
needs_account    Workday / iCIMS / SuccessFactors / Taleo / Oracle: needs your own account (Finish now)
login_needed     the job board's session expired (Portals & agents → Finish login)
blocked          captcha / 'confirm you are human' that didn't clear by itself
failed           technical (button not found, stuck, no confirmation…): retried automatically up to 2 more times
closed           posting closed or removed
practice         practice run reached the final submit (nothing sent)
"""
import csv
import io
import re

from . import db

ORDER = ["applied", "waiting_answers", "needs_account", "login_needed", "blocked", "failed", "closed", "practice"]
LABEL = {"applied": "Applied", "waiting_answers": "Waiting for your answers", "needs_account": "Needs a company account",
         "login_needed": "Login needed", "blocked": "Blocked by a check", "failed": "Failed (auto-retry)",
         "closed": "Closed", "practice": "Practice run"}
MAX_TRIES = 3


def classify(result, detail):
    d = detail or ""
    if result == "applied":
        return "applied"
    if result == "waiting_answers" or re.search(r"Needs your answer|drafted answer|waiting for .* answer", d, re.I):
        return "waiting_answers"
    if result == "closed":
        return "closed"
    if result == "dry_run":
        return "practice"
    if re.search(r"needs your own account|requires (creating )?an account|Company portal|account for this company", d, re.I):
        return "needs_account"
    if re.search(r"sign-in needed|not signed in|finish login|login to apply|session expired", d, re.I):
        return "login_needed"
    if re.search(r"human|captcha|blocked|access denied|security check", d, re.I):
        return "blocked"
    return "failed"


def latest(days=None):
    where = "WHERE a.applied_at > datetime('now', ?)" if days else ""
    args = (f"-{int(days)} days",) if days else ()
    rows = db.rows(
        "SELECT a.*, j.title, j.company, j.url, j.score, j.status job_status, "
        "(SELECT COUNT(*) FROM applications a2 WHERE a2.job_id=a.job_id AND a2.result!='dry_run') tries "
        "FROM applications a JOIN jobs j ON j.id=a.job_id "
        "WHERE a.id IN (SELECT MAX(id) FROM applications GROUP BY job_id) " + (where.replace("WHERE", "AND") if where else "")
        + " ORDER BY a.applied_at DESC", args)
    out = []
    for r in rows:
        d = dict(r)
        d["outcome"] = classify(r["result"], r["detail"])
        if d["job_status"] == "closed" and d["outcome"] != "applied":
            d["outcome"] = "closed"
        if d["outcome"] == "failed" and (r["tries"] or 0) >= MAX_TRIES:
            d["outcome_note"] = f"gave up after {r['tries']} tries"
        out.append(d)
    return out


def summary(days=None):
    rows = latest(days)
    counts = {k: 0 for k in ORDER}
    for r in rows:
        counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
    attempted = sum(v for k, v in counts.items() if k != "practice")
    return {"counts": counts, "labels": LABEL, "order": ORDER, "rows": rows, "attempted": attempted,
            "auto_rate": round(100 * counts["applied"] / attempted) if attempted else 0}


def requeue_failed():
    """Technical failures get up to MAX_TRIES attempts in total, one per run."""
    n = 0
    for r in latest():
        if r["outcome"] == "failed" and (r["tries"] or 0) < MAX_TRIES and r["job_status"] in ("needs_manual", "failed"):
            db.exec_("UPDATE jobs SET status='new' WHERE id=?", (r["job_id"],))
            n += 1
    return n


def to_csv(days=None):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["date", "outcome", "company", "title", "portal", "score", "tries", "reason", "link"])
    for r in latest(days):
        w.writerow([r["applied_at"][:16], LABEL.get(r["outcome"], r["outcome"]), r["company"], r["title"], r["portal"],
                    r["score"], r["tries"], r["detail"], r["url"]])
    return buf.getvalue()
