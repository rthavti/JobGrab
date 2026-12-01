"""The agent crew. Each agent is small, idempotent and logs to the `runs` table.

  ScoutAgent      one per portal: searches queries x cities, harvests job cards (Playwright, your session)
  AtsScoutAgent   startup/company boards via public Greenhouse / Lever / Ashby APIs (no login)
  RemoteBoardsAgent  remote boards with public feeds: Himalayas, Jobicy, Remote OK, We Work Remotely (no login)
  EnrichAgent     opens jobs that lack a description and pulls the full JD
  ScoreAgent      scores every job against the parsed resume, estimates salary
  ApplyAgent      applies (or queues for 1-click approval) with caps, delays, dry-run and screenshots
  MailAgent       reads Gmail over IMAP, keeps only replies tied to your applications, classifies them
  PrepAgent       builds interview prep for shortlisted / applied roles

Orchestrator.cycle() runs them in order; the scheduler calls it at 09:00 and 18:00 IST.
"""
import email
import threading
import email.policy
import hashlib
import imaplib
import json
import os
import random
import re
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header

from . import config, db, prep, profile, salary, scoring, skills, tzrule
from .browser import ensure_session, first_attr, first_text, human_pause, is_logged_out, portal_context
from .config import SHOTS_DIR
from .portals import PORTALS, QUERIES, search_url


class Agent:
    name = "agent"

    def __init__(self, cfg=None):
        self.cfg = cfg or config.load()
        self.log_lines = []

    def log(self, msg):
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
        self.log_lines.append(line)
        print(f"{self.name}: {line}", flush=True)

    def run(self, **kw):
        run_id = db.log_run(self.name)
        try:
            summary = self.work(**kw) or "ok"
            db.finish_run(run_id, "ok", summary, self.log_lines)
            return summary
        except Exception as e:
            self.log(traceback.format_exc())
            db.finish_run(run_id, "error", str(e), self.log_lines)
            return f"error: {e}"

    def work(self):
        raise NotImplementedError


def job_id(source, url, title, company):
    key = re.sub(r"[?#].*$", "", url or "") or f"{title}|{company}"
    return f"{source}:{hashlib.sha1(key.encode()).hexdigest()[:12]}"


class ScoutAgent(Agent):
    def __init__(self, portal, cfg=None):
        super().__init__(cfg)
        self.portal, self.name = portal, f"scout:{portal}"

    BLOCKED_RE = re.compile(r"access denied|you don't have permission to access|unusual (activity|traffic)|"
                            r"just a moment|additional verification required|checking your browser|ray id|"
                            r"verify you are human|are you a robot|security check|captcha|too many requests|"
                            r"let's do a quick security check|join linkedin|sign in to view|authwall", re.I)

    def _diagnose(self, page, url):
        """Why did a results page yield nothing? Saves the page for the debug bundle."""
        try:
            body = page.inner_text("body")[:5000]
        except Exception:
            body = ""
        if is_logged_out(page, self.portal) or re.search(r"sign in|join now|authwall", page.url + body[:600], re.I) \
                and self.portal == "linkedin":
            why = "not signed in (LinkedIn shows the sign-in wall) — reconnect it in Portals & agents"
        elif self.BLOCKED_RE.search(body) or self.BLOCKED_RE.search(page.title() or ""):
            why = "the site blocked the automated browser (Access Denied / security check)"
        elif re.search(r"no (matching )?(jobs|results) found|0 jobs|we couldn.t find", body, re.I):
            why = "no results for this search"
        else:
            why = "results page loaded but no job cards matched the selectors (site markup changed)"
        try:
            d = config.DATA / "debug"
            d.mkdir(parents=True, exist_ok=True)
            stem = d / f"scan_{self.portal}_{datetime.now():%Y%m%d_%H%M%S}"
            page.screenshot(path=str(stem) + ".png", full_page=False)
            (stem.with_suffix(".html")).write_text(page.content()[:400000], encoding="utf-8")
        except Exception:
            pass
        self.log(f"0 jobs on {url} — {why}")
        return why

    def _load_all_cards(self, page, spec):
        """Wait for client-rendered results, then scroll the results pane (LinkedIn only renders what is in view)."""
        try:
            page.wait_for_selector(", ".join(spec["card"]), timeout=15000)
        except Exception:
            return
        panes = spec.get("results_pane")
        for _ in range(8):
            if panes:
                page.evaluate("sels => { for (const s of sels) { const el = document.querySelector(s);"
                              " if (el && el.scrollHeight > el.clientHeight) { el.scrollBy(0, 900); return; } } }", panes)
            else:
                page.mouse.wheel(0, 1500)
            page.wait_for_timeout(600)

    def work(self):
        spec = PORTALS[self.portal]
        cities = list(self.cfg["target"]["locations"])
        new = seen = 0
        empty_streak, reasons = 0, {}
        headed = self.portal in self.cfg.get("scan_headed", ["naukri", "linkedin", "indeed"])
        with portal_context(self.portal, headless=not headed) as ctx:
            sess = ensure_session(ctx, self.portal)
            self.log(f"session: {sess}")
            if sess in ("challenge", "failed") and self.portal == "linkedin":
                return f"needs login ({sess})"
            page = ctx.new_page()
            for q in spec.get("queries") or QUERIES:
                for city in cities:
                    url = search_url(self.portal, q, city)
                    if not url:
                        continue
                    try:
                        page.goto(url, timeout=45000, wait_until="domcontentloaded")
                    except Exception as e:
                        self.log(f"nav fail {url}: {e}")
                        continue
                    if is_logged_out(page, self.portal) and self.portal in ("linkedin", "naukri"):
                        self.log("session expired — reconnect this portal from Portals & agents")
                        return "needs login"
                    human_pause(1, 2)
                    self._load_all_cards(page, spec)
                    found = self._harvest(page, spec, city)
                    if not found:
                        why = self._diagnose(page, url)
                        reasons[why] = reasons.get(why, 0) + 1
                        empty_streak += 1
                        if "blocked" in why or "not signed in" in why:
                            return f"stopped: {why}"          # no point loading 100 more blocked pages
                        if empty_streak >= 6 and seen == 0:
                            return f"stopped after 6 empty searches: {max(reasons, key=reasons.get)}"
                        continue
                    empty_streak = 0
                    for j in found:
                        seen += 1
                        if not tzrule.check(j, self.cfg)[0]:      # US / far-time-zone remote: never stored
                            continue
                        new += db.upsert_job(j)
                    human_pause(3, 7)
        self.log(f"seen {seen}, new {new}" + (f"; empty searches: {reasons}" if reasons else ""))
        return f"{new} new / {seen} seen"

    def _harvest(self, page, spec, city):
        cards = []
        for sel in spec["card"]:
            cards = page.query_selector_all(sel)
            if cards:
                break
        out = []
        for c in cards[:40]:
            title = first_text(c, spec["title"])
            href = first_attr(c, ["a[href]"] + spec["title"])
            if not title or not href:
                continue
            href = href if href.startswith("http") else page.url.split("/")[0] + "//" + page.url.split("/")[2] + href
            company = first_text(c, spec["company"])
            out.append({"id": job_id(self.portal, href, title, company), "source": self.portal, "title": title,
                        "company": company, "location": first_text(c, spec["location"]) or city,
                        "url": href, "apply_url": href, "salary_text": first_text(c, spec["salary"]),
                        "notes": ("exp: " + first_text(c, spec.get("exp", []))) if spec.get("exp") else None,
                        "posted": datetime.now().date().isoformat()})
        if not out:  # generic fallback: any link that looks like a job page
            base = "/".join(page.url.split("/")[:3])
            seen_links = set()
            for a in page.query_selector_all("a[href]"):
                href = a.get_attribute("href") or ""
                if href.startswith("/"):
                    href = base + href
                href = re.sub(r"[?#].*$", "", href) if "linkedin.com" in href else href
                if href in seen_links:
                    continue
                seen_links.add(href)
                if re.search(spec["link_re"], href):
                    t = (a.inner_text() or "").strip().split("\n")[0]
                    if 6 < len(t) < 120:
                        out.append({"id": job_id(self.portal, href, t, ""), "source": self.portal, "title": t,
                                    "company": "", "location": city, "url": href, "apply_url": href,
                                    "posted": datetime.now().date().isoformat()})
        return out


class AtsScoutAgent(Agent):
    """Public job-board APIs. Fast, stable, and fully within the boards' intended use."""
    name = "scout:ats"
    KEYWORDS = re.compile(r"devops|platform|sre|site reliability|infrastructure|forward deployed|release|"
                          r"build|ci/cd|engineering manager|cloud", re.I)
    LOCS = re.compile(r"india|hyderabad|bengaluru|bangalore|chennai|pune|remote|singapore|london|"
                      r"amsterdam|netherlands|paris|kuala lumpur", re.I)

    def _get(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": "JobGrab/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    def work(self):
        wl, new = self.cfg["ats_watchlist"], 0
        for slug in wl.get("greenhouse", []):
            new += self._board(slug, f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
                               lambda d: d.get("jobs", []),
                               lambda j: (j["title"], j.get("location", {}).get("name", ""), j["absolute_url"],
                                          re.sub("<[^>]+>", " ", _unescape(j.get("content", "")))))
        for slug in wl.get("lever", []):
            new += self._board(slug, f"https://api.lever.co/v0/postings/{slug}?mode=json", lambda d: d,
                               lambda j: (j["text"], j.get("categories", {}).get("location", ""), j["hostedUrl"],
                                          j.get("descriptionPlain", "")))
        for slug in wl.get("ashby", []):
            new += self._board(slug, f"https://api.ashbyhq.com/posting-api/job-board/{slug}", lambda d: d.get("jobs", []),
                               lambda j: (j["title"], j.get("location", ""), j["jobUrl"], j.get("descriptionPlain", "")))
        return f"{new} new"

    def _board(self, slug, url, items, fields):
        try:
            data = self._get(url)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
            self.log(f"{slug}: skipped ({e})")
            return 0
        n = 0
        for j in items(data):
            title, loc, link, desc = fields(j)
            if (self.KEYWORDS.search(title) and not scoring.NON_ENGINEERING.search(title)
                    and scoring.canonical_city(loc) in self.cfg["target"]["locations"]
                    and tzrule.check({"title": title, "location": loc, "description": desc}, self.cfg)[0]):
                n += db.upsert_job({"id": job_id("ats", link, title, slug), "source": f"ats:{slug}",
                                    "title": title, "company": slug.title(), "location": loc, "url": link,
                                    "apply_url": link, "description": desc[:20000],
                                    "company_type": "startup/product", "posted": datetime.now().date().isoformat()})
        self.log(f"{slug}: {n} new")
        return n


def _name_of(x):
    """Feed fields documented as objects ({'name': 'India'}) sometimes arrive as plain strings ('India')."""
    if isinstance(x, dict):
        return str(x.get("name") or x.get("slug") or x.get("alpha2") or "")
    return str(x or "")


class RemoteBoardsAgent(Agent):
    """Remote-job boards with free public feeds (Himalayas, Jobicy, Remote OK, We Work Remotely).
    No accounts: each listing links to the employer's own application page, which ApplyAgent handles.
    Polled with the normal twice-a-day scan (the boards ask for no more than hourly; data refreshes daily)."""
    name = "scout:remote"
    # who may apply: worldwide, or a region that includes India
    OPEN_TO_INDIA = re.compile(r"^\s*$|anywhere|worldwide|global|world|apac|asia|india|south asia|"
                               r"remote\s*$|no restriction|all (countries|locations)", re.I)
    QUERIES = ("devops", "site reliability", "platform engineer", "release engineer", "infrastructure engineer",
               "cloud engineer", "forward deployed")

    def _get(self, url, raw=False):
        req = urllib.request.Request(url, headers={"User-Agent": "JobGrab/1.0 (personal job search)",
                                                   "Accept": "application/json, application/rss+xml, */*"})
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
        return body if raw else json.loads(body)

    def _keep(self, title, where, desc, tz=None):
        if not AtsScoutAgent.KEYWORDS.search(title or "") or scoring.NON_ENGINEERING.search(title or ""):
            return None
        if not self.OPEN_TO_INDIA.search(where or ""):
            return None                                    # e.g. "USA only", "Germany": not hireable from India
        loc = "Remote" + (f" - {where}" if where and where.strip() else " - Worldwide")
        if tz:
            loc += " (" + ", ".join(f"UTC{o:+g}" for o in tz) + ")"
        job = {"title": title, "location": loc, "description": desc or ""}
        return loc if tzrule.check(job, self.cfg)[0] else None

    def _save(self, board, title, company, loc, link, desc, salary=None):
        return db.upsert_job({"id": job_id(board, link, title, company), "source": f"remote:{board}",
                              "title": title, "company": company or "", "location": loc, "url": link,
                              "apply_url": link, "description": (desc or "")[:20000], "salary_text": salary,
                              "company_type": "remote-first", "posted": datetime.now().date().isoformat()})

    @staticmethod
    def _offsets(vals):
        out = []
        for v in vals or []:
            try:                                   # "+5.5", "-8", 5.5
                out.append(float(str(v).replace("UTC", "").replace("GMT", "").strip()))
                continue
            except ValueError:
                pass
            m = re.search(r"([+-]?\d{1,2})(?::?(\d{2}))?", str(v))
            if m:
                h = int(m.group(1))
                out.append(h + (0.5 if m.group(2) == "30" else 0) * (1 if h >= 0 else -1))
        return out

    def himalayas(self):
        n = 0
        for q in self.QUERIES:
            try:
                data = self._get(f"https://himalayas.app/jobs/api/search?q={urllib.parse.quote(q)}&sort=recent")
            except Exception as e:
                self.log(f"himalayas '{q}': skipped ({e})")
                continue
            for j in data.get("jobs", []):
                where = ", ".join(_name_of(x) for x in (j.get("locationRestrictions") or []))
                tz = self._offsets(j.get("timezoneRestrictions"))
                desc = re.sub("<[^>]+>", " ", _unescape(j.get("description") or j.get("excerpt") or ""))
                loc = self._keep(j.get("title"), where, desc, tz)
                if loc and j.get("applicationLink"):
                    sal = (f"{j.get('currency') or ''} {j.get('minSalary') or ''}-{j.get('maxSalary') or ''}"
                           if j.get("minSalary") else None)
                    n += self._save("himalayas", j["title"], j.get("companyName"), loc, j["applicationLink"], desc, sal)
            human_pause(1, 2)
        return n

    def jobicy(self):
        n = 0
        for tag in ("devops", "sre", "platform", "kubernetes"):
            try:
                data = self._get(f"https://jobicy.com/api/v2/remote-jobs?count=100&tag={tag}")
            except Exception as e:
                self.log(f"jobicy '{tag}': skipped ({e})")
                continue
            for j in data.get("jobs", []):
                desc = re.sub("<[^>]+>", " ", _unescape(j.get("jobDescription") or j.get("jobExcerpt") or ""))
                loc = self._keep(j.get("jobTitle"), j.get("jobGeo") or "", desc)
                if loc and j.get("url"):
                    n += self._save("jobicy", _unescape(j["jobTitle"]), _unescape(j.get("companyName")), loc, j["url"], desc)
            human_pause(1, 2)
        return n

    def remoteok(self):
        try:
            data = self._get("https://remoteok.com/api?tag=devops")
        except Exception as e:
            self.log(f"remoteok: skipped ({e})")
            return 0
        n = 0
        for j in data[1:] if isinstance(data, list) else []:   # item 0 is the board's legal notice
            desc = re.sub("<[^>]+>", " ", _unescape(j.get("description") or ""))
            loc = self._keep(j.get("position"), j.get("location") or "", desc)
            if loc and (j.get("apply_url") or j.get("url")):
                n += self._save("remoteok", j["position"], j.get("company"), loc, j.get("url") or j["apply_url"], desc)
        return n

    def weworkremotely(self):
        import xml.etree.ElementTree as ET
        try:
            root = ET.fromstring(self._get("https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss", raw=True))
        except Exception as e:
            self.log(f"weworkremotely: skipped ({e})")
            return 0
        n = 0
        for it in root.iter("item"):
            raw_title = (it.findtext("title") or "")
            company, _, title = raw_title.partition(": ")
            desc = re.sub("<[^>]+>", " ", _unescape(it.findtext("description") or ""))
            loc = self._keep(title or raw_title, it.findtext("region") or "", desc)
            if loc and it.findtext("link"):
                n += self._save("weworkremotely", title or raw_title, company, loc, it.findtext("link"), desc)
        return n

    def work(self):
        boards = self.cfg.get("remote_boards", ["himalayas", "jobicy", "remoteok", "weworkremotely"])
        res = {}
        for b in boards:
            if not hasattr(self, b):
                continue
            try:                       # one board changing its feed must not stop the others
                res[b] = getattr(self, b)()
            except Exception as e:
                self.log(f"{b}: skipped ({e.__class__.__name__}: {str(e)[:120]})")
                res[b] = 0
        self.log("new: " + ", ".join(f"{k} {v}" for k, v in res.items()))
        return f"{sum(res.values())} new"


def _unescape(s):
    import html
    return html.unescape(s or "")


class LivenessAgent(Agent):
    """Opens every open job's posting (no login, no applying) and marks expired ones closed."""
    name = "liveness"

    def work(self, limit=300):
        from playwright.sync_api import sync_playwright
        rows = db.rows("SELECT id, url, apply_url FROM jobs WHERE status IN ('new','shortlisted','queued','needs_manual') "
                       "ORDER BY score DESC LIMIT ?", (limit,))
        closed = 0
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            page = b.new_page()
            for r in rows:
                try:
                    resp = page.goto(r["apply_url"] or r["url"], timeout=30000, wait_until="domcontentloaded")
                    human_pause(1, 2)
                    gone = (resp is not None and resp.status in (404, 410)) or CLOSED_RE.search(page.inner_text("body")[:6000]) \
                        or moved_to_homepage(r["apply_url"] or r["url"], page.url)
                    if gone and not page.query_selector("form input[type=email], form input[type=file]"):
                        db.exec_("UPDATE jobs SET status='closed', notes='Posting closed (liveness check)' WHERE id=?", (r["id"],))
                        closed += 1
                except Exception as e:
                    self.log(f"{r['id']}: {e}")
            b.close()
        return f"closed {closed} of {len(rows)}"


class EnrichAgent(Agent):
    """Fetches full job descriptions. Order: the standard JobPosting data block (JSON-LD) that job pages publish
    for Google, over plain HTTP (no browser window); then the page in a browser (visible for portals that block
    hidden browsers); then the portal's description element. Highest-scoring jobs first; gives up after 3 tries."""
    name = "enrich"
    BLOCKED = re.compile(r"access denied|you don't have permission|just a moment|verify(ing)? you are human|"
                         r"captcha|unusual traffic|request blocked", re.I)

    def work(self, limit=80, browser=True, job_ids=None):
        if job_ids:
            todo = [db.one("SELECT id, source, url, apply_url, title FROM jobs WHERE id=?", (i,)) for i in job_ids]
            todo = [t for t in todo if t]
        else:
            todo = db.rows("SELECT id, source, url, apply_url, title FROM jobs WHERE (description IS NULL OR description='') "
                           "AND status NOT IN ('skipped','closed') AND COALESCE(jd_tries,0) < 3 "
                           "ORDER BY COALESCE(score,0) DESC, first_seen DESC LIMIT ?", (limit,))
        done, need_browser = 0, []
        for j in todo:                                     # 1) HTTP + JSON-LD: fast, no window
            desc = self._http_jd(j["url"])
            if desc:
                self._save(j, desc, "jd: job page data")
                done += 1
            else:
                need_browser.append(j)
        headed = set(self.cfg.get("scan_headed", ["naukri", "linkedin", "indeed"]))
        if browser == "quiet":            # 3-hourly: hidden browser only, never pops a window
            quiet = [j for j in need_browser if (j["source"] if j["source"] in PORTALS else "ats") not in headed]
            for j in need_browser:
                if j not in quiet:
                    self._fail(j, "this portal needs a visible browser; the 9:00 / 18:00 run will try", count=False)
            need_browser = quiet
        if browser and need_browser:
            by_portal = {}
            for j in need_browser:
                by_portal.setdefault(j["source"] if j["source"] in PORTALS else "ats", []).append(j)
            for portal, jobs in by_portal.items():
                with portal_context(portal, headless=portal not in headed) as ctx:
                    page = ctx.new_page()
                    for j in jobs:
                        done += self._browser_jd(page, portal, j)
        elif need_browser and not browser:
            for j in need_browser:
                self._fail(j, "not in the page data; the browser pass at the next 9:00 / 18:00 run will try", count=False)
        return f"fetched {done}/{len(todo)} descriptions"

    def _save(self, j, desc, how):
        db.exec_("UPDATE jobs SET description=?, jd_note=? WHERE id=?", (desc[:20000], how, j["id"]))

    def _fail(self, j, why, count=True):
        db.exec_("UPDATE jobs SET jd_note=?, jd_tries=COALESCE(jd_tries,0)+? WHERE id=?", (why, 1 if count else 0, j["id"]))

    def _http_jd(self, url):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                                       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
                                                       "Accept-Language": "en-IN,en;q=0.9"})
            with urllib.request.urlopen(req, timeout=20) as r:
                html = r.read(3_000_000).decode("utf-8", "ignore")
        except Exception:
            return ""
        return jsonld_description(html)

    def _browser_jd(self, page, portal, j):
        try:
            page.goto(j["url"], timeout=40000, wait_until="domcontentloaded")
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            body = page.inner_text("body")[:6000] if page.query_selector("body") else ""
            if self.BLOCKED.search(body) or self.BLOCKED.search(page.title() or ""):
                self._fail(j, f"{PORTALS.get(portal, {}).get('name', portal)} blocked the automated browser — open the posting")
                return 0
            if CLOSED_RE.search(body):
                db.exec_("UPDATE jobs SET status='closed', notes='Posting closed', jd_note='posting closed' WHERE id=?", (j["id"],))
                return 0
            desc = jsonld_description(page.content())
            if not desc:
                sels = (PORTALS[portal]["desc"] if portal in PORTALS else []) + [
                    "[class*=JDC__dang-inner-html]", "[class*=job-desc]", "section[class*=job-desc]", "#jobDescriptionText",
                    ".jobs-description__content", ".show-more-less-html__markup", "[class*=jobDescription]",
                    "[class*=job_description]", "[data-testid*=description i]", "[class*=description]", "#job-details",
                    "article", "main"]
                for sel in sels:
                    el = page.query_selector(sel)
                    if el:
                        t = el.inner_text().strip()
                        if len(t) > 200:
                            desc = t
                            break
            for _ in range(8):                                 # pages that draw the JD a few seconds late
                if desc and len(desc) >= 200:
                    break
                desc = page.evaluate(JD_BLOCK_JS) or ""          # unknown layout: the block that reads like a JD
                if len(desc) < 200:
                    page.wait_for_timeout(1250)
                    desc = jsonld_description(page.content()) or desc
            if desc and len(desc) > 200 and not self.BLOCKED.search(desc[:500]):
                self._save(j, desc, "jd: posting page")
                return 1
            if re.search(r"sign in|log in|login", body[:1500], re.I) and is_logged_out(page, portal):
                self._fail(j, f"{PORTALS.get(portal, {}).get('name', portal)} wants a login to show the JD — Finish login once")
            else:
                self._fail(j, "description not found on the page — open the posting")
            return 0
        except Exception as e:
            self._fail(j, f"page did not load ({e.__class__.__name__})")
            return 0


# Finds the element that holds the job description on any site: most JD-section words, fewest menu links,
# and the tightest container that still holds (almost) all of them.
JD_BLOCK_JS = r"""() => {
  const KW = /responsibilit|requirement|qualification|what you('|\u2019)ll do|about the (role|job)|job description|key skills|must[- ]have|nice to have|experience in|years of experience|you will|we are looking/ig;
  const cands = [];
  for (const el of document.querySelectorAll('div,section,article,main,td,ul')) {
    if (el.closest('nav,header,footer,aside')) continue;
    const t = (el.innerText || '').trim(); const n = t.length;
    if (n < 300 || n > 25000) continue;
    const hits = (t.match(KW) || []).length; if (hits < 2) continue;
    const lt = [...el.querySelectorAll('a')].reduce((s, a) => s + (a.innerText || '').length, 0);
    if (lt / n > 0.25) continue;                       // job lists, menus
    cands.push({t, n, hits});
  }
  if (!cands.length) return '';
  const maxHits = Math.max(...cands.map(c => c.hits));
  const good = cands.filter(c => c.hits >= Math.ceil(maxHits * 0.8)).sort((a, b) => a.n - b.n);
  return good[0].t;
}"""


def jsonld_description(html):
    """Description from <script type="application/ld+json"> JobPosting blocks (published for Google Jobs)."""
    for m in re.finditer(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html or "", re.S | re.I):
        try:
            data = json.loads(m.group(1).strip())
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop()
            if isinstance(d, dict):
                if "@graph" in d:
                    stack.extend(d["@graph"] if isinstance(d["@graph"], list) else [d["@graph"]])
                t = d.get("@type")
                if (t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t)) and d.get("description"):
                    txt = _unescape(str(d["description"]))              # often HTML-escaped HTML
                    txt = re.sub(r"(?i)<br\s*/?>|</(p|li|div|h\d)>|<li[^>]*>", "\n", txt)
                    txt = _unescape(re.sub(r"<[^>]+>", " ", txt))
                    txt = re.sub(r"[ \t\xa0]+", " ", txt)
                    txt = re.sub(r"\n\s*\n\s*\n+", "\n\n", txt).strip()
                    if len(txt) > 200:
                        return txt
            elif isinstance(d, list):
                stack.extend(d)
    return ""


class ScoreAgent(Agent):
    name = "score"

    def work(self):
        prof = profile.get()
        if not prof:
            return "no resume uploaded yet"
        p = prof["parsed"]
        n = 0
        for j in db.rows("SELECT * FROM jobs"):
            j = db.decode(j)
            city = scoring.canonical_city(j.get("location"))
            salary.resolve(j, city)
            j["skills"] = skills.extract(f"{j.get('title','')}\n{j.get('description') or ''}")
            s, br, matched, gaps = scoring.score(j, p, self.cfg)
            db.exec_("UPDATE jobs SET score=?, score_breakdown=?, matched=?, gaps=?, skills=?, city=?, "
                     "est_salary_lpa_low=?, est_salary_lpa_high=?, salary_is_estimate=? WHERE id=?",
                     (s, json.dumps(br), json.dumps(matched), json.dumps(gaps), json.dumps(j["skills"]), city,
                      j["est_salary_lpa_low"], j["est_salary_lpa_high"], j["salary_is_estimate"], j["id"]))
            n += 1
        return f"scored {n}"


SCREENING = [  # (question regex, answers key) — first match wins
    (r"(which|what) year .{0,40}(start|began|begin|joined)|since (which|what) year|(start|starting|joining) year|"
     r"year (did )?you (first )?(start|began|begin)", "career_start_year"),
    (r"\bare you (currently )?(located|based|living|residing|staying) (in|at|near|around)\b", "located_in"),
    (r"first name|given name", "first_name"),
    (r"last name|surname|family name", "last_name"),
    (r"full name|^name\b|your name", "full_name"),
    (r"citizen or resident of any of the following|cuba|north korea|sanctioned countr|embargoed countr", "sanctioned_country_citizen"),
    (r"country of citizenship|citizenship", "citizenship"),
    (r"(previously|ever|before)\s+(been\s+)?(worked|employed)\s+(for|at|by)\b|have you (ever )?(worked|been employed) "
     r"(for|at|by)\b|former (employee|intern)|employed (by|at) (us|this company)", "worked_here_before"),
    (r"how did you (hear|learn|find out) about|where did you (hear|find)|referral source|^source\b", "how_heard"),
    (r"e-?mail", "email"),
    (r"^country\b|country of residence", "country"),
    (r"total.*experience|years of experience|how many years", "total_experience_years"),
    (r"relevant.*experience|devops.*experience|ci/cd.*experience", "relevant_experience_years"),
    (r"current.*ctc|current.*salary|current.*compensation", "current_ctc_lpa"),
    (r"expected.*ctc|expected.*salary|expected.*compensation", "expected_ctc_lpa"),
    (r"notice period|how soon can you (join|start)|earliest (start|joining)|joining (date|time)", "notice_period_days"),
    (r"current location|where are you (currently )?(located|based)|current city|^location|^city", "current_location"),
    (r"preferred (first )?name", "first_name"),
    (r"relocat", "willing_to_relocate"),
    (r"phone|mobile", "phone"),
    (r"linkedin", "linkedin"),
    (r"authori[sz]ed to work|work permit|legally", "work_authorization_india"),
    (r"sponsor", "requires_sponsorship_abroad"),
]


LEARNED = None


def _clean_opt(o):
    """'🇮🇳 India +91' -> 'india +91': drop flags/emoji/punctuation at the start, lower-case."""
    return re.sub(r"^[^a-z0-9]+", "", (o or "").strip().lower())


def _pick_option(options, val):
    """Choose an option only when it is unambiguous:
    exact match -> the only option starting with the answer -> the only option containing it as a whole word.
    Flags/emoji are ignored. Anything ambiguous returns None (left for you, never guessed)."""
    v = _clean_opt(val)
    if not v:
        return None
    opts = [o for o in options if o and _clean_opt(o) not in ("select...", "select", "--", "")]
    for test in (lambda c: c == v,
                 lambda c: re.sub(r"\s*\+?\d+$", "", c) == v,          # 'india +91' == 'india'
                 lambda c: c.startswith(v + " ") or c.startswith(v + "(") or c.startswith(v + ","),
                 lambda c: re.search(rf"\b{re.escape(v)}\b", c) is not None):
        hits = [o for o in opts if test(_clean_opt(o))]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            exact_word = [o for o in hits if _clean_opt(o).split(" +")[0] == v]
            return exact_word[0] if len(exact_word) == 1 else None
    return None


def _norm_label(t):
    return re.sub(r"[^a-z0-9 ]+", "", re.sub(r"\s+", " ", (t or "").lower().replace("*", ""))).strip()[:160]


def learned_answers():
    global LEARNED
    if LEARNED is None:
        f = config.DATA / "learned_answers.json"
        LEARNED = json.loads(f.read_text()) if f.exists() else {}
    return LEARNED


def learn(snapshot, known_keys):
    """Remember answers you typed by hand (exact question text -> your answer) for next time."""
    la = learned_answers()
    changed = False
    for label, val in snapshot.items():
        k = _norm_label(label)
        if k and val and len(k) > 2 and k not in known_keys and la.get(k) != val:
            la[k] = val
            changed = True
    if changed:
        (config.DATA / "learned_answers.json").write_text(json.dumps(la, indent=2, ensure_ascii=False))
    try:                                          # what you typed by hand is an approved answer in the question bank
        from . import qbank
        for label, val in snapshot.items():
            k = qbank.norm(label)
            if len(k) > 2 and val and _norm_label(label) not in known_keys:
                qbank.record(None, [{"label": label, "kind": "text"}])
                db.exec_("UPDATE qa SET answer=?, status='approved', source='you', confidence=1, "
                         "note='Typed by you during an application', updated_at=? WHERE label_norm=?", (val, db.now(), k))
        qbank.invalidate()
        qbank.release()
    except Exception:
        pass


SUCCESS_RE = re.compile(
    r"thank(s| you) for (applying|your application|your interest)|application (has been |was )?(successfully )?"
    r"(submitted|received|sent|complete)|you('ve| have) (successfully )?applied|successfully applied|"
    r"your application (is|has been) (on its way|submitted)|we('ve| have) received your application|applied successfully|"
    r"je sollicitatie is (verstuurd|verzonden|ontvangen)|bedankt voor je sollicitatie|"
    r"votre candidature a (bien )?été (envoyée|transmise|reçue)|merci pour votre candidature|"
    r"ihre bewerbung wurde (erfolgreich )?(gesendet|übermittelt|versandt)|vielen dank für ihre bewerbung|"
    r"permohonan anda telah dihantar", re.I)
ERROR_RE = re.compile(r"this field is required|is required|please (fill|enter|select|complete)|can't be blank|invalid", re.I)
# Indeed and others localise by country: nl / fr / de / ms (Netherlands, Paris, Germany, Malaysia) + English
APPLY_WORDS = ("Apply with Indeed", "Apply for this job", "Apply now", "Easy Apply", "Apply", "I'm interested", "I am interested",
               "Snelsollicitatie", "Solliciteer nu", "Solliciteren", "Solliciteer",
               "Postuler maintenant", "Candidature simplifiée", "Postuler", "Candidater",
               "Jetzt bewerben", "Schnellbewerbung", "Bewerben", "Mohon sekarang", "Mohon")
SUBMIT_WORDS = ("Submit your application", "Submit application", "Submit", "Sollicitatie versturen", "Verzenden",
                "Versturen", "Envoyer ma candidature", "Envoyer", "Soumettre", "Bewerbung absenden", "Absenden",
                "Bewerbung senden", "Hantar permohonan", "Hantar")
NEXT_WORDS = ("Review your application", "Review", "Next", "Continue", "Doorgaan", "Volgende", "Controleren",
              "Continuer", "Suivant", "Vérifier", "Weiter", "Überprüfen", "Seterusnya", "Teruskan")
EXTERNAL_RE = re.compile(r"apply on (the )?company('s)? (site|website)|apply externally|continue to (the )?company|continue to apply|"
                         r"continuer pour postuler|continuer vers le site|doorgaan met solliciteren|weiter zur bewerbung|"
                         r"teruskan untuk memohon|"
                         r"solliciteren op (de )?(bedrijfs)?website|op de website van het bedrijf|"
                         r"postuler sur le site (de l'entreprise|de l’entreprise|de l'employeur)|"
                         r"auf (der )?(unternehmens|firmen)website bewerben|mohon di laman (web )?syarikat", re.I)
CLOSED_RE = re.compile(
    r"\b(this|the) (position|job|role|posting|vacancy|opening|requisition)( you('re| are) looking for)? "
    r"(is|has been|was) (no longer (available|accepting applications|open|active|posted)|closed|filled|removed|expired)|"
    r"no longer accepting applications|(is|are) not accepting applications|this job (has )?(expired|is closed)|"
    r"job (posting )?(has )?expired|job not found|page not found|404 not found|"
    r"(deze )?vacature is (niet meer beschikbaar|verlopen|gesloten)|"
    r"(cette )?offre (d'emploi |d’emploi )?(n'est plus disponible|n’est plus disponible|a expiré)|"
    r"(diese )?stelle(nanzeige)? ist nicht mehr verfügbar|stellenangebot ist abgelaufen|"
    r"jawatan ini (telah ditutup|tidak lagi tersedia)", re.I)
HUMAN_CHECK_RE = re.compile(r"confirm (that )?you are (a )?human|verify(ing)? (that )?you are (a )?human|are you a robot|"
                            r"checking your browser|just a moment\.\.\.|complete the security check|unusual traffic|"
                            r"press (and|&) hold|additional verification required|access denied|"
                            r"you don't have permission to access|request (was )?blocked", re.I)
# portal shows "Login to apply" / "Register to apply" instead of an Apply button when the session has expired
LOGIN_TO_APPLY_RE = re.compile(r"^\s*(log ?in|sign ?in|register|sign up)( now)? to apply\b", re.I)
# one-click portals (Shine, Naukri, Foundit, Hirist) turn the button into "Applied" instead of showing a page
APPLIED_STATE_RE = re.compile(r"^\s*(applied|already applied|application sent|applied successfully|✓\s*applied)\s*$", re.I)
EMBED_ATS = re.compile(r"(greenhouse\.io/embed|boards\.greenhouse\.io|job-boards\.greenhouse\.io|jobs\.lever\.co|"
                       r"jobs\.ashbyhq\.com|apply\.workable\.com|jobs\.smartrecruiters\.com)", re.I)
ALREADY_RE = re.compile(r"you('ve| have) already applied|already applied (to|for) this|application already submitted", re.I)


def settle(page, max_wait=25):
    """Let redirects finish and wait out self-clearing checks (Cloudflare 'verifying you are human',
    Indeed's 'Additional verification'): in a real, visible Chrome they pass by themselves in a few seconds.
    Returns True if the page is clear, False if a check is still showing."""
    try:
        page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:
        pass
    deadline = time.time() + max_wait
    while True:
        try:
            body = page.inner_text("body")[:4000] if page.query_selector("body") else ""
            title = page.title() or ""
        except Exception:
            body, title = "", ""
        if not (HUMAN_CHECK_RE.search(body) or HUMAN_CHECK_RE.search(title)):
            try:
                page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass
            return True
        if time.time() > deadline:
            return False
        page.wait_for_timeout(1500)


def short_link(page_url, job):
    """The link to show you: the page you'd land on, unless it's a huge tracking redirect."""
    u = page_url or ""
    if len(u) > 160 or "/rc/clk" in u or "/uie/clk" in u or "/pagead/" in u:
        return job.get("url") or u[:160]
    return u


def _count_applied_state(page):
    try:
        return page.locator("button, a, span, div[role=button]").filter(has_text=APPLIED_STATE_RE).count()
    except Exception:
        return 0


def _login_gate(page):
    """Visible 'Login to apply' / 'Register to apply' control, or None."""
    try:
        loc = page.locator("button, a, [role=button]").filter(has_text=LOGIN_TO_APPLY_RE)
        for i in range(min(loc.count(), 4)):
            if loc.nth(i).is_visible():
                return loc.nth(i)
    except Exception:
        pass
    return None


def clean_url(url):
    """Links some sources store in a form that downloads instead of opening (jobs.workable.com/…/x.md)."""
    u = (url or "").strip()
    if re.search(r"jobs\.workable\.com/.+\.md$", u):
        u = u[:-3]
    return u


def confirmed(page, before_url=""):
    """True only on an explicit confirmation — never on the word 'applied' alone."""
    try:
        body = page.inner_text("body")[:15000]
    except Exception:
        return False
    if SUCCESS_RE.search(body):
        return True
    url = page.url.lower()
    if url != (before_url or "").lower() and re.search(r"confirm|thank|success|submitted", url):
        return not page.query_selector("[aria-invalid=true]")
    return False


GENERIC_SPEC = {"apply": ["a:has-text('Apply for this job')", "button:has-text('Apply for this job')",
                          "button:has-text('Apply now')", "a:has-text('Apply now')"], "external_markers": []}
# Company ATSs that force an account per employer: never auto-registered, always handed to you with the link.
ACCOUNT_ATS = re.compile(r"myworkdayjobs|workday|successfactors|jobs\.sap\.com|career\d*\.successfactors|taleo|icims|oraclecloud|brassring|avature|phenompeople|"
                         r"amazon\.jobs|careers\.google|jobs\.apple|careers\.microsoft|metacareers", re.I)


# job boards whose own login JobGrab manages; any other host is the employer's site
PORTAL_HOST_RE = re.compile(r"indeed\.|linkedin\.|naukri\.|foundit\.|monsterindia\.|instahyre\.|cutshort\.|hirist\.|"
                            r"wellfound\.|angel\.co|hiringhood\.|shine\.com|iimjobs\."
                            + os.environ.get("JOBGRAB_PORTAL_HOSTS_EXTRA", ""), re.I)   # extra hosts: tests only


ACCOUNT_ATS_HTML = re.compile(r"jobs2web|rmk-map|successfactors\.(com|eu)|sapsf|taleo\.net|icims\.com/|"
                              r"myworkdayjobs\.com|wd\d\.myworkday|brassring|oraclecloud\.com/hcm", re.I)


COOKIE_DECLINE = ("Use necessary cookies only", "Necessary cookies only", "Only necessary", "Essential cookies only",
                  "Accept only essential", "Accept essential", "Only essential", "Reject all", "Reject cookies",
                  "Reject optional", "Reject non-essential", "Decline all", "Decline cookies", "Decline optional",
                  "Decline", "Reject", "Deny", "Refuse all", "Refuse", "Tout refuser", "Refuser", "Alles ablehnen",
                  "Ablehnen", "Alleen noodzakelijke", "Weigeren", "Nur notwendige", "Tolak")


def dismiss_cookies(page):
    """Close a cookie/consent banner choosing the most private option (never 'accept all')."""
    for t in COOKIE_DECLINE:
        try:
            pat = re.compile(rf"^\s*{re.escape(t)}( all| cookies)?\s*$", re.I)
            b = page.get_by_role("button", name=pat)
            if not b.count():   # consent dialogs sometimes use links / unlabeled divs
                b = page.locator("button, a, [role=button]").filter(has_text=pat)
            if b.count() and b.first.is_visible():
                b.first.click(timeout=3000)
                return t
        except Exception:
            continue
    return None


def moved_to_homepage(requested, final):
    """A job link that lands on the site's front page = the posting was taken down."""
    from urllib.parse import urlparse
    a, b = urlparse(requested or ""), urlparse(final or "")
    specific = (a.path.strip("/") or a.query) and not a.netloc.startswith("to.indeed")
    return bool(specific) and b.path.strip("/") in ("", "home", "en", "en-us", "en-in", "careers", "jobs") and not b.query


def safe_click(el, page=None):
    """Click that survives invisible overlays (tracking/recaptcha iframes, cookie layers):
    normal click -> dismiss common banners -> JS click."""
    try:
        el.click(timeout=8000)
        return True
    except Exception:
        pass
    if page is not None:
        if dismiss_cookies(page):          # most private option first
            try:
                el.click(timeout=4000)
                return True
            except Exception:
                pass
        for t in ("Got it", "OK", "Close", "Dismiss"):   # non-consent overlays only; never "Accept all"
            try:
                b = page.get_by_role("button", name=re.compile(rf"^\s*{t}\s*$", re.I))
                if b.count() and b.first.is_visible():
                    b.first.click(timeout=3000)
                    break
            except Exception:
                continue
        try:
            el.click(timeout=4000)
            return True
        except Exception:
            pass
    try:
        el.evaluate("e => e.click()")
        return True
    except Exception:
        return False


class ApplyAgent(Agent):
    name = "apply"

    def work(self, job_ids=None, interactive=None):
        a = self.cfg["apply"]
        modes = a.get("portal_modes", {})
        # waits for you only when you clicked Auto-apply / Finish now with a visible browser — never in tests or schedules
        self.interactive = (bool(job_ids) and not a.get("headless", False)) if interactive is None else interactive
        if job_ids:  # explicit approvals from the UI always run
            jobs = [db.decode(db.one("SELECT * FROM jobs WHERE id=?", (i,))) for i in job_ids]
        else:
            cands = [db.decode(r) for r in db.rows(
                "SELECT * FROM jobs WHERE status IN ('new','shortlisted') AND score>=? ORDER BY score DESC",
                (a["auto_min_score"],))]
            jobs, queued = [], 0
            for j in cands:
                ok, why = scoring.eligible(j, self.cfg)
                db.exec_("UPDATE jobs SET notes=? WHERE id=?", (f"auto-apply: {'yes' if ok else 'no'} — {why}", j["id"]))
                if not ok:
                    continue
                m = modes.get("ats" if j["source"].startswith("ats:") else j["source"], a["mode"])
                if m == "auto":
                    jobs.append(j)
                elif m == "review" and j["status"] == "new":
                    db.exec_("UPDATE jobs SET status='queued' WHERE id=?", (j["id"],))
                    queued += 1
            self.log(f"{len(jobs)} to auto-apply, {queued} queued for review")
            if not jobs:
                return f"queued {queued} for review"
        today = datetime.now().date().isoformat()
        results = {}
        fresh = []
        for j in jobs:
            if not j:
                continue
            if not job_ids:
                dup = db.one("SELECT a.result, a.portal FROM applications a JOIN jobs j2 ON j2.id=a.job_id "
                             "WHERE j2.id!=? AND lower(trim(j2.company))=lower(trim(?)) AND lower(trim(j2.title))=lower(trim(?)) "
                             "AND a.result IN ('applied','needs_manual') AND a.applied_at > datetime('now','-30 days')",
                             (j["id"], j.get("company") or "", j.get("title") or ""))
                if dup and (j.get("company") or "").strip():
                    self.log(f"{j['company']} — {j['title']}: same role already {dup['result']} via {dup['portal']}, skipped")
                    db.exec_("UPDATE jobs SET status='closed' WHERE id=?", (j["id"],)) if dup["result"] == "applied" else None
                    continue
            if j.get("status") in ("applied", "closed"):
                self.log(f"{j['company']} — {j['title']}: {j['status']}, skipped")
                continue
            j["_portal"] = j["source"] if j["source"] in PORTALS else "ats"   # web / ats:* -> company-site flow
            fresh.append(j)
        for portal in {j["_portal"] for j in fresh}:
            group = [j for j in fresh if j["_portal"] == portal]
            if portal == "ats":
                self._apply_ats(group, a, results)
                continue
            if portal not in a["portals_enabled"]:
                for j in group:
                    self._record(j, portal, "needs_manual", f"{portal} is switched off in Portals")
                continue
            used = db.one("SELECT COUNT(*) n FROM applications WHERE portal=? AND applied_at LIKE ? AND mode='submitted'",
                          (portal, today + "%"))["n"]
            budget = a.get("portal_caps", {}).get(portal, a["daily_cap_per_portal"]) - used
            batch = group[:max(0, budget)]
            if not batch:
                continue
            pending = list(batch)
            for _attempt in range(3):          # a closed browser window restarts the browser, not the run
                if not pending:
                    break
                try:
                    with portal_context(portal, headless=a["headless"]) as ctx:
                        page = ctx.new_page()
                        while pending:   # sign-in happens only if a posting actually asks for it
                            j = pending[0]
                            if page.is_closed():
                                page = ctx.new_page()
                            results[j["id"]] = self._apply_one(page, portal, j, ctx=ctx)
                            pending.pop(0)
                            time.sleep(random.uniform(a["min_delay_s"], a["max_delay_s"]))
                except Exception as e:
                    self.log(f"{portal}: browser closed or crashed ({str(e)[:120]}) — restarting it")
                    if pending and pending[0]["id"] not in results:
                        results[pending[0]["id"]] = self._record(pending[0], portal, "failed", "Browser closed during this job — will retry next run")
                        pending.pop(0)
        return json.dumps(results)[:500] or "nothing to apply"

    def _bank(self, label):
        """Your approved answer for this question (exact or similar wording), with {company}/{title} filled in."""
        from . import qbank
        try:
            a, _, _ = qbank.lookup(label, getattr(self, "_job", None))
        except Exception:
            return None
        if a and a.startswith("⟨auto⟩"):        # you approved the rule: work it out for this job
            key = {"how_heard": "how_heard", "worked_here": "worked_here_before",
                   "sponsorship": "requires_sponsorship_abroad"}.get(qbank.qtype(label))
            if not key:
                return None
            self._q = label
            v = self._answer_for(key, self.cfg["answers"].get(key))
            return (self._candidates(key, v) or [v])[0] if key == "how_heard" else v
        return a

    def _seen(self, label, kind, options=None, required=False, answered=False):
        if label:
            self._fields.append({"label": label, "kind": kind, "options": options or [], "required": required,
                                 "answered": answered})

    def _hold_for_answers(self, page, job, portal, summary):
        """Unattended run, only answers missing: park the job; it re-queues itself when you approve them."""
        from . import qbank
        need = list(dict.fromkeys(self._need)) or [summary]
        qbank.record(job["id"], self._fields)
        qbank.hold(job["id"], need)
        qbank.propose_all(self.cfg)
        shot = self._shot(page, job)
        db.exec_("INSERT INTO applications (job_id, portal, applied_at, mode, result, detail, screenshot) VALUES (?,?,?,?,?,?,?)",
                 (job["id"], portal, db.now(), "waiting_answers", "waiting_answers",
                  f"Waiting for {len(need)} answer(s) in the Answer bank: " + " | ".join(n[:90] for n in need[:4])
                  + (" …" if len(need) > 4 else ""), shot))
        self.log(f"{job['company']} — {job['title']}: waiting for {len(need)} answer(s)")
        return "waiting_answers"

    def _account_portal(self, page, job, portal, host, clicked=False):
        """Workday / iCIMS / SuccessFactors / Taleo need an account per company, which JobGrab never creates.
        Unattended: record it with a short link. When you clicked Finish now / Auto-apply: press Apply for you and
        keep the window open so you sign in (or create the account) and submit; JobGrab records the confirmation."""
        ats = next((n for k, n in (("myworkday", "Workday"), ("icims", "iCIMS"), ("successfactors", "SuccessFactors"),
                                   ("taleo", "Taleo"), ("oraclecloud", "Oracle"), ("amazon.jobs", "Amazon")) if k in host),
                   host)
        if getattr(self, "interactive", False):
            if not clicked:
                for t in APPLY_WORDS:
                    loc = page.get_by_role("button", name=re.compile(rf"^\s*{re.escape(t)}\b", re.I))
                    if not loc.count():
                        loc = page.get_by_role("link", name=re.compile(rf"^\s*{re.escape(t)}\b", re.I))
                    if loc.count() and loc.first.is_visible():
                        safe_click(loc.first.element_handle(), page)
                        settle(page, 10)
                        break
            return self._handoff(page, job, portal,
                                 f"{ats} needs your own account for this company — sign in or create it here, then submit")
        return self._record(job, portal, "needs_manual",
                            f"{ats} portal — needs your own account for this company, which JobGrab doesn't create. "
                            f"Click Finish now: JobGrab opens it and presses Apply, you sign in and submit — "
                            f"or open: {short_link(page.url, job)}", shot=self._shot(page, job))

    def _login_and_retry(self, page, portal, job, spec, ctx):
        sess = ensure_session(ctx, portal)
        if sess in ("ok", "logged_in"):
            return self._apply_one(page, portal, job, spec=spec, ctx=ctx, _retry=True)
        hint = {"no_credentials": "add your login", "challenge": "click Finish login once",
                "failed": "click Test login and check the saved password"}.get(sess, "check Portals")
        return self._record(job, portal, "needs_manual", f"Sign-in needed on {portal}: {hint} (Portals & agents)")

    HEARD_FALLBACK = ("Company website", "Company Website/Career Site", "Career site", "Careers website", "Careers page",
                      "Company career site", "Website", "Job board", "Job Board/Website", "Online job board", "Internet",
                      "Online", "Other")
    PORTAL_NAMES = {"indeed": "Indeed", "linkedin": "LinkedIn", "naukri": "Naukri", "foundit": "Foundit",
                    "instahyre": "Instahyre", "cutshort": "Cutshort", "hirist": "Hirist", "wellfound": "Wellfound",
                    "shine": "Shine", "iimjobs": "iimjobs", "hiringhood": "Hiringhood"}

    def _answer_for(self, key, val):
        """Answers that depend on the job rather than on a fixed setting."""
        job = getattr(self, "_job", None) or {}
        if key == "requires_sponsorship_abroad":
            city = job.get("city") or scoring.canonical_city(job.get("location"))
            return "No" if city in ("Hyderabad", "Bengaluru", "Chennai", "Pune", "Remote India", "Other India") else val
        if key == "career_start_year":
            q = getattr(self, "_q", "") or ""
            yrs = self.cfg["answers"].get("relevant_experience_years") if re.search(
                r"devops|ci/?cd|build|release|platform|sre|reliability|cloud|infra", q, re.I) else None
            yrs = yrs or self.cfg["answers"].get("total_experience_years")
            try:
                return str(datetime.now().year - int(float(yrs)))
            except (TypeError, ValueError):
                return val
        if key == "located_in":
            q = getattr(self, "_q", "") or ""
            m = re.search(r"\b(?:in|at|near|around)\s+(.+?)\s*\??\s*\*?\s*$", q, re.I)
            here = (self.cfg["answers"].get("current_location") or "").lower()
            if not m or not here:
                return val
            places = [w.strip().lower() for w in re.split(r"[,/]| or ", m.group(1)) if w.strip()]
            hit = any(p and (p in here or p.split()[0] in here) for p in places)
            return "Yes" if hit else "No"
        if key == "worked_here_before":
            company = re.sub(r"\b(inc|ltd|llc|pvt|private|limited|technologies|healthcare|corp(oration)?|co)\b\.?", "",
                             job.get("company") or "", flags=re.I).strip(" ,.")
            pr = profile.get() or {}
            if not company or len(company) < 3 or not pr.get("raw_text"):
                return val
            return "Yes" if re.search(rf"\b{re.escape(company)}\b", pr["raw_text"], re.I) else "No"
        return val

    def _candidates(self, key, val):
        """Values to try in order. Only 'how did you hear' has a fallback chain — the true source first."""
        if key != "how_heard":
            return [val]
        job = getattr(self, "_job", None) or {}
        src = (job.get("source") or "").split(":")[0]
        out = [self.PORTAL_NAMES[src]] if src in self.PORTAL_NAMES else []
        out += [v for v in ([val] if val else []) + list(self.HEARD_FALLBACK) if v not in out]
        return out

    def _needs_login(self, page):
        url = page.url.lower()
        if any(k in url for k in ("/login", "/signin", "/sign-in", "/auth", "secure.indeed.com", "checkpoint")):
            return True
        return bool(page.query_selector("input[type=password]")) and bool(re.search(
            r"sign in|log in|login", page.inner_text("body")[:3000], re.I))

    def _company_link(self, page, ctx):
        """Follow an 'Apply on company site' button/link. Returns the company URL or None."""
        loc = page.get_by_role("link", name=EXTERNAL_RE)
        if not loc.count():
            loc = page.get_by_role("button", name=EXTERNAL_RE)
        if not loc.count():
            loc = page.get_by_text(EXTERNAL_RE)
        if not loc.count():
            loc = page.get_by_role("link", name=re.compile(r"company (site|website)", re.I))
        if not loc.count():
            return None
        el = loc.first
        href = el.evaluate("e => (e.closest('a') && e.closest('a').href) || ''")
        if href and not href.startswith("javascript"):
            return href
        try:
            with ctx.expect_page(timeout=15000) as pop:
                el.click()
            newp = pop.value
            newp.wait_for_load_state("domcontentloaded")
            url = newp.url
            newp.close()
            return url
        except Exception:
            try:
                el.click()
                page.wait_for_load_state("domcontentloaded", timeout=15000)
                return page.url
            except Exception:
                return None

    def _apply_external(self, page, job, url, via):
        host = re.sub(r"^https?://", "", url).split("/")[0].lower()
        if ACCOUNT_ATS.search(host):
            return self._record(job, via, "needs_manual",
                                f"Company portal requires creating an account ({host}) — apply here: {url}")
        return self._apply_one(page, "company", dict(job, apply_url=url), spec=GENERIC_SPEC, via=via)

    def _apply_one(self, page, portal, job, spec=None, ctx=None, via=None, _retry=False):
        self._extra_pages = getattr(self, "_extra_pages", [])
        self._job = job
        self._tried = set()
        self._drafted = []
        self._fields, self._need = [], []
        try:
            return self._apply_one_inner(page, portal, job, spec, ctx, via, _retry)
        finally:
            try:                                   # every question seen on this form goes to the question bank
                from . import qbank
                qbank.record(job["id"], self._fields)
            except Exception:
                pass
            for p in self._extra_pages:
                try:
                    p.close()
                except Exception:
                    pass
            self._extra_pages = []

    def _apply_one_inner(self, page, portal, job, spec=None, ctx=None, via=None, _retry=False):
        spec, a = spec or PORTALS[portal], self.cfg["apply"]
        portal = via or portal
        try:
            target = clean_url(job["apply_url"] or job["url"])
            try:
                page.goto(target, timeout=45000, wait_until="domcontentloaded")
            except Exception as e:      # a previous job's late redirect/error page still navigating: settle, retry once
                if "Download is starting" in str(e):
                    return self._record(job, portal, "needs_manual",
                                        f"The job link downloads a file instead of opening a page — open: {target}")
                if not re.search(r"interrupted by another navigation|ERR_ABORTED|chrome-error", str(e)):
                    raise
                page.wait_for_timeout(2000)
                page.goto("about:blank")
                page.goto(target, timeout=45000, wait_until="domcontentloaded")
            human_pause(2, 4)
            dismiss_cookies(page)
            # company careers pages that embed the real form (mongodb.com/…?gh_jid=, databricks.com/…?gh_jid=)
            if not EMBED_ATS.search(page.url):
                try:
                    if "gh_jid=" in page.url:
                        page.wait_for_selector("iframe[src*='greenhouse']", timeout=8000)
                    src = page.evaluate("() => { const f = [...document.querySelectorAll('iframe')].map(x => x.src)"
                                        ".find(u => /greenhouse\\.io|lever\\.co|ashbyhq\\.com|workable\\.com|smartrecruiters\\.com/.test(u));"
                                        " return f || ''; }")
                    if src:
                        page.goto(src, timeout=45000, wait_until="domcontentloaded")
                        human_pause(1.5, 2.5)
                except Exception:
                    pass
            clear = settle(page)
            host = re.sub(r"^https?://", "", page.url).split("/")[0].lower()
            if ACCOUNT_ATS.search(host) and spec is not GENERIC_SPEC:     # job board redirected straight to Workday/iCIMS…
                return self._account_portal(page, job, portal, host)
            if not clear:
                return self._record(job, portal, "needs_manual",
                                    f"Site kept showing a 'confirm you are human' check for 25 s — apply by hand: "
                                    f"{short_link(page.url, job)}", shot=self._shot(page, job))
            if moved_to_homepage(target, page.url):
                return self._record(job, portal, "closed", f"Posting removed (link now opens {page.url})")
            body = page.inner_text("body")[:20000]
            if CLOSED_RE.search(body[:6000]) and not page.query_selector("form input[type=email], form input[type=file]"):
                return self._record(job, portal, "closed", "Posting closed / no longer accepting applications")
            if spec.get("external_markers") and (any(m.lower() in body.lower() for m in spec["external_markers"])
                                                 or EXTERNAL_RE.search(body[:8000])) and ctx:
                url = self._company_link(page, ctx)
                if url:
                    return self._apply_external(page, job, url, portal)
                return self._record(job, portal, "needs_manual", f"Company-site application — open: {job['url']}")
            if ALREADY_RE.search(body):
                return self._record(job, portal, "applied", "Portal shows this was already applied")
            btn = None
            for s in spec["apply"]:
                btn = page.query_selector(s)
                if btn:
                    break
            if not btn:   # any page: find an Apply control by its visible text
                for t in APPLY_WORDS:
                    pat = re.compile(rf"^\s*{re.escape(t)}\b", re.I)
                    loc = page.get_by_role("button", name=pat)
                    if not loc.count():
                        loc = page.get_by_role("link", name=pat)
                    if loc.count() and loc.first.is_visible():
                        btn = loc.first.element_handle()
                        break
            if not btn:   # aria-hidden page behind a consent dialog, or icon-only links: match on raw text
                dismiss_cookies(page)
                for t in APPLY_WORDS:
                    loc = page.locator("a, button, [role=button], input[type=submit]").filter(
                        has_text=re.compile(rf"^\s*{re.escape(t)}\b", re.I))
                    for i in range(min(loc.count(), 6)):
                        if loc.nth(i).is_visible():
                            btn = loc.nth(i).element_handle()
                            break
                    if btn:
                        break
            form_on_page = page.query_selector("form input[type=email], form input[type=file], #application_form, "
                                               "textarea, input[required], input[aria-required=true], "
                                               "select[required], [role=radiogroup], fieldset input[type=radio]")
            if not btn and not form_on_page:
                if ctx and not _retry and PORTAL_HOST_RE.search(page.url) and (self._needs_login(page) or _login_gate(page)):
                    return self._login_and_retry(page, portal, job, spec, ctx)
                if _login_gate(page):
                    return self._record(job, portal, "needs_manual",
                                        f"Sign-in needed on {portal}: the page shows 'Login to apply' — click Finish login once "
                                        f"(Portals & agents)", shot=self._shot(page, job))
                try:
                    html = page.content()[:300000]
                except Exception:
                    html = ""
                if ACCOUNT_ATS_HTML.search(html):
                    return self._record(job, portal, "needs_manual",
                                        f"Company portal (SuccessFactors/Taleo/iCIMS/Workday) requires an account — apply here: {page.url}")
                self._debug(page, job, "apply button not found")
                return self._record(job, portal, "needs_manual", f"Apply button not found — open: {job['url']}",
                                    shot=self._shot(page, job))
            applied_before = _count_applied_state(page)
            if btn:
                n_before = len(ctx.pages) if ctx else 0
                if not safe_click(btn, page):
                    return self._record(job, portal, "needs_manual", "Apply button blocked by an overlay")
                for _ in range(8):           # wait_for_timeout pumps Playwright events; time.sleep would hide new tabs
                    page.wait_for_timeout(500)
                    if ctx and len(ctx.pages) > n_before:
                        break
                if ctx and len(ctx.pages) > n_before:          # application opened in a new tab
                    newp = ctx.pages[-1]
                    try:
                        newp.wait_for_load_state("domcontentloaded", timeout=20000)
                    except Exception:
                        pass
                    newp.bring_to_front()
                    self._extra_pages.append(newp)
                    page = newp
                    human_pause(1.5, 3)
                if not settle(page):
                    return self._record(job, portal, "needs_manual",
                                        f"Site kept showing a 'confirm you are human' check for 25 s — apply by hand: "
                                        f"{short_link(page.url, job)}", shot=self._shot(page, job))
                host = re.sub(r"^https?://", "", page.url).split("/")[0].lower()
                if ACCOUNT_ATS.search(host):
                    return self._account_portal(page, job, portal, host, clicked=True)
                company_site = not PORTAL_HOST_RE.search(host)
                if (spec is GENERIC_SPEC or company_site) and page.query_selector("input[type=password]") and re.search(
                        r"create (an |your )?account|register|sign up|new user|candidate (login|account)"
                        + (r"|sign in|log in|login" if company_site else ""),
                        page.inner_text("body")[:6000], re.I):
                    return self._record(job, portal, "needs_manual",
                                        f"Company portal requires creating an account — apply here: {short_link(page.url, job)}")
                if ctx and not _retry and self._needs_login(page):
                    return self._login_and_retry(page, portal, job, spec, ctx)
                if ctx and spec.get("external_markers") and EXTERNAL_RE.search(page.inner_text("body")[:5000]):
                    url = self._company_link(page, ctx)
                    if url:
                        return self._apply_external(page, job, url, portal)
            last_sig, stuck = None, 0
            for _ in range(25):
                dismiss_cookies(page)  # multi-step forms (LinkedIn Easy Apply, Indeed Smart Apply ~6-12 steps)
                unknown = self._fill_form(page)
                if unknown:
                    if not getattr(self, "interactive", False) and self._need:
                        return self._hold_for_answers(page, job, portal, unknown)
                    return self._handoff(page, job, portal, f"Needs your answer: {unknown[:120]}")
                sig = page.url + "|" + (page.inner_text("body")[:600] if page.query_selector("body") else "")
                stuck = stuck + 1 if sig == last_sig else 0
                last_sig = sig
                if stuck >= 2:
                    err = ERROR_RE.search(page.inner_text("body")[:15000] or "")
                    self._debug(page, job, "stuck on a step")
                    if ctx and not _retry and (self._needs_login(page) or _login_gate(page)):
                        return self._login_and_retry(page, portal, job, spec, ctx)
                    return self._handoff(page, job, portal, "Stuck on a step" + (f": '{err.group(0)}'" if err else ""))
                nxt = None
                for label in SUBMIT_WORDS + NEXT_WORDS:
                    loc = page.get_by_role("button", name=re.compile(rf"^\s*{re.escape(label)}\b", re.I))
                    if loc.count() and loc.first.is_visible():
                        nxt = loc.first.element_handle()
                        break
                if not nxt:
                    break
                label = nxt.inner_text().strip()
                is_submit = any(label.lower().startswith(w.lower()) for w in SUBMIT_WORDS)
                if self._blocking_captcha(page):
                    return self._handoff(page, job, portal, "Captcha on the form")
                if is_submit:
                    if self._drafted and a.get("ai_answers", "draft") == "draft":
                        return self._handoff(page, job, portal, f"Review {len(self._drafted)} drafted answer(s) from your resume")
                    shot = self._shot(page, job)
                    if a["dry_run"]:
                        return self._record(job, portal, "dry_run", "Reached final submit (dry run — not sent)", shot=shot)
                    before = page.url
                    safe_click(nxt, page)
                    for _ in range(10):
                        human_pause(1, 1.5)
                        if confirmed(page, before):
                            return self._record(job, portal, "applied", "Submitted — confirmation page seen",
                                                shot=self._shot(page, job), submitted=True)
                    err = ERROR_RE.search(page.inner_text("body")[:15000] or "")
                    reason = f"Submit clicked but the form reported: '{err.group(0)}'" if err else "Submit clicked but no confirmation appeared"
                    return self._handoff(page, job, portal, reason)
                safe_click(nxt, page)
                human_pause(1.5, 3)
            shot = self._shot(page, job)
            if a["dry_run"]:
                if self._needs_login(page) or not page.query_selector("button, input[type=submit]"):
                    self._debug(page, job, "dry run ended without a form")
                    return self._record(job, portal, "needs_manual", "Dry run ended without reaching a form", shot=shot)
                return self._record(job, portal, "dry_run", "One-click apply reached (dry run)", shot=shot)
            if confirmed(page):
                return self._record(job, portal, "applied", "One-click apply — confirmation seen", shot=shot, submitted=True)
            for _ in range(4):        # Shine / Naukri: the Apply button turns into "Applied"
                if _count_applied_state(page) > applied_before:
                    return self._record(job, portal, "applied", "One-click apply — button now shows 'Applied'",
                                        shot=self._shot(page, job), submitted=True)
                page.wait_for_timeout(1000)
            if ctx and not _retry and (self._needs_login(page) or _login_gate(page)):
                return self._login_and_retry(page, portal, job, spec, ctx)
            self._debug(page, job, "no confirmation after apply")
            return self._handoff(page, job, portal, "No confirmation after Apply")
        except Exception as e:
            msg = str(e)
            if "has been closed" in msg or "Target closed" in msg:
                return self._record(job, portal, "failed", "Browser tab was closed during this job — will retry next run")
            try:
                self._debug(page, job, f"error: {e}")
            except Exception:
                pass
            return self._record(job, portal, "failed", msg[:300])

    def _fill_form(self, page):
        """Fill every empty field we have an answer for (required or not), attach the resume to any
        resume/CV upload (visible or hidden behind an "Attach" button). Returns the label of the first
        REQUIRED field it can't answer — the agent then stops instead of guessing."""
        from .profile import resume_file
        ans = dict(self.cfg["answers"])
        if not ans.get("full_name"):
            ans["full_name"] = f"{ans.get('first_name','')} {ans.get('last_name','')}".strip()
        label_js = ("e => { const by = (e.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean)"
                    ".map(id => document.getElementById(id)).filter(Boolean).map(x => x.innerText).join(' ');"
                    " let near = ''; let c = e.parentElement; for (let k = 0; k < 4 && c && !near; k++, c = c.parentElement) {"
                    "   const lb = c.querySelector('label, legend'); if (lb && !lb.contains(e)) near = lb.innerText; }"
                    " let block = ''; if (!near) { let c2 = e.parentElement; for (let k = 0; k < 4 && c2 && !block; k++, c2 = c2.parentElement) {"
                    "   let p = c2.previousElementSibling; while (p && !block) { const t = (p.innerText || '').trim();"
                    "     if (t.length > 8 && !/characters? left/i.test(t)) block = t; p = p.previousElementSibling; } } }"
                    " const ph = e.getAttribute('placeholder') || ''; const generic = /^(enter|type) (your )?answer/i.test(ph);"
                    " let l = (e.labels && e.labels[0] && e.labels[0].innerText) || e.getAttribute('aria-label') || by || near"
                    " || block || (generic ? '' : ph) || '';"
                    # 'Mandatory Question A' / 'Question 3' carry no question: read the real text next to it
                    " const bare = t => /^[\\s*]*((mandatory|optional|required)\\s+)?(question|q)\\s*[\\w\\d]{0,3}[\\s*:.)-]*$/i.test(t.trim()) || t.trim().length < 4;"
                    " if (bare(l)) { const ds = (e.getAttribute('aria-describedby') || '').split(/\\s+/).filter(Boolean)"
                    "   .map(id => document.getElementById(id)).filter(Boolean).map(x => x.innerText).join(' ').trim();"
                    "   let extra = ds; const lab = (e.labels && e.labels[0]) || null;"
                    "   let sib = lab ? lab.nextElementSibling : null; while (!extra && sib && !sib.contains(e)) {"
                    "     const t = (sib.innerText || '').trim(); if (t.length > 8) extra = t; sib = sib.nextElementSibling; }"
                    "   let c3 = e.parentElement; for (let k = 0; k < 5 && c3 && !extra; k++, c3 = c3.parentElement) {"
                    "     if (c3.querySelectorAll('input:not([type=hidden]), textarea, select').length > 1) break;"
                    "     const t = (c3.innerText || '').replace(l, '').replace(/characters? left.*/i, '').trim();"
                    "     if (t.length > 15 && t.length < 600) extra = t; }"
                    "   if (extra) l = (l + ': ' + extra); }"
                    " return l.replace(/\\s+/g,' ').trim().slice(0, 400); }")
        req_js = ("e => e.required || e.getAttribute('aria-required') === 'true' || "
                  "!!(e.labels && e.labels[0] && /\\*/.test(e.labels[0].innerText))")

        # 1) resume uploads, including hidden <input type=file> behind "Attach" buttons
        for inp in page.query_selector_all("input[type=file]"):
            try:
                if inp.evaluate("e => e.files && e.files.length"):
                    continue
                label = (inp.evaluate(label_js) + " " + (inp.get_attribute("id") or "") + " " +
                         (inp.get_attribute("name") or "")).lower()
                if re.search(r"cover", label):
                    if inp.evaluate(req_js):
                        missing.append("cover letter (required)")
                    continue
                if re.search(r"resume|cv|curriculum", label) or len(page.query_selector_all("input[type=file]")) == 1:
                    rf = resume_file()
                    if not rf:
                        missing.append("resume upload (load your resume first)")
                        continue
                    inp.set_input_files(str(rf))
                    human_pause(1.5, 3)  # let the portal upload/parse it
            except Exception:
                continue

        # 2) text / email / tel / select / textarea
        combos, missing = [], []
        fields = page.query_selector_all("input:not([type=hidden]):not([type=file]):not([type=checkbox]):not([type=radio])"
                                         ":not([type=submit]):not([type=button]), select, textarea")
        for inp in fields:
            try:
                if not inp.is_visible() or not inp.is_enabled():
                    continue
                if inp.evaluate("e => e.getAttribute('aria-hidden') === 'true' || e.tabIndex === -1 && e.getAttribute('role') !== 'combobox'"
                                " || (e.offsetWidth < 4 && e.offsetHeight < 4) || getComputedStyle(e).opacity === '0' && e.type !== 'file'"):
                    continue   # hidden helper inputs that dropdown libraries add, not real questions
                cur = (inp.input_value() or "").strip()
                if cur and inp.evaluate("e => e.tagName") == "SELECT" and inp.evaluate(
                        "e => { const o = e.options[e.selectedIndex]; const t = ((o && o.text) || '').trim();"
                        " return !o || o.disabled || /^(-+|please (select|choose)|select( one| an option)?|choose( one)?)\\W*$/i.test(t); }"):
                    cur = ""          # 'Please Select' placeholder is not an answer
                if cur:
                    continue
                if (inp.get_attribute("role") or "").lower() == "combobox" and inp.evaluate(
                        "e => { const c = e.closest('[class*=container],[class*=select],[class*=Select]');"
                        " return !!(c && c.querySelector('[class*=single-value],[class*=singleValue],[class*=multi-value]')); }"):
                    continue   # react-select keeps the chosen value outside the <input>
                ident = inp.evaluate("e => e.id || e.name || ''") + "|" + page.url
                if ident in self._tried:
                    continue
                label = inp.evaluate(label_js)
                required = inp.evaluate(req_js)
                tag = inp.evaluate("e => e.tagName")
                role = (inp.get_attribute("role") or "").lower()
                key = next((k for rx, k in SCREENING if re.search(rx, label, re.I)), None)
                learned = learned_answers().get(_norm_label(label)) or self._bank(label)
                kind = "textarea" if tag == "TEXTAREA" else "select" if tag == "SELECT" else \
                    "combobox" if role == "combobox" else "text"
                self._seen(label, kind, [o.strip() for o in inp.evaluate("e => e.options ? [...e.options].map(o => o.text) : []")]
                           if tag == "SELECT" else [], required, bool(key or learned))
                if tag == "TEXTAREA" and key not in ("full_name", "linkedin", "career_start_year", "located_in",
                                                     "total_experience_years", "relevant_experience_years",
                                                     "notice_period_days", "current_location", "willing_to_relocate",
                                                     "worked_here_before") and not learned:
                    mode = self.cfg["apply"].get("ai_answers", "draft")
                    if mode == "off" or not label:
                        if required:
                            missing.append(label or "free-text question")
                            self._need.append(label or "free-text question")
                        continue
                    from .answerer import draft
                    limit = inp.evaluate("e => e.maxLength > 0 ? e.maxLength : 0") or 500
                    text, src = draft(label, getattr(self, "_job", None), limit)
                    if not text:
                        if required:
                            missing.append(f"{label[:100]} ({src})")
                            self._need.append(label)
                        continue
                    if self.cfg["apply"].get("require_approved_answers", True) and not getattr(self, "interactive", False):
                        if required:            # drafted, not yet approved by you: propose it, hold the job
                            missing.append(f"{label[:100]} (draft waiting for your approval)")
                            self._need.append(label)
                        continue
                    inp.fill(text)
                    self._drafted.append((label, text, src))
                    continue
                self._q = label
                val = self._answer_for(key, (ans.get(key) if key else None) or learned)
                if not val and not key and tag == "SELECT":
                    from .answerer import yes_no_experience
                    val = yes_no_experience(label)
                self._tried.add(ident)
                if not val:
                    if required:
                        missing.append(label or "unlabelled field")
                        if label:
                            self._need.append(label)
                    continue
                if key == "notice_period_days" and str(val) == "0" and (inp.get_attribute("type") or "text") != "number":
                    val = "Immediate joiner (0 days)"
                if key == "phone":
                    has_cc = inp.evaluate("e => { let c = e.parentElement; for (let k = 0; k < 4 && c; k++, c = c.parentElement) {"
                                          " if (c.querySelector('[role=combobox], select, .iti__flag-container, [class*=country]') ) return true; } return false; }")
                    digits = re.sub(r"\D", "", str(val))
                    if has_cc and digits.startswith("91") and len(digits) == 12:
                        val = digits[2:]          # country picker supplies +91
                if tag == "SELECT":
                    opts = [o.strip() for o in inp.evaluate("e => [...e.options].map(o => o.text)")]
                    pick = next((p for p in (_pick_option(opts, str(c)) for c in self._candidates(key, val)) if p), None)
                    if pick:
                        inp.select_option(label=pick)
                    elif required:
                        missing.append(f"{label} (no single option matches '{val}')")
                        self._need.append(label)
                elif role == "combobox" or key == "current_location":   # dropdowns / city autocomplete: last
                    combos.append((inp, str(val), required, label, key))
                else:
                    inp.fill(str(val))
            except Exception:
                continue
        # 2b) radio groups
        groups = page.evaluate("""() => { const g = {};
            document.querySelectorAll('input[type=radio]').forEach(r => {
              if (!r.name || r.offsetParent === null) return;
              const fs = r.closest('fieldset'); const lg = fs && fs.querySelector('legend');
              const q = (lg && lg.innerText) || (r.closest('[role=radiogroup]') && r.closest('[role=radiogroup]').getAttribute('aria-label')) || '';
              const lab = (r.labels && r.labels[0] && r.labels[0].innerText) || r.value;
              g[r.name] = g[r.name] || {q: q.trim(), opts: [], checked: false, req: r.required || /\\*/.test(q)};
              g[r.name].opts.push(lab.trim()); if (r.checked) g[r.name].checked = true; });
            return g; }""")
        for name, g in (groups or {}).items():
            if g["checked"] or not g["q"]:
                continue
            key = next((k for rx, k in SCREENING if re.search(rx, g["q"], re.I)), None)
            self._q = g["q"]
            val = self._answer_for(key, (ans.get(key) if key else None) or learned_answers().get(_norm_label(g["q"]))
                                   or self._bank(g["q"]))
            self._seen(g["q"], "radio", g["opts"], True, bool(val))
            if not val and not key:
                from .answerer import yes_no_experience
                val = yes_no_experience(g["q"])
            pick = next((p for p in (_pick_option(g["opts"], str(c)) for c in self._candidates(key, val)) if p),
                        None) if val else None
            if pick:
                page.evaluate("([n, t]) => { for (const r of document.getElementsByName(n)) {"
                              " const l = (r.labels && r.labels[0] && r.labels[0].innerText.trim()) || r.value;"
                              " if (l === t) { r.click(); return; } } }", [name, pick])
            elif g["req"]:
                missing.append(g["q"][:120])
                self._need.append(g["q"])

        # 2c) single checkboxes ("I certify…", "I agree to the privacy policy"): ticked only with your approved answer
        boxes = page.evaluate("""() => { const out = []; const seen = {};
            document.querySelectorAll('input[type=checkbox]').forEach((c, i) => {
              if (c.offsetParent === null && !c.closest('label')) return;
              if (c.name) { seen[c.name] = (seen[c.name] || 0) + 1; }
              let t = (c.labels && c.labels[0] && c.labels[0].innerText) || c.getAttribute('aria-label') || '';
              if (!t) { let p = c.parentElement; for (let k = 0; k < 3 && p && !t; k++, p = p.parentElement) t = (p.innerText || '').trim(); }
              const req = c.required || c.getAttribute('aria-required') === 'true' || /\\*\\s*$/.test(t.trim());
              out.push({i, name: c.name || '', q: t.replace(/\\s+/g, ' ').trim().slice(0, 300), req, checked: c.checked});
            });
            return out.map(o => ({...o, group: o.name && seen[o.name] > 1})); }""")
        for b in boxes:
            if b["checked"] or b["group"] or not b["q"]:
                continue
            consentish = re.search(r"agree|consent|certify|acknowledge|confirm|accept|privacy|terms|true and (correct|accurate)",
                                   b["q"], re.I)
            if not (b["req"] or consentish):
                continue                                   # optional extras (newsletters…) stay unticked
            if re.search(r"newsletter|marketing|promotion|job alerts?|updates about|talent (community|network)", b["q"], re.I) \
                    and not b["req"]:
                continue
            val = learned_answers().get(_norm_label(b["q"])) or self._bank(b["q"])
            self._seen(b["q"], "checkbox", ["Yes", "No"], b["req"], bool(val))
            if val and re.match(r"\s*(yes|true|i agree|agree|i accept|accept|i confirm|confirm|i acknowledge|checked|✓)", str(val), re.I):
                try:
                    el = page.query_selector_all("input[type=checkbox]")[b["i"]]
                    try:
                        el.check(timeout=3000)
                    except Exception:
                        el.evaluate("e => { e.click(); }")
                except Exception:
                    pass
            elif b["req"]:
                missing.append(b["q"][:120])
                self._need.append(b["q"])
        # 3) comboboxes: type, then pick from the list only if a list actually opened (never a bare Enter,
        #    which would submit the whole form early)
        for inp, val, required, label, ckey in combos:
            try:
                queries = self._candidates(ckey, val)
                if ckey == "current_location" and "," in val:
                    queries.append(val.split(",")[0].strip())       # "Hyderabad" if the full text finds nothing
                picked = False
                for qtext in queries:
                    inp.click()
                    inp.fill("")
                    inp.type(qtext, delay=60)
                    deadline = time.time() + (10 if ckey == "current_location" else 4)  # city lookups go online
                    prev, stable = None, 0
                    opts, texts = [], []
                    while time.time() < deadline:      # wait until the suggestion list stops changing
                        opts = [o for o in page.query_selector_all("[role=option], [class*=option], .pac-item")
                                if o.is_visible() and (o.inner_text() or "").strip()]
                        texts = [(o.inner_text() or "").strip() for o in opts]
                        ready = texts and not all(re.search(r"loading|searching", t, re.I) for t in texts)
                        stable = stable + 1 if ready and texts == prev else 0
                        prev = texts
                        if stable >= 3:          # unchanged for ~1.5 s: lookups finished
                            break
                        time.sleep(0.5)
                    for _attempt in range(4):
                        pick = _pick_option(texts, qtext if ckey == "how_heard" else val)
                        if not pick:
                            break
                        try:
                            opts[texts.index(pick)].click()
                        except Exception:
                            pass
                        human_pause(0.4, 0.8)
                        done = inp.evaluate("([e, pick]) => { const c = e.closest('[class*=container],[class*=select],[class*=Select]');"
                                            " const sv = c && c.querySelector('[class*=single-value],[class*=singleValue]');"
                                            " if (sv && sv.innerText.trim()) return true;"
                                            " const v = (e.value || '').trim().toLowerCase();"
                                            " const open = [...document.querySelectorAll('[role=option]')].some(o => o.offsetParent !== null);"
                                            " return v.length > 0 && (!open || pick.toLowerCase().includes(v) || v.includes(pick.toLowerCase().split(',')[0])); }",
                                            [inp, pick])
                        if done:
                            picked = True
                            break
                        time.sleep(1.2)             # list re-rendered under us: re-read and try again
                        opts = [o for o in page.query_selector_all("[role=option], [class*=option], .pac-item") if o.is_visible()]
                        texts = [(o.inner_text() or "").strip() for o in opts]
                    if picked:
                        break
                if not picked:                                  # ambiguous or no match: never guess
                    inp.press("Escape")
                    inp.fill("")
                    if required:
                        missing.append(f"{label} (no single option matches '{val}')")
                        self._need.append(label)
            except Exception:
                continue
        if missing:
            return missing[0] + (f" (+{len(missing) - 1} more)" if len(missing) > 1 else "")
        return None

    def _debug(self, page, job, reason):
        """Save page HTML + an inventory of every form field (used by --test-all)."""
        d = getattr(self, "debug_dir", None)
        if not d:
            d = config.DATA / "debug" / "apply"
            try:
                old_files = sorted(d.glob("*"), key=lambda f: f.stat().st_mtime) if d.exists() else []
                for f in old_files[:-400]:
                    f.unlink()
            except Exception:
                pass
        try:
            d.mkdir(parents=True, exist_ok=True)
            base = job["id"].replace(":", "_")
            (d / f"{base}.html").write_text(page.content()[:2_000_000], encoding="utf-8")
            inv = page.evaluate("""() => [...document.querySelectorAll('input,select,textarea,[role=combobox],[role=radiogroup]')].map(e => ({
                tag: e.tagName, type: e.type || '', role: e.getAttribute('role') || '', id: e.id, name: e.name || '',
                label: ((e.labels && e.labels[0] && e.labels[0].innerText) || e.getAttribute('aria-label') ||
                        e.getAttribute('aria-labelledby') || e.getAttribute('placeholder') || '').slice(0, 200),
                required: !!(e.required || e.getAttribute('aria-required') === 'true'),
                visible: !!(e.offsetWidth || e.offsetHeight), filled: !!(e.value || (e.files && e.files.length)) }))""")
            (d / f"{base}.json").write_text(json.dumps({"reason": reason, "url": page.url, "fields": inv}, indent=1),
                                            encoding="utf-8")
        except Exception:
            pass

    def _handoff(self, page, job, portal, reason):
        """Interactive runs (you clicked Auto-apply / Approve, browser visible): keep the window open,
        highlight what's missing, wait for you to submit, then record it — and learn your answers.
        Unattended runs: record needs_manual with the reason and a screenshot."""
        shot = self._shot(page, job)
        self._debug(page, job, reason)
        if not getattr(self, "interactive", False):
            return self._record(job, portal, "needs_manual", f"{reason} — open: {job['url']}", shot=shot)
        self.log(f"{job['company']}: waiting for you — {reason}")
        js_mark = """(msg) => {
          if (!document.getElementById('jg-banner')) {
            const b = document.createElement('div'); b.id = 'jg-banner';
            b.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;background:#f5a524;color:#111;font:600 15px system-ui;padding:10px 16px;box-shadow:0 2px 12px #0006';
            b.textContent = 'JobGrab: ' + msg + ' — fill the red-outlined fields, then click Submit. JobGrab records it when the confirmation appears.';
            document.body.appendChild(b);
          }
          const req = e => e.required || e.getAttribute('aria-required') === 'true' || (e.labels && e.labels[0] && /\\*/.test(e.labels[0].innerText));
          let first = null;
          document.querySelectorAll('input:not([type=hidden]),select,textarea').forEach(e => {
            const empty = e.type === 'file' ? !(e.files && e.files.length) : !(e.value || '').trim();
            if (req(e) && empty) { (e.closest('div') || e).style.outline = '3px solid #f85149'; first = first || e; }
          });
          if (first) first.scrollIntoView({block: 'center'});
        }"""
        collect = ("const out = {}; document.querySelectorAll('input:not([type=hidden]):not([type=file]):not([type=password]),select,textarea')"
                   ".forEach(e => { let l = (e.labels && e.labels[0] && e.labels[0].innerText) || e.getAttribute('aria-label') || '';"
                   " let v = e.tagName === 'SELECT' ? (e.selectedOptions[0] && e.selectedOptions[0].text) : e.value;"
                   " if (e.getAttribute('role') === 'combobox') { const c = e.closest('[class*=container],[class*=select]');"
                   "   const sv = c && c.querySelector('[class*=single-value],[class*=singleValue]'); v = sv ? sv.innerText : v; }"
                   " if (l && v) out[l.trim()] = String(v).trim(); });")
        label_js = "() => { " + collect + " return out; }"
        hook_js = ("() => { if (window.__jgHooked) return; window.__jgHooked = 1;"
                   " const snap = () => { try { " + collect + " window.__jgSnap && window.__jgSnap(out); } catch (e) {} };"
                   " document.addEventListener('submit', snap, true);"
                   " document.addEventListener('click', ev => { const b = ev.target.closest('button,input[type=submit]');"
                   "   if (b) snap(); }, true); }")
        holder = {}
        try:
            page.expose_binding("__jgSnap", lambda source, data: holder.update(data or {}))
        except Exception:
            pass
        try:
            page.evaluate(js_mark, reason)
            page.evaluate(hook_js)
        except Exception:
            pass
        snap, start, url0 = holder, time.time(), page.url
        while time.time() - start < 900:
            try:
                if page.is_closed():
                    break
                if confirmed(page, url0):
                    learn(snap, set(_norm_label(k) for k in self.cfg["answers"]))
                    return self._record(job, portal, "applied", "Submitted with your help — confirmation seen",
                                        shot=self._shot(page, job), submitted=True)
                cur = page.evaluate(label_js)
                if cur:
                    snap.update(cur)
                if not page.query_selector("#jg-banner"):   # navigated (multi-step form): re-mark
                    page.evaluate(js_mark, reason)
                    page.evaluate(hook_js)
            except Exception:
                if page.is_closed():
                    break
            time.sleep(1)
        if snap:
            learn(snap, set(_norm_label(k) for k in self.cfg["answers"]))
        return self._record(job, portal, "needs_manual", f"{reason} — not submitted (window closed or timed out)", shot=shot)

    def _blocking_captcha(self, page):
        """True only for an interactive challenge. Greenhouse/Lever's invisible reCAPTCHA badge is not one."""
        for f in page.query_selector_all("iframe[src*='recaptcha'], iframe[src*='hcaptcha'], iframe[title*='challenge' i]"):
            try:
                if not f.is_visible():
                    continue
                in_badge = f.evaluate("e => !!e.closest('.grecaptcha-badge')")
                box = f.bounding_box() or {}
                if in_badge or (box.get("width", 0) < 120 and box.get("height", 0) < 120):
                    continue
                src = f.get_attribute("src") or ""
                if "bframe" in src or "hcaptcha" in src or "anchor" in src and box.get("height", 0) > 50:
                    return True
            except Exception:
                continue
        return False

    def _apply_ats(self, jobs, a, results):
        """Greenhouse / Lever / Ashby application forms (public, no login)."""
        used = db.one("SELECT COUNT(*) n FROM applications WHERE portal='ats' AND applied_at LIKE ? AND mode='submitted'",
                      (datetime.now().date().isoformat() + "%",))["n"]
        batch = jobs[:max(0, a.get("portal_caps", {}).get("ats", a["daily_cap_per_portal"]) - used)]
        if not batch:
            return
        with portal_context("ats", headless=a["headless"]) as ctx:
            page = ctx.new_page()
            for j in batch:
                url = j["apply_url"] or j["url"]
                host = re.sub(r"^https?://", "", url).split("/")[0].lower()
                if ACCOUNT_ATS.search(host):
                    results[j["id"]] = self._record(j, "company", "needs_manual",
                                                    f"Company portal requires creating an account ({host}) — apply here: {url}")
                    continue
                if "lever.co" in url and not url.rstrip("/").endswith("/apply"):
                    url = url.rstrip("/") + "/apply"
                j = dict(j, apply_url=url)
                results[j["id"]] = self._apply_one(page, "ats", j, spec=GENERIC_SPEC, ctx=ctx, _retry=True)
                time.sleep(random.uniform(a["min_delay_s"], a["max_delay_s"]))

    def _shot(self, page, job):
        path = SHOTS_DIR / f"{job['id'].replace(':', '_')}_{int(time.time())}.png"
        try:
            page.screenshot(path=str(path), full_page=False)
            return path.name
        except Exception:
            return None

    def _record(self, job, portal, result, detail, shot=None, submitted=False):
        if getattr(self, "_drafted", None):
            detail += " | Answers written from your resume: " + " || ".join(
                f"Q: {q[:120]} A: {t[:600]}" for q, t, _ in self._drafted)
        status = {"applied": "applied", "dry_run": "queued", "needs_manual": "needs_manual", "failed": "failed",
                  "closed": "closed"}[result]
        db.exec_("UPDATE jobs SET status=? WHERE id=?", (status, job["id"]))
        db.exec_("INSERT INTO applications (job_id, portal, applied_at, mode, result, detail, screenshot, stage) "
                 "VALUES (?,?,?,?,?,?,?,?)",
                 (job["id"], portal, db.now(), "submitted" if submitted else result, result, detail, shot,
                  "applied" if result == "applied" else None))
        self.log(f"{job['company']} — {job['title']}: {result} ({detail})")
        return result


CATEGORIES = [
    ("interview", r"interview|schedule a call|availability for a|next round|technical round|meet the team|calendly"),
    ("assessment", r"assessment|assignment|coding test|hackerrank|codility|take-home|test link"),
    ("offer", r"offer letter|pleased to offer|compensation details|offer of employment"),
    ("rejected", r"unfortunately|not moving forward|regret to inform|other candidates|not been selected|position has been filled"),
    ("recruiter", r"your profile|opportunity|are you open|exploring|reach(ing)? out|recruiter|talent acquisition"),
    ("acknowledged", r"application received|thank you for applying|we have received|successfully applied"),
]
STAGE_FROM = {"interview": "interview", "assessment": "assessment", "offer": "offer", "rejected": "rejected"}


class MailAgent(Agent):
    """Gmail over IMAP with an App Password (Google Account -> Security -> App passwords).
    Only messages that match a company you applied to (or a recruiter reply about a role) are stored."""
    name = "mail"

    @staticmethod
    def accounts():
        """Gmail accounts to read. JOBGRAB_GMAIL_USER/_APP_PASSWORD, plus _2, _3 … for more inboxes
        (e.g. one address on application forms, another on your resume / portal profiles)."""
        out = []
        for sfx in ["", "_2", "_3", "_4"]:
            u, p = os.environ.get(f"JOBGRAB_GMAIL_USER{sfx}"), os.environ.get(f"JOBGRAB_GMAIL_APP_PASSWORD{sfx}")
            if u and p:
                out.append((u.strip(), p.strip().replace(" ", "")))
        # inboxes connected from the Replies inbox page (App Password kept in the vault, never in files)
        from . import vault
        seen = {u.lower() for u, _ in out}
        for addr in mail_addresses():
            if addr.lower() in seen:
                continue
            try:
                c = vault.get(f"gmail:{addr.lower()}")
            except Exception:
                c = None
            if c:
                out.append((c[0], c[1]))
        return out

    @staticmethod
    def test_login(user, app_password):
        """(ok, message). Used before an App Password is saved."""
        try:
            m = imaplib.IMAP4_SSL("imap.gmail.com", timeout=20)
            m.login(user, app_password.replace(" ", ""))
            m.logout()
            return True, "connected"
        except imaplib.IMAP4.error as e:
            msg = str(e)
            if "Application-specific password required" in msg or "web login required" in msg.lower():
                return False, "Google needs an App Password here, not your normal Gmail password"
            return False, (f"Google refused this App Password for {user}. Usual causes: it was created while signed in to a "
                           f"different Google account, it was mistyped, or it was revoked — create a new one at "
                           f"myaccount.google.com/apppasswords while signed in as {user} and paste it straight away")
        except Exception as e:
            return False, f"could not reach Gmail ({e.__class__.__name__}) — check your internet connection"

    _lock = threading.Lock()

    def work(self, days=None):
        if not MailAgent._lock.acquire(blocking=False):
            return "a Gmail check is already running"
        try:
            return self._work(days)
        finally:
            MailAgent._lock.release()

    def _work(self, days=None):
        accts = self.accounts()
        if not accts:
            return "Gmail not configured — connect it on the Replies inbox page"
        start, end = mail_range(self.cfg, days)
        own = {u.lower() for u, _ in accts} | {(self.cfg["answers"].get("email") or "").lower()} - {""}
        apps = db.rows("SELECT a.id aid, j.id jid, j.company, j.title FROM applications a JOIN jobs j ON j.id=a.job_id "
                       "WHERE a.result IN ('applied','dry_run') ORDER BY a.id DESC")
        companies = {}
        for a in apps:
            for tok in _company_tokens(a["company"]):
                companies.setdefault(tok, a)
        total = []
        for user, pw in accts:
            try:
                n = self._read_inbox(user, pw, start, end, own, companies)
                total.append(f"{user}: {n} new")
            except imaplib.IMAP4.error as e:
                self.log(f"{user}: login failed ({e}) — reconnect it on the Replies inbox page")
                total.append(f"{user}: login failed")
        return f"{start:%d %b}–{end:%d %b}: " + ", ".join(total)

    HDR = "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID FROM TO SUBJECT DATE LIST-UNSUBSCRIBE PRECEDENCE)])"

    def _read_inbox(self, user, pw, start, end, own, companies):
        m = imaplib.IMAP4_SSL("imap.gmail.com", timeout=60)
        m.login(user, pw)
        m.select("INBOX", readonly=True)
        crit = f'(SINCE "{_imap_date(start)}" BEFORE "{_imap_date(end + timedelta(days=1))}")'
        _, ids = m.search(None, crit)
        nums = ids[0].split()[-3000:]
        stored = 0
        for i in range(0, len(nums), 200):           # headers in batches: one round trip per 200 messages
            chunk = nums[i:i + 200]
            _, data = m.fetch(b",".join(chunk).decode(), self.HDR)
            for part in data:
                if not isinstance(part, tuple):
                    continue
                num = part[0].split()[0]
                hdr = email.message_from_bytes(part[1])
                mid = (hdr.get("Message-ID") or f"<{user}:{num.decode()}@local>").strip()
                if db.one("SELECT 1 FROM emails WHERE id=?", (mid,)):
                    continue
                sender, subject = _h(hdr.get("From")), _h(hdr.get("Subject"))
                if any(o and o in sender.lower() for o in own):
                    continue
                bulk = bool(hdr.get("List-Unsubscribe")) or (hdr.get("Precedence") or "").lower() in ("bulk", "list")
                verdict = classify_mail(sender, subject, "", bulk, companies, full=False)
                if not verdict["candidate"]:
                    continue
                _, full = m.fetch(num, "(BODY.PEEK[])")
                raw = next((x[1] for x in full if isinstance(x, tuple)), b"")
                msg = email.message_from_bytes(raw, policy=email.policy.default)
                body = _body_text(msg)
                verdict = classify_mail(sender, subject, body, bulk, companies)
                if not verdict["keep"]:
                    continue
                hit, cat = verdict["hit"], verdict["category"]
                snippet = re.sub(r"\s+", " ", body)[:400]
                db.exec_("INSERT OR IGNORE INTO emails (id, job_id, application_id, received_at, sender, subject, snippet, "
                         "category, company_guess, account, to_addr, body, gmail_link) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (mid, hit["jid"] if hit else None, hit["aid"] if hit else None, _date(hdr.get("Date")), sender,
                          subject or "(no subject)", snippet, cat, hit["company"] if hit else "", user,
                          _h(hdr.get("To")), body[:60000], _gmail_link(user, mid)))
                if hit and cat in STAGE_FROM:
                    db.exec_("UPDATE applications SET stage=? WHERE id=?", (STAGE_FROM[cat], hit["aid"]))
                stored += 1
        m.logout()
        return stored


# bulk job alerts / newsletters: never "replies"
ALERT_RE = re.compile(r"jobs? matching|matching (your|job) alert|job alert|jobs? (for|recommended for) you|recommended jobs|"
                      r"new jobs|\d+\+? (new )?jobs|jobs you may|top jobs|similar jobs|people are hiring|newsletter|"
                      r"webinar|weekly digest|daily digest|profile views?|who viewed your profile|apply now to|is hiring", re.I)
INVITE_RE = re.compile(r"invited to apply|invites? you to apply|invitation to apply|recruiter (has )?(viewed|shortlisted)|"
                       r"shortlisted (you|your profile)", re.I)
ROLE_RE = re.compile(r"devops|devsecops|\bsre\b|site reliability|platform|cloud|infrastructure|release|build (and|&) release|"
                     r"ci/?cd|kubernetes|automation|engineering (manager|lead|head)|forward deployed|mlops", re.I)


def classify_mail(sender, subject, body, bulk, companies, full=True):
    """Decides whether an email is a reply about your job search. Headers-only call (body="") pre-filters;
    the full call decides. Returns candidate / keep / hit / category."""
    head = f"{sender} {subject}"
    hit = next((a for tok, a in companies.items() if re.search(rf"\b{re.escape(tok)}\b", head, re.I)), None)
    text = f"{subject}\n{body}"
    cat = next((c for c, rx in CATEGORIES if re.search(rx, text, re.I)), None)
    alert = ALERT_RE.search(subject or "")
    invite = INVITE_RE.search(subject or "") or INVITE_RE.search(body[:2000] if body else "")
    relevant = ROLE_RE.search(text)
    candidate = bool(hit) or (not alert and (cat is not None or invite or (not bulk and relevant)))
    if not full:
        return {"candidate": candidate}
    keep, category = False, cat or "other"
    if hit and cat is None:
        # no reply wording at all: only trust mail from the company's own domain (visaservices.in is not Visa)
        dom = (re.search(r"@([\w.-]+)", sender or "") or [None, ""])[1].lower()
        tok = next((t for t, a in companies.items() if a is hit and re.search(rf"\b{re.escape(t)}\b", head, re.I)), "")
        if not (tok and tok in dom.split(".")) or bulk or alert:
            hit = None
            keep = False
        else:
            keep = True
    elif hit:
        keep = not alert
    elif alert:
        keep = False
    elif invite and relevant:
        keep, category = True, "invite"
    elif cat in ("interview", "assessment", "offer"):
        keep = bool(relevant) or not bulk
    elif cat == "recruiter" and relevant and not bulk:
        keep = True
    return {"candidate": candidate, "keep": keep, "hit": hit, "category": category}


_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _imap_date(d):
    """IMAP wants English month names whatever the Windows language is."""
    return f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"


def mail_range(cfg, days=None):
    """(start, end) dates for fetching and showing mail: Settings dates, else the last 30 days."""
    mc = cfg.get("mail") or {}
    today = datetime.now().date()
    try:
        start = datetime.strptime(mc.get("start_date") or "", "%Y-%m-%d").date()
    except ValueError:
        start = today - timedelta(days=days or 30)
    try:
        end = datetime.strptime(mc.get("end_date") or "", "%Y-%m-%d").date()
    except ValueError:
        end = today
    return (start, end) if start <= end else (end, start)


def _body_text(msg):
    """Readable text of an email: the plain part, else the HTML part reduced to text (no HTML is ever rendered)."""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
        content = part.get_content() if part else ""
        if part is not None and part.get_content_type() == "text/plain" and not content.strip():
            part = msg.get_body(preferencelist=("html",))      # empty plain part: use the HTML version
            content = part.get_content() if part else ""
        if part is not None and part.get_content_type() == "text/html":
            content = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", content)
            content = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", content)
            content = _unescape(re.sub(r"<[^>]+>", " ", content))
        content = re.sub(r"[ \t\xa0]+", " ", content)
        return re.sub(r"\n\s*\n\s*\n+", "\n\n", content).strip()
    except Exception:
        return ""


def _gmail_link(user, mid):
    return ("https://mail.google.com/mail/?authuser=" + urllib.parse.quote(user) +
            "#search/rfc822msgid%3A" + urllib.parse.quote(mid.strip("<>"), safe=""))


def mail_addresses():
    """Addresses connected from the app (no secrets in this file)."""
    f = config.DATA / "mail_accounts.json"
    try:
        return json.loads(f.read_text()) if f.exists() else []
    except Exception:
        return []


def set_mail_addresses(addrs):
    (config.DATA / "mail_accounts.json").write_text(json.dumps(sorted(set(addrs))))


def _company_tokens(name):
    stop = {"the", "inc", "ltd", "limited", "private", "pvt", "technologies", "technology", "global", "india",
            "center", "centre", "companies", "group", "solutions", "services", "of", "and", "healthcare", "software",
            "systems", "consulting", "labs", "digital", "cloud", "data", "tech", "infotech", "corporation", "corp",
            "llc", "llp", "company", "networks", "financial", "international", "health"}
    toks = [t for t in re.findall(r"[a-z0-9]+", (name or "").lower()) if t not in stop and len(t) > 2]
    return toks[:2]


def _h(v):
    try:
        return str(make_header(decode_header(v or "")))
    except Exception:
        return v or ""


def _date(v):
    try:
        return email.utils.parsedate_to_datetime(v).astimezone(timezone.utc).isoformat()
    except Exception:
        return db.now()


class PrepAgent(Agent):
    name = "prep"

    def work(self):
        ids = [r["id"] for r in db.rows("SELECT id FROM jobs WHERE status IN ('shortlisted','queued','applied') "
                                        "OR score>=75 ORDER BY score DESC LIMIT 80")]
        for i in ids:
            prep.ensure(i)
        return f"prep ready for {len(ids)} roles"


class Orchestrator:
    """Morning / evening cycle. Portal scouts run in parallel (separate browser profiles)."""

    def __init__(self):
        self.cfg = config.load()

    def cycle(self, scout=True, apply=True):
        out = {}
        if scout:
            portals = [p for p in self.cfg["apply"]["portals_enabled"] if p in PORTALS]
            with ThreadPoolExecutor(max_workers=3) as ex:
                for p, r in zip(portals, ex.map(lambda p: ScoutAgent(p, self.cfg).run(), portals)):
                    out[f"scout:{p}"] = r
            out["scout:ats"] = AtsScoutAgent(self.cfg).run()
            out["scout:remote"] = RemoteBoardsAgent(self.cfg).run()
            out["enrich"] = EnrichAgent(self.cfg).run()
            out["liveness"] = LivenessAgent(self.cfg).run()
        out["score"] = ScoreAgent(self.cfg).run()
        if apply:
            from . import outcomes, qbank
            qbank.release()                       # answers you approved since the last run unblock their jobs
            out["requeued"] = outcomes.requeue_failed()
            out["apply"] = ApplyAgent(self.cfg).run()
            out["answers"] = f"{qbank.propose_all(self.cfg)} new answers proposed"
        out["prep"] = PrepAgent(self.cfg).run()
        out["mail"] = MailAgent(self.cfg).run()
        return out
