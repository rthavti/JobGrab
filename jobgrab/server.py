"""JSON API + static web UI, stdlib only. Binds to 127.0.0.1 unless JOBGRAB_HOST is set, in which
case JOBGRAB_TOKEN is required on every API call (header X-Token or ?token=)."""
import base64
import hmac
import json
import secrets
import mimetypes
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import config, db, prep, profile, vault
from .agents import ApplyAgent, ScoreAgent
from .browser import ensure_session, get_status, open_login, portal_context
from .config import ROOT, SHOTS_DIR
from .portals import PORTALS
from .scheduler import run_cycle

WEB = ROOT / "web"


def _load_token():
    """Per-install secret. Required on every API call, even on localhost: it stops other websites
    open in your browser from driving JobGrab (CSRF) — they cannot read it from the page."""
    if os.environ.get("JOBGRAB_TOKEN"):
        return os.environ["JOBGRAB_TOKEN"]
    f = config.DATA / ".token"
    if not f.exists():
        f.write_text(secrets.token_urlsafe(32))
        try:
            os.chmod(f, 0o600)
        except OSError:
            pass
    return f.read_text().strip()


TOKEN = _load_token()
PUBLIC_BIND = False
SEC_HEADERS = {
    "X-Frame-Options": "DENY",                       # no clickjacking via iframes
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; form-action 'self'",
}


def stats():
    q = lambda sql, a=(): db.one(sql, a)["n"]
    return {
        "jobs": q("SELECT COUNT(*) n FROM jobs"),
        "strong": q("SELECT COUNT(*) n FROM jobs WHERE score>=75"),
        "above_target": q("SELECT COUNT(*) n FROM jobs WHERE est_salary_lpa_high>=?", (config.load()["target"]["min_salary_lpa"],)),
        "queued": q("SELECT COUNT(*) n FROM jobs WHERE status='queued'"),
        "applied": q("SELECT COUNT(*) n FROM jobs WHERE status='applied'"),
        "needs_manual": q("SELECT COUNT(*) n FROM jobs WHERE status='needs_manual'"),
        "replies": q("SELECT COUNT(*) n FROM emails"),
        "interviews": q("SELECT COUNT(*) n FROM applications WHERE stage IN ('interview','assessment','offer')"),
        "by_source": db.rows("SELECT source, COUNT(*) n FROM jobs GROUP BY source ORDER BY n DESC"),
        "by_city": db.rows("SELECT city, COUNT(*) n, ROUND(AVG(score),1) avg FROM jobs GROUP BY city ORDER BY n DESC"),
        "last_runs": db.rows("SELECT agent, started_at, finished_at, status, summary FROM runs ORDER BY id DESC LIMIT 12"),
    }


def list_jobs(qs):
    where, args = ["1=1"], []
    if qs.get("q"):
        where.append("(title LIKE ? OR company LIKE ? OR description LIKE ?)")
        args += [f"%{qs['q']}%"] * 3
    for col in ("status", "city", "source"):
        if qs.get(col):
            where.append(f"{col}=?")
            args.append(qs[col])
    if qs.get("min_score"):
        where.append("score>=?")
        args.append(float(qs["min_score"]))
    if qs.get("min_salary"):
        where.append("est_salary_lpa_high>=?")
        args.append(float(qs["min_salary"]))
    order = {"score": "score DESC", "salary": "est_salary_lpa_high DESC", "new": "first_seen DESC"}.get(qs.get("sort"), "score DESC")
    sql = (f"SELECT id, source, title, company, location, city, url, posted, salary_text, est_salary_lpa_low, "
           f"est_salary_lpa_high, salary_is_estimate, score, score_breakdown, matched, gaps, status, first_seen "
           f"FROM jobs WHERE {' AND '.join(where)} ORDER BY {order} LIMIT 500")
    return [db.decode(r) for r in db.rows(sql, args)]


class H(BaseHTTPRequestHandler):
    server_version = "JobGrab/1.0"

    def log_message(self, *a):
        pass

    def _send(self, code, obj=None, ctype="application/json", raw=None):
        body = raw if raw is not None else json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in SEC_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        """Blocks DNS-rebinding: a hostile domain re-pointed at 127.0.0.1 arrives with its own Host."""
        if PUBLIC_BIND:
            return True
        port = self.server.server_port
        return self.headers.get("Host", "") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _origin_ok(self):
        o = self.headers.get("Origin")
        return o is None or o == f"http://{self.headers.get('Host', '')}" or o == f"https://{self.headers.get('Host', '')}"

    def _auth(self, qs):
        if not (self._host_ok() and self._origin_ok()):
            return False
        given = self.headers.get("X-Token") or qs.get("token") or ""
        return hmac.compare_digest(given, TOKEN)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        u = urlparse(self.path)
        qs = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = unquote(u.path)
        if p == "/healthz":
            return self._send(200, {"ok": True, "version": __import__("jobgrab").__version__})
        if not p.startswith("/api/"):
            return self._static(p)
        if not self._auth(qs):
            return self._send(401, {"error": "token required"})
        try:
            if p == "/api/stats":
                return self._send(200, stats())
            if p == "/api/jobs":
                return self._send(200, list_jobs(qs))
            m = re.fullmatch(r"/api/jobs/(.+)", p)
            if m:
                j = db.decode(db.one("SELECT * FROM jobs WHERE id=?", (m.group(1),)))
                if not j:
                    return self._send(404, {"error": "not found"})
                j["applications"] = db.rows("SELECT * FROM applications WHERE job_id=? ORDER BY id DESC", (j["id"],))
                j["emails"] = db.rows("SELECT * FROM emails WHERE job_id=? ORDER BY received_at DESC", (j["id"],))
                return self._send(200, j)
            m = re.fullmatch(r"/api/prep/(.+)", p)
            if m:
                return self._send(200, prep.ensure(m.group(1)) or {})
            if p == "/api/applications":
                return self._send(200, db.rows(
                    "SELECT a.*, j.title, j.company, j.city, j.score, j.url FROM applications a JOIN jobs j ON j.id=a.job_id "
                    "ORDER BY a.id DESC LIMIT 500"))
            if p == "/api/emails":
                from .agents import mail_range
                start, end = mail_range(config.load())
                start, end = qs.get("start") or start.isoformat(), qs.get("end") or end.isoformat()
                where, args = ["substr(e.received_at,1,10) BETWEEN ? AND ?"], [start, end]
                if qs.get("category"):
                    where.append("e.category=?")
                    args.append(qs["category"])
                sql = ("SELECT e.id, e.job_id, e.application_id, e.received_at, e.sender, e.subject, e.snippet, e.category, "
                       "e.company_guess, e.is_read, e.account, j.title, j.company FROM emails e LEFT JOIN jobs j ON j.id=e.job_id "
                       "WHERE " + " AND ".join(where) + " ORDER BY received_at DESC LIMIT 1000")
                return self._send(200, db.rows(sql, args))
            if p == "/api/email":
                row = db.one("SELECT e.*, j.title, j.company, j.url job_url FROM emails e LEFT JOIN jobs j ON j.id=e.job_id "
                             "WHERE e.id=?", (qs.get("id") or "",))
                if not row:
                    return self._send(404, {"error": "email not found"})
                db.exec_("UPDATE emails SET is_read=1 WHERE id=?", (row["id"],))
                return self._send(200, dict(row))
            if p == "/api/answer-bank":
                from . import questions
                return self._send(200, {"questions": questions.answer_bank(), "ready": questions.ready_jobs()})
            if p == "/api/qbank":
                from . import qbank
                return self._send(200, qbank.bank())
            if p == "/api/results":
                from . import outcomes
                return self._send(200, outcomes.summary(int(qs["days"]) if qs.get("days", "").isdigit() else None))
            if p == "/api/results.csv":
                from . import outcomes
                return self._send(200, raw=outcomes.to_csv(int(qs["days"]) if qs.get("days", "").isdigit() else None)
                                  .encode("utf-8-sig"), ctype="text/csv; charset=utf-8")
            if p == "/api/mail/status":
                from .agents import MailAgent
                accts = [u for u, _ in MailAgent.accounts()]
                last = db.one("SELECT started_at, finished_at, status, summary, log FROM runs WHERE agent='mail' "
                              "ORDER BY id DESC LIMIT 1")
                from .agents import mail_range
                cfg = config.load()
                start, end = mail_range(cfg)
                done = db.one("SELECT finished_at, summary FROM runs WHERE agent='mail' AND finished_at IS NOT NULL "
                              "ORDER BY id DESC LIMIT 1")
                return self._send(200, {"accounts": accts, "vault": vault.backend(), "last": dict(last) if last else None,
                                        "last_done": dict(done) if done else None,
                                        "every": cfg["schedule"].get("mail_every_minutes", 30),
                                        "start": start.isoformat(), "end": end.isoformat(),
                                        "start_set": (cfg.get("mail") or {}).get("start_date", ""),
                                        "end_set": (cfg.get("mail") or {}).get("end_date", ""),
                                        "stored": db.one("SELECT COUNT(*) n FROM emails")["n"]})
            if p == "/api/runs":
                return self._send(200, db.rows("SELECT * FROM runs ORDER BY id DESC LIMIT 100"))
            if p == "/api/settings":
                return self._send(200, config.load())
            if p == "/api/profile":
                pr = profile.get()
                return self._send(200, {"updated_at": pr["updated_at"], "parsed": pr["parsed"]} if pr else {})
            if p == "/api/portals":
                cfg, st, out = config.load(), get_status(), []
                for k, v in PORTALS.items():
                    d = config.BROWSER_DIR / k
                    u = vault.username(k) if vault.backend() else ""
                    out.append({"id": k, "name": v["name"], "login": v["login"],
                                "connected": d.exists() and any(d.iterdir()),
                                "enabled": k in cfg["apply"]["portals_enabled"],
                                "mode": cfg["apply"].get("portal_modes", {}).get(k, cfg["apply"]["mode"]),
                                "has_credentials": bool(u),
                                "username": (u[:2] + "•••" + u[u.find("@"):]) if "@" in u else (u[:2] + "•••" if u else ""),
                                "session": st.get(k, {})})
                return self._send(200, {"portals": out, "vault": vault.backend()})
            m = re.fullmatch(r"/api/screenshot/([\w\-.]+\.png)", p)
            if m and (SHOTS_DIR / m.group(1)).exists():
                return self._send(200, raw=(SHOTS_DIR / m.group(1)).read_bytes(), ctype="image/png")
            return self._send(404, {"error": "unknown route"})
        except Exception as e:
            return self._send(500, {"error": str(e)})

    def do_POST(self):
        u = urlparse(self.path)
        qs = {k: v[0] for k, v in parse_qs(u.query).items()}
        if not self._auth(qs):
            return self._send(401, {"error": "token required"})
        p, body = unquote(u.path), self._body()
        try:
            m = re.fullmatch(r"/api/jobs/(.+)/status", p)
            if m:
                st = body.get("status")
                if st not in ("new", "shortlisted", "queued", "applied", "skipped", "needs_manual"):
                    return self._send(400, {"error": "bad status"})
                db.exec_("UPDATE jobs SET status=?, notes=COALESCE(?, notes) WHERE id=?", (st, body.get("notes"), m.group(1)))
                if st == "applied":  # you applied by hand: track it so replies get matched
                    db.exec_("INSERT INTO applications (job_id, portal, applied_at, mode, result, detail) VALUES (?,?,?,?,?,?)",
                             (m.group(1), "manual", db.now(), "manual", "applied", "Marked applied in JobGrab"))
                return self._send(200, {"ok": True})
            if p == "/api/apply":
                ids = body.get("job_ids") or []
                threading.Thread(target=lambda: ApplyAgent().run(job_ids=ids), daemon=True).start()
                return self._send(202, {"started": len(ids)})
            m = re.fullmatch(r"/api/applications/(\d+)/stage", p)
            if m:
                db.exec_("UPDATE applications SET stage=? WHERE id=?", (body.get("stage"), int(m.group(1))))
                return self._send(200, {"ok": True})
            if p == "/api/run":
                kind = body.get("kind", "full")
                kw = {"scout": kind in ("full", "scout"), "apply": kind == "full"}
                threading.Thread(target=lambda: run_cycle("manual", **kw), daemon=True).start()
                return self._send(202, {"started": kind})
            if p == "/api/mail/account":
                from .agents import MailAgent, mail_addresses, set_mail_addresses
                user = (body.get("user") or "").strip()
                pw = (body.get("app_password") or "").replace(" ", "")
                if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", user, re.I):
                    return self._send(400, {"error": "enter the Gmail address"})
                if not re.fullmatch(r"[a-zA-Z]{16}", pw):
                    return self._send(400, {"error": f"An App Password is exactly 16 letters — you entered {len(pw)} characters. "
                                                     "Your normal Gmail password won't work here: create one at "
                                                     "myaccount.google.com/apppasswords while signed in as " + user})
                ok, msg = MailAgent.test_login(user, pw)
                if not ok:
                    return self._send(400, {"error": msg})
                if not vault.backend():
                    return self._send(400, {"error": "no secure store on this PC — run: pip install keyring"})
                vault.save(f"gmail:{user.lower()}", user, pw)
                set_mail_addresses(mail_addresses() + [user.lower()])
                threading.Thread(target=lambda: MailAgent(config.load()).run(), daemon=True).start()
                return self._send(200, {"ok": True, "message": f"{user} connected — checking the last 30 days now"})
            if p == "/api/mail/remove":
                from .agents import mail_addresses, set_mail_addresses
                user = (body.get("user") or "").strip().lower()
                try:
                    vault.delete(f"gmail:{user}")
                except Exception:
                    pass
                set_mail_addresses([a for a in mail_addresses() if a != user])
                return self._send(200, {"ok": True})
            if p == "/api/enrich":
                from .agents import EnrichAgent
                ids = [str(i) for i in (body.get("job_ids") or [])][:20]
                if not ids:
                    return self._send(400, {"error": "job_ids required"})
                db.exec_(f"UPDATE jobs SET jd_tries=0 WHERE id IN ({','.join('?' * len(ids))})", ids)

                def _go():
                    EnrichAgent(config.load()).run(job_ids=ids)
                    ScoreAgent(config.load()).run()
                threading.Thread(target=_go, daemon=True).start()
                return self._send(202, {"started": len(ids)})
            if p == "/api/mail/range":
                def _d(v):
                    v = (v or "").strip()
                    if v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                        raise ValueError(v)
                    return v
                try:
                    start, end = _d(body.get("start_date")), _d(body.get("end_date"))
                except ValueError as e:
                    return self._send(400, {"error": f"dates must look like 2026-11-01 (got {e})"})
                cfg = config.load()
                cfg.setdefault("mail", {}).update({"start_date": start, "end_date": end})
                config.save(cfg)
                from .agents import MailAgent
                threading.Thread(target=lambda: MailAgent(config.load()).run(), daemon=True).start()
                return self._send(200, {"ok": True})
            if p == "/api/mail/check":
                from .agents import MailAgent
                threading.Thread(target=lambda: MailAgent(config.load()).run(), daemon=True).start()
                return self._send(202, {"started": True})
            if p == "/api/qbank":
                from . import qbank
                return self._send(200, qbank.update(body.get("items") or []))
            if p == "/api/qbank/propose":
                from . import qbank
                return self._send(200, {"proposed": qbank.propose_all()})
            if p == "/api/qbank/apply-ready":
                from . import qbank
                ids = qbank.release()
                if ids:
                    threading.Thread(target=lambda: ApplyAgent(config.load()).run(job_ids=ids, interactive=False),
                                     daemon=True).start()
                return self._send(202, {"started": len(ids)})
            if p == "/api/answer-bank":
                from . import questions
                n = questions.save_answers(body.get("answers") or {})
                return self._send(200, {"saved": n, "ready": questions.ready_jobs()})
            if p == "/api/precheck":
                from . import questions
                threading.Thread(target=questions.check_all, daemon=True).start()
                return self._send(202, {"started": True})
            if p == "/api/settings":
                cfg = config._merge(config.load(), body)
                config.save(cfg)
                return self._send(200, cfg)
            if p == "/api/profile/resume":
                data = base64.b64decode(body["content_b64"])
                parsed = profile.save_resume(body.get("filename", "resume.docx"), data)
                ScoreAgent().run()
                db.exec_("DELETE FROM prep")  # regenerate prep against the new resume
                return self._send(200, parsed)
            m = re.fullmatch(r"/api/portals/(\w+)/credentials", p)
            if m and m.group(1) in PORTALS:
                if not body.get("username") or not body.get("password"):
                    return self._send(400, {"error": "username and password required"})
                where = vault.save(m.group(1), body["username"].strip(), body["password"])
                body.clear()  # drop the password from memory as soon as it is stored
                return self._send(200, {"saved": True, "store": where})
            m = re.fullmatch(r"/api/portals/(\w+)/credentials/delete", p)
            if m and m.group(1) in PORTALS:
                vault.delete(m.group(1))
                return self._send(200, {"deleted": True})
            m = re.fullmatch(r"/api/portals/(\w+)/mode", p)
            if m and m.group(1) in PORTALS:
                mode, enabled = body.get("mode"), body.get("enabled")
                cfg = config.load()
                if mode in ("auto", "review", "off"):
                    cfg["apply"].setdefault("portal_modes", {})[m.group(1)] = mode
                if enabled is not None:
                    pe = [x for x in cfg["apply"]["portals_enabled"] if x != m.group(1)]
                    cfg["apply"]["portals_enabled"] = pe + ([m.group(1)] if enabled else [])
                config.save(cfg)
                return self._send(200, {"ok": True})
            m = re.fullmatch(r"/api/portals/(\w+)/test", p)
            if m and m.group(1) in PORTALS:
                def _t(portal=m.group(1)):
                    with portal_context(portal, headless=True) as ctx:
                        ensure_session(ctx, portal)
                threading.Thread(target=_t, daemon=True).start()
                return self._send(202, {"testing": m.group(1)})
            m = re.fullmatch(r"/api/portals/(\w+)/connect", p)
            if m and m.group(1) in PORTALS:
                from .login import assisted_login
                threading.Thread(target=assisted_login, args=(m.group(1),), daemon=True).start()
                return self._send(202, {"opened": m.group(1)})
            m = re.fullmatch(r"/api/prep/(.+)/regenerate", p)
            if m:
                db.exec_("DELETE FROM prep WHERE job_id=?", (m.group(1),))
                return self._send(200, prep.ensure(m.group(1)))
            return self._send(404, {"error": "unknown route"})
        except Exception as e:
            return self._send(500, {"error": str(e)})

    def _static(self, p):
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        f = (WEB / ("index.html" if p in ("/", "") else p.lstrip("/"))).resolve()
        if not str(f).startswith(str(WEB.resolve())) or not f.is_file() or f.name == "demo-data.json":
            f = WEB / "index.html"
        raw = f.read_bytes()
        if f.name == "index.html":
            raw = raw.replace(b"<head>", f'<head>\n<meta name="jg-token" content="{TOKEN}">'.encode(), 1)
        self._send(200, raw=raw, ctype=mimetypes.guess_type(str(f))[0] or "text/html")


def _qbank_first_run():
    """Import answers you already gave and the questions already seen, then draft proposals (once)."""
    flag = config.DATA / ".qbank_v1"
    if flag.exists():
        return
    try:
        from . import qbank
        qbank.harvest()
        qbank.propose_all()
        flag.write_text("done")
    except Exception as e:
        print("question bank import skipped:", e, flush=True)


def serve(host="127.0.0.1", port=8765):
    threading.Thread(target=_qbank_first_run, daemon=True).start()
    global PUBLIC_BIND
    if host not in ("127.0.0.1", "localhost"):
        if len(os.environ.get("JOBGRAB_TOKEN", "")) < 24:
            raise SystemExit("Refusing to listen beyond localhost without JOBGRAB_TOKEN (24+ random chars).")
        PUBLIC_BIND = True
    httpd = ThreadingHTTPServer((host, port), H)
    print(f"\n  JobGrab is running.  Open  http://127.0.0.1:{port}  in Chrome/Edge.\n  Keep this window open; close it to stop JobGrab.\n", flush=True)
    httpd.serve_forever()
