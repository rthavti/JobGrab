#!/usr/bin/env python3
"""Load the researched seed jobs + resume, score, build prep, and export web/demo-data.json
(the UI falls back to this file when the backend is not running)."""
import json
import sys
from pathlib import Path

from jobgrab import db, prep, profile
from jobgrab.agents import PrepAgent, ScoreAgent, job_id

root = Path(__file__).parent
seed = []
for seed_file in sorted((root / "seed").glob("*.json")) if (root / "seed").exists() else []:
    seed += json.loads(seed_file.read_text())                       # every researched list in seed/
for j in seed:
    j["id"] = job_id(j["source"], j["url"], j["title"], j["company"])
    db.upsert_job(j)

resume = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else None
if resume and not resume.is_file():
    sys.exit(f"Resume not found: {resume.resolve()}\nPass the full path, e.g.  python seed.py \"C:\\Users\\you\\Downloads\\Resume.docx\"")
if not resume and not profile.get():
    sys.exit("No resume loaded yet. Run:  python seed.py <path-to-resume.docx|pdf>")
if resume:
    profile.save_resume(resume.name, resume.read_bytes())
print(ScoreAgent().run())
print(PrepAgent().run())

from jobgrab.server import list_jobs, stats  # noqa: E402

jobs = list_jobs({})
demo = {"stats": stats(), "jobs": jobs, "profile": profile.get()["parsed"],
        "prep": {j["id"]: prep.ensure(j["id"]) for j in jobs},
        "applications": [], "emails": [], "generated": db.now()}
(root / "web" / "demo-data.json").write_text(json.dumps(demo, default=str))
print(f"exported {len(jobs)} jobs")
