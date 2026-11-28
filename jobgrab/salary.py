"""Compensation: parse posted salary, else estimate a band from company tier x seniority x geography.

Estimates are flagged salary_is_estimate=1 and shown as "est." in the UI. They are a triage aid,
not a promise: confirm the band with the recruiter on the first call.
"""
import re

INR_PER_UNIT = {"SGD": 66, "MYR": 19, "GBP": 110, "EUR": 95, "USD": 87}  # approx. FX, refresh occasionally

TIER1 = ["google", "atlassian", "apple", "amazon", "aws", "visa", "target", "databricks", "postman", "kong",
         "jumpcloud", "servicenow", "cisco", "broadridge", "lseg", "commonwealth bank", "wells fargo", "vanguard",
         "teradata", "navan", "crewai", "whatfix", "medtronic", "ge healthcare", "alcon", "infineon", "citi",
         "lpl financial", "tjx", "experian", "state street", "lloyds", "zf", "orbcomm", "cvent", "asml", "mistral",
         "capital one", "bank of england", "julius baer", "standard chartered", "airasia", "zurich", "oneadvanced"]
SEN_BAND_INDIA = [  # (keyword, low, high) in LPA for tier-1 product/GCC in India
    ("director", 80, 130), ("avp", 70, 110), ("vice president", 70, 110), ("head", 65, 100),
    ("principal", 55, 90), ("senior manager", 60, 95), ("sr. manager", 60, 95), ("senior engineering manager", 60, 95),
    ("staff", 50, 80), ("manager", 45, 75), ("chief", 70, 110), ("lead", 35, 60), ("architect", 40, 70),
    ("forward deployed", 40, 75), ("senior", 28, 48),
]
GEO_BAND = {"Singapore": (110, 180), "Kuala Lumpur": (45, 85), "London": (90, 160), "Netherlands": (85, 150),
            "Paris": (70, 130)}  # LPA-equivalent band for senior/lead roles abroad (cost of living not adjusted)


def parse_posted(text):
    """'₹70L - ₹80L / yr' or '€90k tot €140k' -> (low, high) LPA, or None."""
    if not text:
        return None
    t = text.replace(",", "")
    m = re.search(r"₹?\s*(\d+(?:\.\d+)?)\s*L\s*(?:-|–|to)\s*₹?\s*(\d+(?:\.\d+)?)\s*L", t, re.I)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = re.search(r"([€£$]|SGD|MYR)\s*(\d+)\s*k\s*(?:-|–|to|tot)\s*(?:[€£$]|SGD|MYR)?\s*(\d+)\s*k", t, re.I)
    if m:
        cur = {"€": "EUR", "£": "GBP", "$": "USD"}.get(m.group(1), m.group(1).upper())
        rate = INR_PER_UNIT[cur]  # k units -> LPA = k * 1000 * rate / 1e5
        return round(float(m.group(2)) * rate / 100, 1), round(float(m.group(3)) * rate / 100, 1)
    return None


def estimate(title, company, city):
    t, c = (title or "").lower(), (company or "").lower()
    if city in GEO_BAND:
        lo, hi = GEO_BAND[city]
        if not any(k in t for k in ("lead", "principal", "head", "director", "vice president", "manager", "staff")):
            lo, hi = int(lo * 0.7), int(hi * 0.7)
        return lo, hi
    lo, hi = 25, 40
    for k, l, h in SEN_BAND_INDIA:
        if k in t:
            lo, hi = l, h
            break
    if not any(x in c for x in TIER1):
        lo, hi = int(lo * 0.75), int(hi * 0.8)   # services / unknown startups pay less on average
    return lo, hi


def resolve(job, city):
    """Fill est_salary_* on a job dict in place."""
    posted = parse_posted(job.get("salary_text") or "") or parse_posted(job.get("title") or "")
    if posted:
        job["est_salary_lpa_low"], job["est_salary_lpa_high"] = posted
        job["salary_is_estimate"] = 0
    else:
        job["est_salary_lpa_low"], job["est_salary_lpa_high"] = estimate(job.get("title"), job.get("company"), city)
        job["salary_is_estimate"] = 1
    return job
