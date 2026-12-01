"""Draft answers to free-text screening questions, grounded ONLY in your resume.

Rules (both modes):
  * first person, factual, no invented tools, employers, numbers or certifications;
  * a tool/skill the resume doesn't mention is answered honestly ("No hands-on experience with X");
  * respects the field's character limit.

With ANTHROPIC_API_KEY set: an LLM writes the answer from your resume + the job description.
Without it: a local composer picks the resume lines that best match the question (no network).
"""
import json
import os
import re
import urllib.request

from . import skills

RATING_RE = re.compile(r"\b(rate|rating|level|proficien|none\s*/\s*basic|beginner|expert)\b", re.I)
STOP = set("the a an and or of in on to for with your you have has had which what how did do does any one is are was "
           "were be been this that it as at by from into about briefly describe tell us more used current last role "
           "please share explain give example production".split())


def _resume_lines(text):
    lines = [l.strip(" •-\t") for l in (text or "").splitlines()]
    return [l for l in lines if len(l) > 40]


TOOL_SPAN = re.compile(r"\b(?:with|using|implemented|used|use|worked on|experience (?:in|on)|knowledge of|exposure to|"
                       r"proficien\w* (?:in|with)|expertise in|hands[- ]on (?:experience )?(?:with|in|on)|such as|like|e\.g\.)"
                       r"\s+(.{2,200}?)(?:\?|$|\.\s)", re.I)


def _tools_in(question):
    """Skills named in the question: taxonomy hits, plus product-like names only where the question lists tools
    ("experience with Camunda or Temporal"). Places, companies, money words are never treated as tools."""
    found = set(skills.extract(question))
    for m in TOOL_SPAN.finditer(question):
        for w in re.findall(r"\b([A-Z][a-zA-Z0-9+#.]{1,}|[A-Z]{2,}[a-z]?)\b", m.group(1)):
            if w.lower() not in STOP and w not in ("Yes", "No", "Please", "Specify", "Other", "Others", "Etc", "Any",
                                                   "The", "Your", "Tool", "Tools", "Single", "State"):
                found.add(w)
    return sorted(found)


def _has(tool, resume_text, resume_skills):
    if tool in resume_skills:
        return True
    syn = skills.TAXONOMY.get(tool, (0, [tool.lower()]))[1]
    return any(re.search(s if s.startswith("\\") else re.escape(s), resume_text, re.I) for s in syn) or \
        re.search(rf"\b{re.escape(tool)}\b", resume_text, re.I) is not None


GENERIC = set("ci/cd cicd tools tool pipelines pipeline integrated experience hands-on hands used using role current last "
              "built maintained module modules template library libraries production".split())


def _sentences(text):
    out = []
    for line in (text or "").splitlines():
        for sent in re.split(r"(?<=[.;])\s+", line.strip(" •-\t")):
            if len(sent) > 30:
                out.append(sent.strip())
    return out


COMPOUND = ("Azure DevOps", "Google Cloud", "GitHub Actions", "GitLab CI", "AWS CodePipeline", "Azure Kubernetes Service",
            "Red Hat OpenShift", "HashiCorp Vault", "Elastic Stack", "Site Reliability")


def _local(question, resume_text, resume_skills, years, limit):
    q_words = {w for w in re.findall(r"[a-z0-9+#/.-]{3,}", question.lower()) if w not in STOP and w not in GENERIC}
    asked = skills.matched_phrases(question)                       # {skill: phrase as asked}
    extra = [w for w in _tools_in(question) if w not in asked and w.lower() not in {p.lower() for p in asked.values()}]
    have, lack = [], []
    for k, phrase in asked.items():
        (have if _has(k, resume_text, resume_skills) else lack).append(phrase)
    for w in extra:
        (have if _has(w, resume_text, resume_skills) else lack).append(w)
    # product names that contain a generic word ("Azure DevOps" is not "DevOps")
    for prod in COMPOUND:
        if re.search(rf"\b{re.escape(prod)}\b", question, re.I):
            parts_of = {w.lower() for w in prod.split()}
            have = [h for h in have if h.lower() not in parts_of]
            lack = [l for l in lack if l.lower() not in parts_of]
            (have if re.search(rf"\b{re.escape(prod)}\b", resume_text, re.I) else lack).append(prod)
    parts = []
    if RATING_RE.search(question) and (have or lack):
        proj = [x for x in _sentences(resume_text) if not re.match(r"^[\w &/-]{3,30}:", x)]

        def lvl(h):   # Expert only when a project bullet shows it; a skills-list mention alone = Intermediate
            shown = any(re.search(rf"\b{re.escape(h)}\b", x, re.I) for x in proj)
            return "Expert" if shown and years and years >= 8 else "Intermediate"
        out = "; ".join([f"{h}: {lvl(h)}" for h in have] + [f"{l}: None" for l in lack]) + "."
        return out[:limit]
    if lack and not have:                       # nothing on the resume for it: say so, no filler
        out = "No hands-on production experience with " + ", ".join(lack) + "."
        return out[:limit]
    list_q = re.search(r"\b(which|what)\b.*\b(tools|languages|technologies|stack|frameworks)\b", question, re.I)
    scored = []
    for sent in _sentences(resume_text):
        if len(sent) > 260 or "|" in sent:   # summary paragraphs / headline: too generic to quote
            continue
        sw = set(re.findall(r"[a-z0-9+#/.-]{3,}", sent.lower()))
        hits = sum(1 for h in have if h.lower() not in GENERIC and re.search(re.escape(h), sent, re.I))
        score = len(q_words & sw) + 3 * hits
        if re.match(r"^[\w &/-]{3,30}:", sent):          # skill-list line ("Cloud & IaC: ...")
            score += 2 if list_q else -2                    # right answer to "which tools…", noise otherwise
        if re.match(r"^(built|designed|led|architected|automated|scaled|managed|developed|ran|deployed|aligned|created)\b", sent, re.I):
            score += 2                                      # concrete achievement
        specific = [h for h in have if h.lower() not in GENERIC]
        if specific and not hits and not list_q:   # question names tools: only quote lines that show them
            continue
        if not specific and have:                  # only generic asks (CI/CD): count them for relevance
            hits = sum(1 for h in have if re.search(re.escape(h), sent, re.I))
            score += 3 * hits
        if score >= 2:
            scored.append((score, -len(sent), sent))
    chosen = []
    if list_q:   # "which tools…": lead with the resume's skill lines that name what was asked
        for sent in _sentences(resume_text):
            if re.match(r"^[\w &/-]{3,30}:", sent) and any(re.search(re.escape(h), sent, re.I) for h in have):
                chosen.append(sent)
    for _, _, sent in sorted(scored, reverse=True):
        if len(chosen) >= 3:
            break
        if sent not in chosen:
            chosen.append(sent)
    for sent in chosen[:3 if list_q else 2]:
        parts.append(sent.rstrip(".;") + ".")
    if not scored and have:
        stack = next((x for x in _sentences(resume_text) if re.match(r"^[\w &/-]{3,30}:", x)
                      and any(re.search(re.escape(h), x, re.I) for h in have)), None)
        parts.append("Hands-on with " + ", ".join(have) + (f" — part of my core stack ({stack.rstrip('.')})." if stack else "."))
    if lack:
        parts.append("No hands-on production experience with " + ", ".join(lack) + ".")
    text = " ".join(parts).strip()
    return text[:limit].rsplit(" ", 1)[0] if len(text) > limit else text


def _llm(question, resume_text, job, limit):
    key = os.environ["ANTHROPIC_API_KEY"]
    prompt = (
        "You are filling a job application screening question for the candidate, in first person.\n"
        "STRICT RULES: use ONLY facts in the RESUME. Never invent tools, employers, numbers, certifications or "
        "projects. If the question asks about a tool or skill the resume does not show, say plainly that the "
        "candidate has no hands-on experience with it (and give 'None' if a rating is asked). Be specific and "
        f"concise, plain text, at most {limit} characters, no preamble.\n\n"
        f"QUESTION: {question}\n\nJOB: {(job or {}).get('title','')} at {(job or {}).get('company','')}\n"
        f"{((job or {}).get('description') or '')[:2500]}\n\nRESUME:\n{resume_text[:9000]}")
    body = json.dumps({"model": os.environ.get("JOBGRAB_LLM_MODEL", "claude-sonnet-5-5"), "max_tokens": 600,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        out = json.loads(r.read())["content"][0]["text"].strip()
    return out[:limit]


NUMERIC_Q = re.compile(r"\b(which|what) (year|month|date)\b|since when|\bhow many\b|number of|\bin years\b|"
                       r"\b(ctc|salary|lpa|lakhs?|percentage|percent|%|notice period|date of birth|dob|pin ?code|zip|"
                       r"compensation|break-?up|esops?|stipend|package|remuneration|scale|how (large|big)|team size|budget|revenue)\b", re.I)
# questions only you can answer: motivation, preferences, personal circumstances
PERSONAL_Q = re.compile(r"\bwhy (do|would) you (want|like)|why (are you|this|our)|what (excites|attracts|interests) you|"
                        r"cover letter|tell us about yourself|why should we|your (career )?goals?|\brelocat\w*|"
                        r"\bopen to (relocat|travel|work from|shift)|willing to (relocat|travel)|reason for (leaving|change)", re.I)


PLACEHOLDER_WORDS = set("mandatory optional required question questions answer your here please field text "
                        "additional info information q".split())


def is_placeholder(question):
    """'* Mandatory Question A', 'Question 3', 'Answer' — a label with no actual question in it."""
    words = [w for w in re.findall(r"[a-z0-9+#]+", (question or "").lower())
             if w not in PLACEHOLDER_WORDS and w not in STOP and len(w) > 1]
    return len(words) < 2


def draft(question, job=None, limit=500):
    """Returns (answer, source) or (None, reason)."""
    if is_placeholder(question):
        return None, "question text not readable — answer it once in the Answer bank"
    if NUMERIC_Q.search(question):
        return None, "asks for a number/year/date/pay — answer it once in the Answer bank"
    if PERSONAL_Q.search(question):
        return None, "a question only you can answer (motivation / relocation / reasons) — answer it once in the Answer bank"
    from . import profile
    pr = profile.get()
    if not pr:
        return None, "no resume loaded"
    text, parsed = pr["raw_text"], pr["parsed"]
    limit = max(60, min(int(limit or 500), 2000))
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            return _llm(question, text, job, limit), "ai"
        except Exception:
            pass
    ans = _local(question, text, set(parsed.get("skills", [])), parsed.get("years_experience"), limit)
    q_clean = re.sub(r"^\W*(yes|no)\s*:\s*(\d+\.\s*)?", "", question, flags=re.I)
    yn = yes_no_experience(q_clean)
    if yn is None and YESNO_EXP.search(q_clean):     # "do you have experience with X?" but X isn't clear-cut
        return None, "yes/no about experience your resume doesn't clearly show — answer it once in the Answer bank"
    if yn == "No" and not ans.startswith("No hands-on"):
        ans = "No. " + ans
    elif yn == "Yes" and ans:
        ans = "Yes. " + ans
    elif yn == "No" and not ans.startswith("No hands-on"):
        ans = "No — " + ans[0].lower() + ans[1:]
    return (ans, "resume") if len(ans) >= 12 else (None, "nothing relevant on the resume")


YESNO_EXP = re.compile(r"^\W*(?:\d+\.\s*)?(?:[\w /&-]{0,60}?\s)?(have|do|are) you (ever )?(have |got |had )?(any )?(hands[- ]on |prior |previous |professional )?"
                       r"(worked|experience|used|familiar|proficient|knowledge|exposure)", re.I)


def yes_no_experience(question):
    """'Have you worked with Kubernetes?' -> 'Yes' / 'No' from the resume; None when unclear or mixed."""
    from . import profile
    if not YESNO_EXP.search(question or ""):
        return None
    pr = profile.get()
    if not pr:
        return None
    text, have_sk = pr["raw_text"], set(pr["parsed"].get("skills", []))
    asked = list(skills.matched_phrases(question).keys()) + [w for w in _tools_in(question)]
    asked = [a for a in dict.fromkeys(asked) if a.lower() not in ("have", "you", "ever")]
    for prod in COMPOUND:                      # "Azure DevOps" is one product, not Azure + DevOps
        if re.search(rf"\b{re.escape(prod)}\b", question, re.I):
            parts_of = {w.lower() for w in prod.split()}
            asked = [a for a in asked if a.lower() not in parts_of] + [prod]
    if not asked:
        return None
    res = {_has(a, text, have_sk) for a in asked}
    return ("Yes" if res == {True} else "No" if res == {False} else None)
