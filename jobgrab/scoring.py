"""Compatibility scoring: resume vs job. Transparent, explainable, 0-100.

score = 45% skills coverage + 20% title/seniority fit + 15% location preference
        + 15% compensation vs target + 5% domain edge
Each component is returned so the UI can show *why* a role scored what it did.
"""
import re

from . import skills

FAMILY = {
    "devops": ["devops", "ci/cd", "build", "release", "integration", "automation"],
    "platform": ["platform", "infrastructure", "cloud", "infra"],
    "sre": ["sre", "site reliability", "reliability", "operations"],
    "fde": ["forward deployed", "forward-deployed", "fde", "solutions engineer", "applied ai"],
    "ai": ["ai ", "genai", "llm", "machine learning", "ml "],
    "eng_mgmt": ["engineering manager", "manager, software", "manager engineering", "manager i, engineering",
                 "head of engineering", "director", "avp", "vice president", "site lead"],
}
SENIOR = {"principal": 1.0, "staff": 0.95, "head": 1.0, "director": 0.9, "avp": 0.9, "vice president": 0.9,
          "manager": 0.95, "lead": 0.85, "architect": 0.85, "senior": 0.6, "chief": 0.8}
OFF_TARGET = ["erp", "salesforce", "full-stack", "full stack", "frontend", "c++ software", "desktop application",
              "ecommerce", "e-commerce", "voice ai", "support engineer", "bsp", "mainframe", "oracle"]


CITY_ALIASES = {
    "Hyderabad": ["hyderabad", "telangana", "nanakramguda", "gachibowli", "hitec"],
    "Bengaluru": ["bengaluru", "bangalore", "koramangala", "karnataka"],
    "Chennai": ["chennai", "tamil nadu", "guindy"],
    "Pune": ["pune", "maharashtra"],
    "Singapore": ["singapore", "outram"],
    "Kuala Lumpur": ["kuala lumpur", "malaysia"],
    "London": ["london", "united kingdom", "hemel", " uk"],
    "Netherlands": ["netherlands", "eindhoven", "veldhoven", "amsterdam", "best"],
    "Paris": ["paris", "france", "courbevoie", "puteaux", "boulogne", "issy"],
    "Remote India": ["remote"],
}


# Titles that are never engineering roles for this profile, however well the keywords match.
NON_ENGINEERING = re.compile(
    r"\b(product (manager|owner|lead|director|head)|program manager|project manager|business analyst|data analyst|"
    r"analytics manager|sales|account (executive|manager)|marketing|growth|designer|ux|ui/ux|recruit|talent|"
    r"hr\b|human resources|finance|accountant|legal|content|copywriter|customer success|customer support|"
    r"support engineer|operations manager|scrum master|delivery manager|intern\b|trainee|fresher)", re.I)


# A title must name an engineering role…
ENG_TITLE = re.compile(
    r"\b(devops|devsecops|mlops|llmops|sre|site reliability|reliability engineer\w*|"
    r"platform (engineer\w*|architect|lead|team|ops)|platforms? & engineering|infrastructure (engineer\w*|architect|lead|specialist|automation)|"
    r"cloud (engineer\w*|architect\w*|infrastructure|platform|devops|native|ops|automation|security|network)|"
    r"release (engineer\w*|automation|management|manager|lead|train engineer)|release & environment manager|environment manager|build (and|&) release|ci ?/ ?cd|kubernetes|k8s|"
    r"automation (engineer|lead|architect)|forward[- ]deployed|solutions? architect|systems? engineer|"
    r"software (engineer\w*|development)|engineering (manager|lead|head|director)|head of engineering|"
    r"director\W+(of\W+)?(engineering|sre|site reliability|platform|infrastructure|devops)|"
    r"technology (manager|head|lead)|technical lead|tech lead|principal engineer|staff engineer|"
    r"backend (lead|engineer)|ai platform|data platform\w*|engineer)\b", re.I)
# …and must not be in another domain even if it says "infrastructure" or "cloud"
NOT_ENG_TITLE = re.compile(
    r"\b(real estate|epc|mep|commercial head|business head|chief of staff|anaplan|financial planning|fp&a|"
    r"ar|accounts? (receivable|payable)|biw|closure design|mechanical|civil|hvac|electrical design|scientific|"
    r"dft|design for testability|vlsi|asic|analog|rtl|physical design|pharma|clinical|chemist|ibp|"
    r"sap (fico|sd|mm|abap|basis)|analyst|project manag\w+|program manag\w+|pre-?sales|presales|"
    r"bid manager|procurement|supply chain|logistics|facilit\w+|construction|interior)\b", re.I)


INDIA_HINTS = ["india", "hyderabad", "bengaluru", "bangalore", "chennai", "pune", "mumbai", "delhi", "gurgaon",
               "gurugram", "noida", "kolkata", "ahmedabad", "kochi", "coimbatore", "telangana", "karnataka",
               "maharashtra", "tamil nadu", "kerala", "haryana", "apac", "asia"]


def canonical_city(location):
    loc = (location or "").lower()
    for city, keys in CITY_ALIASES.items():
        if city == "Remote India":
            continue
        if any(k in loc for k in keys):
            return city
    if "remote" in loc or "anywhere" in loc:
        bare = loc.replace("remote", "").strip(" -,()/|")
        return "Remote India" if (not bare or any(h in loc for h in INDIA_HINTS)) else "Remote abroad"
    if any(h in loc for h in INDIA_HINTS):
        return "Other India"
    return "Other abroad" if loc.strip() else "Other India"


def title_fit(title, profile_skills):
    t = (title or "").lower() + " "
    fam = [f for f, keys in FAMILY.items() if any(re.search(rf"\b{re.escape(k.strip())}\b", t) for k in keys)]
    sen = max([v for k, v in SENIOR.items() if k in t], default=0.5)
    fam_score = 0.0
    if any(f in fam for f in ("devops", "platform", "sre")):
        fam_score = 1.0
    elif "fde" in fam:
        fam_score = 0.9
    elif "ai" in fam:
        fam_score = 0.7
    elif "eng_mgmt" in fam:
        fam_score = 0.6
    else:
        fam_score = 0.35
    if any(k in t for k in OFF_TARGET):
        fam_score *= 0.5
    if NON_ENGINEERING.search(title or "") and not re.search(r"devops|\bsre\b|site reliability|platform engineer|infrastructure|cloud", title or "", re.I):
        fam_score = 0.05
    return round(0.65 * fam_score + 0.35 * sen, 3), fam


def score(job, profile, cfg):
    have = set(profile.get("skills", []))
    text = f"{job.get('title','')}\n{job.get('description','')}"
    jd_known = bool((job.get("description") or "").strip())
    req = job.get("skills") or skills.extract(text)
    req = [s for s in req if s in skills.TAXONOMY]
    if not jd_known:
        req = []  # title-only: stay neutral until EnrichAgent pulls the full JD
    if req:
        tot = sum(skills.weight(s) for s in req)
        got = sum(skills.weight(s) for s in req if s in have)
        skill_cov = got / tot
    else:
        # JD not fetched yet: infer from the title. A DevOps/SRE/platform/release title is a strong match for
        # a CI/CD + cloud profile; anything else stays neutral until the enrich agent pulls the description.
        t = (job.get("title") or "").lower()
        core = {"CI/CD", "Jenkins", "AWS", "Terraform", "Docker", "Python"} & have
        if re.search(r"devops|site reliability|\bsre\b|platform|release|build|infrastructure|cloud", t) and len(core) >= 4:
            skill_cov = 0.8
        else:
            skill_cov = 0.5
    matched = sorted(s for s in req if s in have)
    gaps = sorted(s for s in req if s not in have)

    tfit, fam = title_fit(job.get("title"), have)
    city = canonical_city(job.get("location"))
    loc_w = cfg["target"]["locations"].get(city, 0.1)

    target = cfg["target"]["min_salary_lpa"]
    lo, hi = job.get("est_salary_lpa_low") or 0, job.get("est_salary_lpa_high") or 0
    mid = (lo + hi) / 2 if hi else 0
    comp = (1.0 if mid >= target * 1.2 else 0.85 if mid >= target else 0.55 if hi >= target else
            0.25 if hi else 0.5)

    blob = (text + " " + (job.get("company") or "")).lower()
    domain = [k.lower() for k in cfg["target"].get("domain_keywords", [])]
    edge = 1.0 if domain and any(k in blob for k in domain) else 0.4 if domain else 0.7

    # years-of-experience sanity: penalise if JD demands far more than the profile has
    yrs = re.findall(r"(\d{1,2})\+?\s*years", job.get("description") or "", re.I)
    yrs_pen = 0
    if yrs and profile.get("years_experience"):
        if max(int(y) for y in yrs) > profile["years_experience"] + 2:
            yrs_pen = 8

    total = 100 * (0.45 * skill_cov + 0.20 * tfit + 0.15 * loc_w + 0.15 * comp + 0.05 * edge) - yrs_pen
    if not role_ok(job.get("title"))[0]:
        total *= 0.5          # not your kind of role: keep it out of "Apply first" and the review queue
    breakdown = {"skills": round(skill_cov * 100), "title_fit": round(tfit * 100), "location": round(loc_w * 100),
                 "compensation": round(comp * 100), "domain_edge": round(edge * 100),
                 "years_penalty": yrs_pen, "families": fam, "city": city,
                 "jd_known": jd_known}
    return round(max(0, min(100, total)), 1), breakdown, matched, gaps


SENIOR_TITLE_RE = re.compile(r"\b(lead|principal|staff|architect|manager|head|director|avp|vp|chief)\b", re.I)
LEAD_RE = re.compile(r"\b(lead|principal|staff|manager|head|architect|director|avp|vp|vice president|chief|"
                     r"tech lead|team lead|engineering lead|sr\.? manager|senior manager)\b", re.I)
YEARS_RE = re.compile(r"(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*(\d{1,2}))?\s*\+?\s*(?:years|yrs|yr)\b", re.I)


def required_years(job):
    """Minimum years of experience the posting asks for, or None if it doesn't say."""
    text = " ".join(str(job.get(k) or "") for k in ("experience", "notes", "title", "salary_text", "description"))
    mins = [int(m.group(1)) for m in YEARS_RE.finditer(text) if 2 <= int(m.group(1)) <= 30]
    return max(mins) if mins else None


def role_ok(title):
    """(ok, reason) — is this an engineering / DevOps-family role at all?"""
    t = title or ""
    m = NOT_ENG_TITLE.search(t)
    if m:
        return False, f"not an engineering role ({m.group(0)})"
    if NON_ENGINEERING.search(t) and not re.search(r"devops|\bsre\b|site reliability|platform engineer", t, re.I):
        return False, "not an engineering role"
    if not ENG_TITLE.search(t):
        return False, "title doesn't name an engineering / DevOps role"
    return True, ""


def eligible(job, cfg):
    """(ok, reason). The auto-apply gate on top of the fit score."""
    a, r = cfg["apply"], cfg["apply"].get("rules", {})
    t = job.get("title") or ""
    ok, why = role_ok(t)
    if not ok:
        return False, why
    city = job.get("city") or canonical_city(job.get("location"))
    if city not in cfg["target"]["locations"]:
        return False, f"location not targeted ({job.get('location')})"
    from . import tzrule
    ok, why = tzrule.check(job, cfg)
    if not ok:
        return False, why
    if (job.get("score") or 0) < a["auto_min_score"]:
        return False, f"score {job.get('score')} < {a['auto_min_score']}"
    if r.get("require_lead_title", True) and not LEAD_RE.search(job.get("title") or ""):
        return False, "not a lead-level title"
    posted = not job.get("salary_is_estimate") and job.get("est_salary_lpa_high")
    if posted:
        if job["est_salary_lpa_high"] < r.get("min_posted_salary_lpa", 30):
            return False, f"posted pay ₹{job['est_salary_lpa_high']}L < ₹{r.get('min_posted_salary_lpa')}L"
        return True, f"posted pay ₹{job['est_salary_lpa_low']}-{job['est_salary_lpa_high']}L"
    yrs = required_years(job)
    if yrs is None and SENIOR_TITLE_RE.search(job.get("title") or "") and \
            r.get("min_years_if_unposted", 8) <= 6:
        return True, "pay not posted; lead-level title implies 5+ yrs"
    if yrs is None:
        return False, "pay not posted and experience not stated (waiting for full JD)"
    if yrs < r.get("min_years_if_unposted", 8):
        return False, f"pay not posted and only {yrs}+ yrs asked"
    return True, f"pay not posted, {yrs}+ yrs asked" + (", lead-level" if r.get("require_lead_title", True) else "")
