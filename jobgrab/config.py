"""Configuration: defaults merged with data/config.json (editable from the UI)."""
import copy
import json
import os
from datetime import timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("JOBGRAB_DATA", ROOT / "data"))
DATA.mkdir(parents=True, exist_ok=True)
CONFIG_PATH = DATA / "config.json"
DB_PATH = DATA / "jobgrab.db"
BROWSER_DIR = DATA / "browser"          # one persistent Chromium profile per portal
SHOTS_DIR = DATA / "screenshots"        # proof-of-apply screenshots
for d in (BROWSER_DIR, SHOTS_DIR):
    d.mkdir(parents=True, exist_ok=True)

DEFAULTS = {
    "timezone": "Asia/Kolkata",
    "mail": {"start_date": "", "end_date": ""},   # Replies inbox range (YYYY-MM-DD); empty = last 30 days / today
    "schedule": {"morning": "09:00", "evening": "18:00", "mail_every_minutes": 30,
                 "scout_every_hours": 3},
    "target": {
        "min_salary_lpa": 50,
        # words in a JD/company that give you an edge (your industry). Edit in data/config.json.
        "domain_keywords": [],
        "titles": ["Principal DevOps Engineer", "DevOps Manager", "Head of DevOps",
                   "Platform Engineering Manager", "Principal Platform Engineer",
                   "SRE Manager", "Forward Deployed Engineer", "Engineering Manager DevOps",
                   "Release Engineering Manager", "AI Platform Engineer"],
        "locations": {  # weight = how much you want it (1.0 best)
            "Hyderabad": 0.9, "Bengaluru": 0.9, "Chennai": 0.8, "Pune": 0.8,
            "Remote India": 0.85, "Other India": 0.6,
            "Singapore": 0.75, "Kuala Lumpur": 0.65, "London": 0.7, "Netherlands": 0.7,
            "Paris": 0.65, "Germany": 0.65,
            # "Remote abroad": 0.7,   # uncomment to apply to remote roles based in other countries
        },
    },
    "apply": {
        "mode": "review",          # "review" = queue for 1-click approval, "auto" = submit automatically
        "auto_min_score": 78,      # auto mode only submits at/above this score
        "daily_cap_per_portal": 15,
        "portal_caps": {"linkedin": 8},
        "require_approved_answers": True,   # free-text answers drafted from the resume wait for your approval
        "scan_headed": ["naukri", "linkedin"],
        "remote_boards": ["himalayas", "jobicy", "remoteok", "weworkremotely"],   # public feeds, no accounts   # these block hidden (headless) browsers: scan in a visible window
        # free-text screening questions: "off" = stop for you, "draft" = fill from your resume then stop for
        # review before submit, "auto" = fill from your resume and submit (answers are saved with the application)
        "ai_answers": "draft",   # per-portal overrides of the daily cap
        # Eligibility for auto-apply (all must hold, plus score >= auto_min_score):
        "rules": {
            "min_posted_salary_lpa": 30,     # if pay is posted, its top must reach this
            "min_years_if_unposted": 8,      # if pay is NOT posted, JD must ask for at least this many years
            "require_lead_title": True,      # lead / principal / staff / manager / head / architect / director...
            "skip_us": True,                 # never scan or apply to US roles (on-site or remote)
            "max_remote_tz_gap_hours": 5,    # remote roles only if the team's time zone is within this of IST
        },
        "dry_run": True,           # first run: walk the flow, screenshot, but do not click final submit
        "headless": False,
        "min_delay_s": 25, "max_delay_s": 70,
        "portals_enabled": ["naukri", "linkedin", "indeed", "foundit", "shine", "iimjobs", "instahyre",
                            "cutshort", "hirist", "wellfound", "hiringhood"],
        # per-portal override of "mode": auto | review | off. LinkedIn defaults to review (strictest on bots).
        "portal_modes": {"linkedin": "review"},
    },
    "answers": {  # used to fill screening questions on apply forms
        "first_name": "", "last_name": "", "full_name": "", "email": "",
        "total_experience_years": "",
        "relevant_experience_years": "",
        "current_ctc_lpa": "",
        "expected_ctc_lpa": "",
        "notice_period_days": "",
        "current_location": "",
        "country": "",
        "citizenship": "",                     # e.g. India
        "sanctioned_country_citizen": "",      # "No" unless you are a citizen/resident of Cuba, Iran, North Korea, Syria...
        "how_heard": "Company website",
        "willing_to_relocate": "",
        "phone": "",
        "linkedin": "",
        "work_authorization_india": "Yes",
        "requires_sponsorship_abroad": "Yes",
    },
    "ats_watchlist": {  # public job-board APIs (no login, no ToS risk). Wrong slugs are skipped.
        "greenhouse": ["databricks", "gitlab", "cloudflare", "mongodb", "twilio"],
        "lever": ["cred", "meesho", "genesis"],
        "ashby": ["sarvam"],
    },
    "llm": {"provider": "anthropic", "model": "claude-sonnet-5-5", "enabled": False},
}


def _merge(base, over):
    out = copy.deepcopy(base)          # never hand out references into DEFAULTS (edits would change the defaults)
    for k, v in (over or {}).items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


PRIVATE = ROOT / "private"   # your personal overlay; never shipped by release.py


def _read(path):
    try:
        return json.loads(path.read_text()) if path.exists() else {}
    except json.JSONDecodeError:
        return {}


def load():
    cfg = _merge(DEFAULTS, _read(PRIVATE / "config.json"))
    return _merge(cfg, _read(CONFIG_PATH))


def _diff(base, cur):
    out = {}
    for k, v in cur.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            d = _diff(base[k], v)
            if d:
                out[k] = d
        elif base.get(k) != v:
            out[k] = v
    return out


def save(cfg):
    """Store only what differs from defaults + private overlay, so overlay updates still apply."""
    base = _merge(DEFAULTS, _read(PRIVATE / "config.json"))
    CONFIG_PATH.write_text(json.dumps(_diff(base, cfg), indent=2))
    return cfg


_FIXED = {"Asia/Kolkata": 5.5, "Asia/Calcutta": 5.5, "Asia/Singapore": 8, "Asia/Kuala_Lumpur": 8, "UTC": 0}


def tz(name="Asia/Kolkata"):
    """ZoneInfo when the IANA database exists (Linux/macOS, or `pip install tzdata` on Windows);
    otherwise a fixed offset, so the scheduler never dies on a fresh Windows Python."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        return timezone(timedelta(hours=_FIXED.get(name, 5.5)), name)
