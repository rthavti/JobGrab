#!/usr/bin/env python3
"""Build a clean public release: dist/jobgrab-<version>.zip

Excludes your data, secrets and personal overlay, then scans every shipped file for personal
information (emails, Indian mobile numbers, the words in private/release_denylist.txt) and refuses
to build if anything is found.
"""
import re
import shutil
import sys
import zipfile
from pathlib import Path

from jobgrab import __version__

ROOT = Path(__file__).parent
EXCLUDE_DIRS = {"data", "private", "dist", "__pycache__", ".git", ".venv", "venv"}
EXCLUDE_FILES = {".env", "web/demo-data.json", "seed/jobs_seed.json"}
ALLOWED_EMAILS = {"you@gmail.com", "noreply@anthropic.com"}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
PHONE = re.compile(r"(?<!\d)(?:\+91[-\s]?)?[6-9]\d{9}(?!\d)")


def files():
    for p in ROOT.rglob("*"):
        rel = p.relative_to(ROOT)
        if p.is_dir() or any(part in EXCLUDE_DIRS for part in rel.parts) or rel.as_posix() in EXCLUDE_FILES \
                or (rel.parts[0] == "seed" and rel.suffix == ".json"):        # your researched job lists stay private
            continue
        if p.suffix in (".pyc", ".zip", ".png", ".db"):
            continue
        yield p, rel


def scan():
    deny = []
    dl = ROOT / "private" / "release_denylist.txt"
    if dl.exists():
        deny = [w.strip() for w in dl.read_text().splitlines() if w.strip()]
    problems = []
    for p, rel in files():
        text = p.read_text(errors="ignore")
        for m in EMAIL.findall(text):
            if m not in ALLOWED_EMAILS and not m.endswith((".com/", ".png")) and "@" in m and "." in m.split("@")[1]:
                if not re.search(r"\.(svg|png|js|css)$", m):
                    problems.append(f"{rel}: email {m}")
        for m in PHONE.findall(text):
            problems.append(f"{rel}: phone-like number {m}")
        for w in deny:
            if w.lower() in text.lower():
                problems.append(f"{rel}: denylisted '{w}'")
    return problems


if __name__ == "__main__":
    probs = scan()
    if probs:
        print("Release blocked — personal data found:\n  " + "\n  ".join(probs))
        sys.exit(1)
    out = ROOT / "dist" / f"jobgrab-{__version__}.zip"
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p, rel in files():
            z.write(p, f"jobgrab/{rel.as_posix()}")
    print(f"Clean release: {out}")
