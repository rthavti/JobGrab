"""Interview prep generator, per job.

Deterministic core (always works offline): role-family question bank + JD-skill deep dives +
gap-closing plan + resume STAR stories mapped to the role. If ANTHROPIC_API_KEY is set and
llm.enabled is true, an LLM pass adds company-specific questions on top.
"""
import json
import os
import urllib.request

from . import db, scoring

BANK = {
    "devops": [
        "Walk me through a CI/CD pipeline you designed end to end. Where were the bottlenecks and how did you measure them?",
        "How do you make a pipeline reusable across teams without it becoming a monolith nobody can change?",
        "A build that took 20 minutes now takes 60. How do you investigate?",
        "How do you handle secrets in pipelines? Compare Vault, cloud secret managers, and Jenkins credentials.",
        "What DORA metrics would you put on a dashboard on day 30, and what would you do if change-failure rate rose?",
        "Trunk-based development vs. release branches for a regulated product: which and why?",
    ],
    "platform": [
        "What is an internal developer platform, and how do you decide what goes on the golden path?",
        "Design a Terraform repo layout for 30 AWS accounts across 3 regions. How do you handle state and drift?",
        "How do you get product teams to adopt a platform they did not ask for?",
        "Multi-tenant Kubernetes: namespaces, quotas, network policies. Where does isolation break down?",
        "How would you cut cloud spend 25% without slowing teams down?",
    ],
    "sre": [
        "Define SLIs and SLOs for a CI system itself. What is the error budget policy?",
        "Walk me through the worst incident you led. What changed afterwards?",
        "How do you reduce alert fatigue for an on-call rotation?",
        "Design DR for a stateful service with RTO 15 min / RPO 5 min.",
    ],
    "fde": [
        "A customer wants an AI agent on their messy internal data in 6 weeks. What do you do in week 1?",
        "How do you evaluate an LLM/RAG system before production? Which metrics, which test sets?",
        "Tell me about a time you turned field feedback into a product change.",
        "How do you handle a customer asking for a feature that would hurt the product's design?",
        "Explain RAG vs fine-tuning vs agents to a non-technical VP in two minutes.",
        "How do you handle PII / regulated data when prototyping with a customer?",
    ],
    "ai": [
        "Design a multi-agent pipeline. How do agents hand off state, and how do you stop error compounding?",
        "How do you control LLM cost and latency in production?",
        "How do you detect and handle hallucinations in a safety-relevant workflow?",
    ],
    "eng_mgmt": [
        "How do you run 1:1s, and how do you handle an underperformer on the team?",
        "How do you balance roadmap work against tech debt and operational load?",
        "Tell me about a hiring decision you got wrong.",
        "How do you report engineering progress to executives who do not read Jira?",
        "How would you structure a DevOps team of 10 serving 6 product teams?",
    ],
}
SKILL_DEEP = {
    "Jenkins": "Declarative vs scripted pipelines, shared libraries, agent scaling (Kubernetes plugin), and how you kept Jenkins itself upgraded and backed up.",
    "Kubernetes": "Pod scheduling, requests/limits, HPA vs cluster autoscaler, debugging CrashLoopBackOff, and a production upgrade you ran.",
    "Terraform": "Module design, remote state + locking, import/refactor with moved blocks, and policy-as-code (OPA/Sentinel).",
    "AWS": "VPC design, IAM least privilege, S3 object lock/WORM, Lambda limits, and cost levers.",
    "GitLab CI": "Child pipelines, rules vs only/except, runners at scale, caching and artifacts.",
    "GitHub Actions": "Reusable workflows, OIDC to AWS, self-hosted runners, and supply-chain hardening.",
    "Docker": "Layer caching, multi-stage builds, image size, and scanning.",
    "Python": "Expect live coding: parse logs, call an API with retries, write a small CLI. Practise without an IDE.",
    "LLMs/GenAI": "Token economics, model selection, prompt versioning, and evaluation harnesses.",
    "RAG": "Chunking strategy, embedding choice, hybrid search, reranking, and how you measured retrieval quality in a system you built.",
    "AI Agents": "Orchestration (LangGraph/CrewAI), tool calling, guardrails, human-in-the-loop for a functional-safety org.",
    "AWS Bedrock": "Knowledge Bases + OpenSearch Serverless, guardrails, provisioned throughput vs on-demand.",
    "SRE": "SLO math (99.9% = 43 min/month), burn-rate alerts, and toil budgets.",
    "Observability": "RED/USE methods, cardinality control in Prometheus, tracing with OpenTelemetry.",
    "Functional Safety": "Tool qualification (ISO 26262-8 §11), traceability, and how CI evidence supports an audit. Map it to IEC 62304 / SOX for non-auto employers.",
    "Automotive/SDV": "HIL/SIL pipelines, flashing automation, CANoe in CI, and SDV OTA delivery.",
    "People Management": "Team size, hiring, performance conversations, and a concrete growth story for one report.",
    "Go": "Gap: you will likely be asked to read or write Go. Be honest about level; show a small Go tool you built.",
    "DevSecOps": "SAST/DAST/SCA placement in the pipeline, SBOMs, and blocking vs advisory gates.",
}
ALL_FAMILIES = ["devops", "platform", "sre", "fde", "ai", "eng_mgmt"]


def load_stories():
    """Your STAR stories: data/stories.json, else private/stories.json, else built from the
    quantified achievements the resume parser found. Edit the JSON to sharpen them."""
    from .config import DATA, PRIVATE
    for f in (DATA / "stories.json", PRIVATE / "stories.json"):
        if f.exists():
            return json.loads(f.read_text())
    prof = db.decode(db.one("SELECT parsed FROM profile WHERE id=1")) or {}
    ach = (prof.get("parsed") or {}).get("achievements", [])
    return [{"title": a[:90] + ("…" if len(a) > 90 else ""), "use_for": ALL_FAMILIES,
             "star": f"Situation → Task → Action → Result. Your resume line: {a}"} for a in ach[:5]]


def families(job):
    _, fam = scoring.title_fit(job.get("title"), set())
    if not fam:
        fam = ["devops"]
    if any(f in fam for f in ("eng_mgmt",)) or any(k in (job.get("title") or "").lower() for k in ("manager", "head", "director", "avp", "vice president", "lead")):
        fam = list(dict.fromkeys(fam + ["eng_mgmt"]))
    return fam


def generate(job, use_llm=None):
    fam = families(job)
    matched = job.get("matched") or []
    gaps = job.get("gaps") or []
    questions = []
    for f in fam:
        for q in BANK.get(f, []):
            questions.append({"category": f.replace("_", " ").title(), "q": q})
    deep = [{"skill": s, "focus": SKILL_DEEP[s]} for s in matched if s in SKILL_DEEP]
    gap_plan = [{"skill": s, "plan": SKILL_DEEP.get(s, f"Expect a question on {s}. Prepare one honest example of adjacent work and a 2-week ramp plan.")}
                for s in gaps]
    all_stories = load_stories()
    stories = [s for s in all_stories if any(f in s["use_for"] for f in fam)] or all_stories[:2]
    company = job.get("company") or "the company"
    research = [
        f"Read {company}'s last two engineering blog posts or talks; have one question about them.",
        f"Find the hiring manager on LinkedIn; note team size and what {company} shipped in the last 6 months.",
        "Ask: What does success look like at 90 days? What is the biggest delivery or reliability pain today?",
        "Ask for the compensation band on the first recruiter call before investing in later rounds.",
    ]
    out = {"families": fam, "questions": questions, "deep_dives": deep, "gap_plan": gap_plan,
           "stories": stories, "research": research, "llm": None}
    if (use_llm if use_llm is not None else os.environ.get("ANTHROPIC_API_KEY")) and job.get("description"):
        try:
            out["llm"] = _llm_questions(job)
        except Exception as e:  # never break prep because the LLM call failed
            out["llm"] = {"error": str(e)}
    return out


def _llm_questions(job):
    key = os.environ["ANTHROPIC_API_KEY"]
    prompt = ("You are a hiring manager. Given this job description, list 8 interview questions specific to "
              "this company and role (not generic), each with a one-line note on what a strong answer covers. "
              "Return JSON: [{\"q\":..., \"strong_answer\":...}].\n\nJOB:\n" + (job.get("description") or "")[:8000])
    body = json.dumps({"model": os.environ.get("JOBGRAB_LLM_MODEL", "claude-sonnet-5-5"), "max_tokens": 1500,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        text = json.loads(r.read())["content"][0]["text"]
    start, end = text.find("["), text.rfind("]")
    return json.loads(text[start:end + 1])


def ensure(job_id):
    r = db.decode(db.one("SELECT * FROM prep WHERE job_id=?", (job_id,)))
    if r:
        return r["content"]
    job = db.decode(db.one("SELECT * FROM jobs WHERE id=?", (job_id,)))
    if not job:
        return None
    content = generate(job)
    db.exec_("INSERT OR REPLACE INTO prep (job_id, generated_at, content) VALUES (?,?,?)",
             (job_id, db.now(), json.dumps(content)))
    return content
