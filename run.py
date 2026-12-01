#!/usr/bin/env python3
"""JobGrab entrypoint.

  python run.py                      # web UI + scheduler (09:00 & 18:00 IST cycles, mail every 30 min)
  python run.py --once               # one full cycle now, then exit (use with cron/Task Scheduler if you prefer)
  python run.py --resume cv.docx     # load/replace your resume and re-score everything
  python run.py --connect naukri     # open a browser to log in to a portal once
"""
import argparse
import os
import sys
import threading
from pathlib import Path

# minimal .env loader (no python-dotenv dependency)
env = Path(__file__).with_name(".env")
if env.exists():
    for line in env.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))

from jobgrab import profile, scheduler, server  # noqa: E402
from jobgrab.agents import ScoreAgent  # noqa: E402
from jobgrab.browser import open_login  # noqa: E402
from jobgrab.portals import PORTALS  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--once", action="store_true")
ap.add_argument("--resume")
ap.add_argument("--connect", choices=list(PORTALS))
ap.add_argument("--no-scheduler", action="store_true")
ap.add_argument("--test-all", action="store_true", help="practice-run every job and write a debug bundle")
ap.add_argument("--bundle", action="store_true", help="zip recent login/scan snapshots + agent runs to upload")
ap.add_argument("--collect", action="store_true",
                help="walk the forms of queued jobs without submitting, collect every question, draft answers to review")
ap.add_argument("--limit", type=int, default=200)
ap.add_argument("--check-live", action="store_true", help="mark expired postings closed")
ap.add_argument("--precheck", action="store_true", help="read Greenhouse questions for all jobs")
ap.add_argument("--doctor", action="store_true", help="check setup and print fixes")
ap.add_argument("--reset-settings", action="store_true", help="drop UI-saved settings; use defaults + private/config.json")
ap.add_argument("--host", default=os.environ.get("JOBGRAB_HOST", "127.0.0.1"))
ap.add_argument("--port", type=int, default=int(os.environ.get("JOBGRAB_PORT", 8765)))
a = ap.parse_args()
import jobgrab as _jg
print(f"JobGrab v{_jg.__version__}", flush=True)

if a.test_all:
    from jobgrab.testrun import run as _t
    _t(a.limit)
elif a.bundle:
    from jobgrab.testrun import bundle_only
    bundle_only()
elif a.collect:
    from jobgrab.testrun import run as _t
    from jobgrab import qbank
    qbank.harvest()
    _t(a.limit or 60)
    n = qbank.propose_all()
    b = qbank.bank()
    need = sum(1 for i in b["items"] if i["status"] == "new")
    prop = sum(1 for i in b["items"] if i["status"] == "proposed")
    print(f"\nQuestion bank: {len(b['items'])} questions — {prop} proposed answers to review, {need} need your answer.")
    print("Open http://127.0.0.1:8765/#bank (start JobGrab with: python run.py) to review and approve them.")
elif a.check_live:
    from jobgrab.agents import LivenessAgent
    print(LivenessAgent().run(limit=a.limit))
elif a.precheck:
    from jobgrab import questions
    print(questions.check_all(a.limit))
elif a.doctor:
    from jobgrab.doctor import run as _doc
    sys.exit(_doc(a.port))
elif a.reset_settings:
    from jobgrab.config import CONFIG_PATH
    CONFIG_PATH.unlink(missing_ok=True)
    print("Settings reset to defaults + private/config.json")
elif a.resume:
    p = Path(a.resume)
    print(profile.save_resume(p.name, p.read_bytes())["skills"])
    print(ScoreAgent().run())
elif a.connect:
    from jobgrab.login import assisted_login
    assisted_login(a.connect)
elif a.once:
    print(scheduler.run_cycle("once"))
else:
    stop = threading.Event()
    if not a.no_scheduler:
        threading.Thread(target=scheduler.loop, args=(stop,), daemon=True).start()
    try:
        server.serve(a.host, a.port)
    finally:
        stop.set()
