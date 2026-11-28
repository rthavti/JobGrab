"""Skill taxonomy: canonical name -> (weight, synonyms). Weight = how much a JD cares when it lists it."""
import re

TAXONOMY = {
    # CI/CD & release
    "Jenkins": (3, ["jenkins", "jenkinsfile"]),
    "GitLab CI": (3, ["gitlab ci", "gitlab-ci", "gitlab ci/cd"]),
    "GitHub Actions": (3, ["github actions"]),
    "CI/CD": (3, ["ci/cd", "ci cd", "continuous integration", "continuous delivery", "continuous deployment", "pipelines"]),
    "Release Engineering": (2, ["release engineering", "release management", "build and release", "build & release"]),
    "Build Systems": (2, ["build automation", "build systems", "bazel", "gradle", "maven", "cmake"]),
    "Artifactory": (1, ["artifactory", "jfrog", "nexus"]),
    "ArgoCD/GitOps": (2, ["argo cd", "argocd", "gitops", "flux"]),
    # Cloud & infra
    "AWS": (3, ["aws", "amazon web services", "ec2", "s3", "lambda", "eks"]),
    "Azure": (2, ["azure"]),
    "GCP": (2, ["gcp", "google cloud"]),
    "Terraform": (3, ["terraform", "infrastructure as code", "iac"]),
    "Ansible": (1, ["ansible", "chef", "puppet"]),
    "Docker": (2, ["docker", "container"]),
    "Kubernetes": (3, ["kubernetes", "k8s", "eks", "aks", "gke", "openshift"]),
    "Helm": (1, ["helm"]),
    "Linux": (2, ["linux", "unix"]),
    "Networking": (1, ["vpc", "networking", "dns", "load balanc"]),
    # Reliability
    "SRE": (2, ["site reliability", "sre", "slo", "sli", "error budget"]),
    "Observability": (2, ["prometheus", "grafana", "datadog", "splunk", "opentelemetry", "observability", "elk", "new relic"]),
    "Incident Management": (1, ["incident", "on-call", "on call", "postmortem", "root cause", "rca"]),
    "DevSecOps": (2, ["devsecops", "sonarqube", "checkmarx", "blackduck", "vulnerability", "security controls", "security scanning", "sast", "dast", "trivy", "snyk"]),
    "Secrets Management": (2, ["secret management", "secrets management", "hashicorp vault", "secrets manager", "key vault"]),
    "FinOps": (1, ["finops", "cost optimization", "cloud cost"]),
    # Languages
    "Python": (3, ["python"]),
    "Bash": (2, ["bash", "shell script", "shell"]),
    "Go": (2, [r"\bgo\b", "golang"]),
    "Java": (1, [r"\bjava\b"]),
    "PowerShell": (1, ["powershell"]),
    "C/C++": (1, [r"\bc\+\+", r"\bc/c\+\+"]),
    "SQL": (1, [r"\bsql\b", "bigquery", "postgres"]),
    "JavaScript": (1, ["javascript", "typescript", "node.js"]),
    # AI
    "LLMs/GenAI": (3, ["llm", "large language model", "generative ai", "genai", "gen ai", "gemini", "openai", "claude"]),
    "RAG": (2, [r"\brag\b", "retrieval augmented", "vector search", "vector database", "semantic search"]),
    "AI Agents": (3, ["ai agent", "agentic", "multi-agent", "langgraph", "crewai", "autogen", "agent-based"]),
    "AWS Bedrock": (2, ["bedrock"]),
    "MLOps": (2, ["mlops", "ml platform", "model deployment", "machine learning", "ai/ml"]),
    "Backend Development": (3, ["backend software", "backend development", "production services", "distributed systems",
                                "microservices", "production-grade go"]),
    # SCM / process
    "Git": (1, [r"\bgit\b", "gerrit", "perforce", "bitbucket"]),
    "Agile": (1, ["agile", "scrum"]),
    "DORA Metrics": (1, ["dora", "deployment frequency", "lead time", "change failure"]),
    # Domain
    "Automotive/SDV": (2, ["automotive", "software defined vehicle", "sdv", "autosar", "adas", "canoe", "capl", "can bus"]),
    "Functional Safety": (2, ["iso 26262", "aspice", "functional safety", "iec 62304", "do-178", "regulated"]),
    "Embedded Linux": (2, ["embedded", "bsp", "yocto", "board bring-up", "kernel"]),
    "Android": (1, ["android", "aosp"]),
    "IoT": (1, ["iot", "internet of things"]),
    # Leadership
    "People Management": (2, ["manage a team", "people management", "lead a team", "managing teams", "direct reports",
                               "hiring", "mentor", "lead and develop", "team of", r"led a \d+", r"\d+[- ]person team", "leading teams"]),
    "Stakeholder Management": (1, ["stakeholder", "executive", "leadership"]),
    "Customer-facing": (2, ["customer environment", "with customers", "client-facing", "customer-facing", "forward deployed", "pre-sales", "solution architect", "embedded at", "senior stakeholders"]),
}

_compiled = {k: [re.compile(s if s.startswith("\\") else re.escape(s), re.I) for s in syn]
             for k, (_, syn) in TAXONOMY.items()}


def extract(text):
    """Return sorted list of canonical skills mentioned in text."""
    text = text or ""
    return sorted(k for k, pats in _compiled.items() if any(p.search(text) for p in pats))


def weight(skill):
    return TAXONOMY.get(skill, (1, []))[0]


def matched_phrases(text):
    """{canonical skill: the exact phrase used in `text`} — to answer in the asker's own words."""
    out = {}
    for k, pats in _compiled.items():
        for pat in pats:
            m = pat.search(text or "")
            if m:
                out[k] = m.group(0)
                break
    return out
