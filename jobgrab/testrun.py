"""python run.py --test-all : practice-run every job, then write a report + a debug bundle to upload.

Practice mode fills every form and stops before the final Submit, so nothing is sent. For each job
that would not go through, the bundle holds a screenshot, the page HTML and an inventory of every
form field (label, type, required, filled). Upload data/reports/debug_bundle_<time>.zip to the chat
and every failure can be fixed in one pass.
"""
import html
import json
import time
import zipfile
from datetime import datetime

from . import config, db, questions
from .agents import ApplyAgent
from .config import DATA, SHOTS_DIR

REPORTS = DATA / "reports"
DEBUG = DATA / "debug"


def run(limit=200, only_status=None):
    REPORTS.mkdir(exist_ok=True)
    DEBUG.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    cfg = config.load()
    cfg["apply"]["dry_run"] = True          # never submits during a test
    where = "status NOT IN ('applied','skipped','closed')" if not only_status else "status=?"
    args = () if not only_status else (only_status,)
    jobs = [db.decode(r) for r in db.rows(f"SELECT * FROM jobs WHERE {where} ORDER BY score DESC LIMIT {int(limit)}", args)]
    print(f"Testing {len(jobs)} jobs in practice mode (nothing is submitted)…", flush=True)
    pre = questions.check_all(len(jobs))
    print(f"Greenhouse pre-check: {pre}", flush=True)

    results = []
    for n, j in enumerate(jobs, 1):
        before = db.one("SELECT MAX(id) m FROM applications")["m"] or 0
        status_before = j["status"]
        agent = ApplyAgent(cfg)
        agent.debug_dir = DEBUG / stamp
        t = time.time()
        try:
            agent.run(job_ids=[j["id"]], interactive=False)   # a test never waits for you
        except Exception as e:
            print(f"  crash: {e}", flush=True)
        rec = db.one("SELECT * FROM applications WHERE id>? AND job_id=? ORDER BY id DESC LIMIT 1", (before, j["id"]))
        if (rec or {}).get("result") != "closed":   # closed postings stay closed; everything else is restored
            db.exec_("UPDATE jobs SET status=? WHERE id=?", (status_before, j["id"]))
        if rec:
            db.exec_("DELETE FROM applications WHERE id=?", (rec["id"],))          # …and the history clean
        outcome = (rec or {}).get("result", "no attempt")
        verdict = "would apply" if outcome == "dry_run" else outcome
        results.append({"n": n, "job": j, "verdict": verdict, "detail": (rec or {}).get("detail", ""),
                        "shot": (rec or {}).get("screenshot"), "secs": round(time.time() - t)})
        print(f"[{n}/{len(jobs)}] {verdict:13} {j['company'][:24]:24} {j['title'][:44]}  {(rec or {}).get('detail','')[:90]}", flush=True)

    report = REPORTS / f"test_{stamp}.html"
    report.write_text(_html(results, stamp), encoding="utf-8")
    bundle = REPORTS / f"debug_bundle_{stamp}.zip"
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(report, report.name)
        z.writestr("results.json", json.dumps([{**{k: v for k, v in r.items() if k != "job"},
                                                "job": {k: r["job"].get(k) for k in ("id", "source", "title", "company", "url", "apply_url")}}
                                               for r in results], indent=1, default=str))
        for f in (DEBUG / stamp).glob("*") if (DEBUG / stamp).exists() else []:
            z.write(f, f"debug/{f.name}")
        _add_login_scan(z)
        for r in results:
            if r["shot"] and (SHOTS_DIR / r["shot"]).exists():
                z.write(SHOTS_DIR / r["shot"], f"screenshots/{r['shot']}")
    ok = sum(r["verdict"] == "would apply" for r in results)
    print(f"Closed postings removed from the queue: {sum(r['verdict'] == 'closed' for r in results)}")
    print(f"\nWould apply: {ok}/{len(results)}.\nReport: {report}\nUpload this file to the chat: {bundle}", flush=True)
    return bundle


def _html(results, stamp):
    rows = "".join(
        f"<tr class='{'ok' if r['verdict']=='would apply' else 'bad'}'><td>{r['n']}</td><td>{html.escape(r['verdict'])}</td>"
        f"<td><a href='{html.escape(r['job'].get('url') or '')}'>{html.escape(r['job']['title'])}</a><br><small>{html.escape(r['job']['company'] or '')} · {html.escape(r['job']['source'])}</small></td>"
        f"<td><small>{html.escape(r['detail'] or '')}</small></td><td>{r['secs']}s</td></tr>" for r in results)
    ok = sum(r["verdict"] == "would apply" for r in results)
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>JobGrab test {stamp}</title><style>
body{{font:14px system-ui;margin:24px;color:#111}}table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:6px;text-align:left;vertical-align:top}}
.ok td:nth-child(2){{color:#137333;font-weight:600}}.bad td:nth-child(2){{color:#b3261e;font-weight:600}}</style></head><body>
<h1>Practice run — {ok} of {len(results)} would apply</h1><p>Nothing was submitted. Upload the debug bundle zip to the chat to get the failures fixed.</p>
<table><tr><th>#</th><th>Result</th><th>Job</th><th>Where it stopped</th><th>Time</th></tr>{rows}</table></body></html>"""


def _add_login_scan(z, days=3):
    """Login and scan snapshots (data/debug/login_*, scan_*) from the last few days."""
    import time as _t
    for f in sorted(DEBUG.glob("login_*")) + sorted(DEBUG.glob("scan_*")):
        if _t.time() - f.stat().st_mtime < days * 86400:
            z.write(f, f"debug/{f.name}")


def bundle_only():
    """python run.py --bundle : zip recent login/scan snapshots + agent runs without a practice run."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    REPORTS.mkdir(parents=True, exist_ok=True)
    bundle = REPORTS / f"debug_bundle_{stamp}.zip"
    from . import db
    runs = [dict(r) for r in db.rows("SELECT * FROM runs ORDER BY rowid DESC LIMIT 200")] if _has_runs(db) else []
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("agent_runs.json", json.dumps(runs, indent=1, default=str))
        _add_login_scan(z)
    print(f"Upload this file to the chat: {bundle}", flush=True)
    return bundle


def _has_runs(db):
    try:
        db.rows("SELECT 1 FROM runs LIMIT 1")
        return True
    except Exception:
        return False
