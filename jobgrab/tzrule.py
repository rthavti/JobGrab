"""Time-zone gate.

* US jobs are skipped outright (on-site or remote).
* Remote roles are kept only when the employer's working time zone is within
  `apply.rules.max_remote_tz_gap_hours` (default 5) of India (UTC+5:30).
* On-site / full-time roles abroad are not affected by the gap rule.

Offsets are standard time; where a place moves by an hour in summer the stricter
(winter) gap is used, so a borderline region never slips through for half the year.
"""
import re

IST = 5.5

# (pattern on location / JD text, label, UTC offset in standard time)
REGIONS = [
    (r"\(us\)|,\s*us\b|remote[ ,(\-–]+us\b|\bus[- ](only|based|remote)\b|"
     r"\b(united states|usa|u\.s\.a?\.?|new york|san francisco|bay area|seattle|austin|boston|chicago|los angeles|denver|atlanta|dallas|"
     r"washington,? dc|silicon valley|north america|americas)\b", "United States", -5),
    (r"\b(canada|toronto|vancouver|montreal|ottawa|calgary)\b", "Canada", -5),
    (r"\b(mexico|brazil|brasil|são paulo|sao paulo|argentina|buenos aires|colombia|bogot[aá]|chile|santiago|"
     r"peru|lima|uruguay|latam|latin america|south america)\b", "Latin America", -3),
    (r"\b(new zealand|auckland|wellington)\b", "New Zealand", 12),
    (r"\b(united kingdom|uk|england|scotland|london|manchester|edinburgh|ireland|dublin|portugal|lisbon|"
     r"iceland|gmt)\b", "UK / Ireland", 0),
    (r"\b(netherlands|amsterdam|germany|berlin|munich|france|paris|spain|madrid|barcelona|italy|milan|"
     r"poland|warsaw|krak[oó]w|sweden|stockholm|denmark|copenhagen|norway|oslo|belgium|brussels|austria|vienna|"
     r"switzerland|zurich|czech|prague|hungary|budapest|croatia|serbia|nigeria|lagos|europe|emea|cet|cest)\b",
     "Central Europe", 1),
    (r"\b(finland|helsinki|estonia|tallinn|latvia|lithuania|romania|bucharest|bulgaria|greece|athens|ukraine|"
     r"israel|tel aviv|egypt|cairo|south africa|johannesburg|cape town|cyprus)\b", "Eastern Europe / Israel", 2),
    (r"\b(turkey|t[uü]rkiye|istanbul|saudi|riyadh|qatar|doha|kuwait|bahrain|kenya|nairobi)\b", "Gulf / Turkey", 3),
    (r"\b(uae|united arab emirates|dubai|abu dhabi|oman|muscat)\b", "UAE", 4),
    (r"\b(pakistan|karachi|lahore|maldives)\b", "Pakistan", 5),
    (r"\b(sri lanka|colombo|nepal|kathmandu|india)\b", "South Asia", 5.5),
    (r"\b(bangladesh|dhaka)\b", "Bangladesh", 6),
    (r"\b(thailand|bangkok|vietnam|ho chi minh|hanoi|indonesia|jakarta)\b", "SE Asia", 7),
    (r"\b(singapore|malaysia|kuala lumpur|philippines|manila|hong kong|china|shanghai|beijing|shenzhen|"
     r"taiwan|taipei|perth|apac|asia[- ]pacific)\b", "Singapore / APAC", 8),
    (r"\b(japan|tokyo|korea|seoul)\b", "Japan / Korea", 9),
    (r"\b(sydney|melbourne|canberra|hobart|nsw|victoria)\b", "Sydney / Melbourne", 11),   # +11 in their summer
    (r"\b(australia|brisbane|queensland)\b", "Australia (Brisbane)", 10),
]
COMPILED = [(re.compile(p, re.I), name, off) for p, name, off in REGIONS]
# US state codes after a comma ("Austin, TX") — case-sensitive on the original text
US_STATE = re.compile(r",\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|"
                      r"NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b")
# JD phrases that tie a "remote, anywhere" role to American hours
US_HOURS = re.compile(r"\b(est|edt|pst|pdt|cst|cdt|mst|eastern time|pacific time|central time|us time ?zones?|"
                      r"us business hours|overlap with (the )?us|must (reside|live|be located|be based) in the (us|united states)|"
                      r"authori[sz]ed to work in the (us|united states)|us citizens?(hip)?|green card|"
                      r"within the (us|united states))\b", re.I)
REMOTE_RE = re.compile(r"\bremote\b|anywhere|work from home|\bwfh\b|distributed|fully remote", re.I)


def region(text):
    """(label, utc_offset) of the first region named in `text`, or (None, None)."""
    if not text:
        return None, None
    if US_STATE.search(text):
        return "United States", -5
    for rx, name, off in COMPILED:
        if rx.search(text):
            return name, off
    return None, None


def is_remote(job):
    return bool(REMOTE_RE.search(job.get("location") or "") or
                REMOTE_RE.search((job.get("title") or "")))


def check(job, cfg=None):
    """(ok, reason). Applies the US skip + remote time-zone gap rule."""
    rules = ((cfg or {}).get("apply") or {}).get("rules", {})
    max_gap = float(rules.get("max_remote_tz_gap_hours", 5))
    skip_us = rules.get("skip_us", True)
    loc = job.get("location") or ""
    jd = (job.get("description") or "")[:6000]
    name, off = region(loc)
    remote = is_remote(job)
    if name is None and remote:                      # "Remote" / "Anywhere": look at the JD for where the team sits
        if US_HOURS.search(jd):
            name, off = "United States", -5
    if skip_us and name == "United States":
        return False, "US role — skipped"
    offs = [float(x) for x in re.findall(r"UTC([+-]\d+(?:\.\d+)?)", loc)]
    if remote and offs:                               # the board states the team's time zones: use them
        best = min(abs(o - IST) for o in offs)
        if best > max_gap:
            return False, f"remote role on UTC{offs[0]:+g} hours ({best:g}h from IST > {max_gap:g}h)"
        return True, ""
    if remote and off is not None:
        gap = abs(off - IST)
        if gap > max_gap:
            return False, f"remote role on {name} hours ({gap:g}h from IST > {max_gap:g}h)"
    return True, ""
