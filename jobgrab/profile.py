"""Resume ingestion: .docx / .pdf / .txt -> structured profile used by scoring and prep."""
import io
import json
import re

from . import db, skills


def read_text(filename, data: bytes):
    name = filename.lower()
    if name.endswith(".docx"):
        import docx  # python-docx
        d = docx.Document(io.BytesIO(data))
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        for t in d.tables:
            for r in t.rows:
                parts.append(" | ".join(c.text for c in r.cells))
        return "\n".join(parts)
    if name.endswith(".pdf"):
        from pypdf import PdfReader
        return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
    return data.decode("utf-8", "ignore")


ROLE_RE = re.compile(r"^(?P<title>[A-Z][^\n\t]{3,80}?)\s*[\t ]+(?P<dates>[A-Z][a-z]{2} \d{4}\s*[–-]\s*(?:Present|[A-Z][a-z]{2} \d{4}))", re.M)
METRIC_RE = re.compile(r"[^.\n]*\b\d{1,3}%[^.\n]*", re.I)


def parse(text):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    years = re.search(r"(\d{1,2})\+?\s*years", text, re.I)
    roles = []
    for m in ROLE_RE.finditer(text):
        nxt = text[m.end():m.end() + 120].strip().splitlines()
        roles.append({"title": m.group("title").strip(), "dates": m.group("dates"),
                      "employer": nxt[0].strip() if nxt else ""})
    metrics = [s.strip(" -•") for s in METRIC_RE.findall(text)]
    return {
        "name": lines[0].title() if lines else "",
        "headline": lines[1] if len(lines) > 1 else "",
        "years_experience": int(years.group(1)) if years else None,
        "skills": skills.extract(text),
        "roles": roles,
        "achievements": list(dict.fromkeys(metrics))[:12],
        "seniority": "principal" if re.search(r"principal|lead|head|manager", text, re.I) else "senior",
    }


def resume_file():
    """Path of the stored resume (for upload fields), or None."""
    from .config import DATA
    for ext in (".pdf", ".docx", ".doc", ".txt"):
        f = DATA / f"resume{ext}"
        if f.exists():
            return f
    return None


def save_resume(filename, data):
    from .config import DATA
    for old in DATA.glob("resume.*"):
        old.unlink()
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ".pdf"
    (DATA / f"resume{ext}").write_bytes(data)
    text = read_text(filename, data)
    parsed = parse(text)
    db.exec_("INSERT INTO profile (id, updated_at, raw_text, parsed) VALUES (1,?,?,?) "
             "ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at, raw_text=excluded.raw_text, parsed=excluded.parsed",
             (db.now(), text, json.dumps(parsed)))
    return parsed


def get():
    r = db.decode(db.one("SELECT * FROM profile WHERE id=1"))
    return r
