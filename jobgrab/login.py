"""Portal login: password, email-OTP (read from your Gmail automatically), or assisted.

Order of attempts on a login page:
  1. already signed in?                      -> ok
  2. switch to password login if offered     ("Use Password to Login", "Login with password" ...)
  3. type the login id (saved username, else your form email)
  4. password field + saved password         -> submit
  5. otherwise OTP: click Get/Send OTP, read the code from the Gmail inbox of that email, type it
  6. mobile OTP / captcha / Google SSO        -> 'challenge': finish once in a visible window
Never clicks "Continue with Google/Apple": Google blocks automated browsers and it would fail anyway.
"""
import email
import imaplib
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from . import config, vault
from .browser import human_pause, set_status

PASSWORD_TOGGLES = ["Sign in with password instead", "Use Password to Login", "Login with Password", "Login via Password", "Sign in with password",
                    "Use password", "Login using password", "Password login"]
OTP_BUTTONS = ["Sign in with login code instead", "Sign in with a code", "Email me a code", "Send login code", "Get OTP", "Send OTP", "Request OTP", "Login with OTP", "Continue", "Next", "Send code"]
SUBMIT_TEXT = ["Login", "Log in", "Sign in", "Submit", "Verify", "Continue"]
GENERIC_USER = ["input[type=email]", "input[name*=email i]", "input[id*=email i]", "input[placeholder*=email i]",
                "input[placeholder*=mobile i]", "input[name*=username i]", "input[id*=username i]",
                "input[autocomplete=username]", "form input[type=text]", "input[type=text]"]
GENERIC_PASS = ["input[type=password]"]
OTP_INPUTS = ["input[autocomplete=one-time-code]", "input[name*=otp i]", "input[id*=otp i]",
              "input[placeholder*=otp i]", "input[aria-label*=otp i]", "input[placeholder*=code i]"]
CHALLENGE_RE = r"captcha|security check|verify (it'?s|that it'?s) you|unusual activity|two-step|2-step"
OTP_RE = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")


def _visible(page, selectors):
    for s in selectors:
        try:
            for el in page.query_selector_all(s):
                if el.is_visible() and el.is_enabled():
                    return el
        except Exception:
            continue
    return None


def _type(el, value):
    el.click()
    el.fill("")
    el.type(value, delay=random.randint(40, 100))


def _click_text(page, texts, role="button"):
    for t in texts:
        for loc in (page.get_by_role(role, name=re.compile(rf"^\s*{re.escape(t)}\s*$", re.I)),
                    page.get_by_text(re.compile(rf"^\s*{re.escape(t)}\s*$", re.I))):
            try:
                if loc.count() and loc.first.is_visible():
                    loc.first.click()
                    return t
            except Exception:
                continue
    return None


def _domain_key(portal):
    from .portals import PORTALS
    host = urlparse(PORTALS[portal]["login"]).netloc.lower()
    parts = [p for p in host.split(".") if p not in ("www", "secure", "accounts", "auth", "login")]
    return parts[0] if parts else host


def fetch_email_otp(login_email, portal, since, timeout=120):
    """Poll the Gmail inbox of `login_email` for a fresh code from the portal. Needs that inbox's
    App Password in .env (JOBGRAB_GMAIL_USER[_2..]). Returns the code or None."""
    from .agents import MailAgent
    accts = [a for a in MailAgent.accounts() if a[0].lower() == (login_email or "").lower()] or MailAgent.accounts()
    if not accts:
        return None
    key = _domain_key(portal)
    deadline = time.time() + timeout
    while time.time() < deadline:
        for user, pw in accts:
            try:
                m = imaplib.IMAP4_SSL("imap.gmail.com")
                m.login(user, pw)
                m.select("INBOX", readonly=True)
                _, ids = m.search(None, f'(SINCE "{since.strftime("%d-%b-%Y")}")')
                for num in reversed(ids[0].split()[-25:]):
                    _, raw = m.fetch(num, "(RFC822)")
                    msg = email.message_from_bytes(raw[0][1])
                    when = email.utils.parsedate_to_datetime(msg.get("Date"))
                    if when and when.astimezone(timezone.utc) < since - timedelta(seconds=30):
                        continue
                    frm = (msg.get("From") or "").lower()
                    subj = str(email.header.make_header(email.header.decode_header(msg.get("Subject") or "")))
                    body = _text(msg)
                    if key not in frm and key not in subj.lower() and key not in body.lower()[:500]:
                        continue
                    if not re.search(r"otp|one[- ]time|verification|code|login", subj + body, re.I):
                        continue
                    # prefer a number next to the word OTP/code
                    m2 = re.search(r"(?:otp|code|password)\D{0,40}?(\d{4,8})", subj + " " + body, re.I) or OTP_RE.search(subj + " " + body)
                    if m2:
                        m.logout()
                        return m2.group(1)
                m.logout()
            except Exception:
                continue
        time.sleep(6)
    return None


def _text(msg):
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() in ("text/plain", "text/html"):
                return re.sub("<[^>]+>", " ", part.get_payload(decode=True).decode("utf-8", "ignore"))
        return ""
    return re.sub("<[^>]+>", " ", (msg.get_payload(decode=True) or b"").decode("utf-8", "ignore"))


def _fill_otp(page, code):
    boxes = [b for b in page.query_selector_all("input[maxlength='1']") if b.is_visible()]
    if len(boxes) >= 4:  # one box per digit
        for b, d in zip(boxes, code):
            b.fill(d)
        return True
    el = _visible(page, OTP_INPUTS) or _visible(page, ["input[type=tel]", "input[inputmode=numeric]"])
    if el:
        _type(el, code)
        return True
    return False


BLOCKED_RE = re.compile(r"access denied|you don't have permission to access|just a moment|additional verification required|"
                        r"unusual (activity|traffic)|are you a robot|request (was )?blocked|reference #?\d", re.I)


def _snapshot(page, portal, why):
    """Saves what the login page looked like, for the debug bundle."""
    try:
        d = config.DATA / "debug"
        d.mkdir(parents=True, exist_ok=True)
        stem = d / f"login_{portal}_{datetime.now():%Y%m%d_%H%M%S}"
        page.screenshot(path=str(stem) + ".png")
        (stem.with_suffix(".txt")).write_text(f"{why}\n{page.url}\n\n{page.inner_text('body')[:5000]}", encoding="utf-8")
    except Exception:
        pass


def _fail(page, portal, status, why):
    _snapshot(page, portal, why)
    set_status(portal, status, why)
    return status


def _logged_in(page, spec_user):
    url = page.url.lower()
    on_login = any(k in url for k in ("login", "signin", "sign-in", "auth", "checkpoint"))
    form_left = _visible(page, GENERIC_PASS + OTP_INPUTS + spec_user)
    return not on_login and not form_left


def ensure_session(ctx, portal):
    """'ok' | 'logged_in' | 'challenge' | 'no_credentials' | 'failed'. Status is shown on the Portals tab."""
    from .portals import LOGIN, PORTALS
    spec = LOGIN.get(portal, {"user": [], "pass": [], "submit": [], "next": []})
    user_sel = spec["user"] + GENERIC_USER
    cfg = config.load()
    creds = vault.get(portal) if vault.backend() else None
    login_id = (creds[0] if creds else "") or cfg["answers"].get("email", "")
    page = ctx.new_page()
    try:
        login_url = PORTALS[portal]["login"]
        page.goto(login_url, timeout=45000, wait_until="domcontentloaded")
        try:   # SPA login pages (Naukri) render the form late: wait for it, or for a redirect away from login
            page.wait_for_selector(", ".join(user_sel + GENERIC_PASS), state="visible", timeout=15000)
        except Exception:
            pass
        human_pause(1, 2)
        body0 = page.inner_text("body")[:4000] if page.query_selector("body") else ""
        if BLOCKED_RE.search(body0) or BLOCKED_RE.search(page.title() or ""):
            return _fail(page, portal, "challenge",
                         f"{PORTALS[portal]['name']} refused the automated browser (Access Denied) — click Finish login once")
        if not _visible(page, user_sel + GENERIC_PASS):
            still_login = any(k in page.url.lower() for k in ("login", "signin", "sign-in", "auth"))
            if still_login:
                return _fail(page, portal, "failed", "login page loaded but no login form appeared — click Finish login once")
            set_status(portal, "ok", "session active")
            return "ok"
        if not login_id:
            set_status(portal, "no_credentials", "add a login on the Portals tab (or your email in Settings)")
            return "no_credentials"

        # 2. prefer password login when we have a password
        if creds and creds[1] and not _visible(page, GENERIC_PASS):
            _click_text(page, PASSWORD_TOGGLES, role="link") or _click_text(page, PASSWORD_TOGGLES)
            human_pause(1, 2)

        # 3. login id
        uel = _visible(page, user_sel)
        if not uel:
            return _fail(page, portal, "failed", "login field not found — click Finish login once")
        _type(uel, login_id)
        human_pause(0.6, 1.2)

        # two-step forms: id first, then password
        if creds and creds[1] and not _visible(page, GENERIC_PASS) and spec.get("next"):
            for s in spec["next"]:
                el = page.query_selector(s)
                if el and el.is_visible():
                    el.click()
                    human_pause(1.5, 3)
                    break

        # 4. password (some portals only offer the switch on step 2)
        if creds and creds[1] and not _visible(page, GENERIC_PASS):
            _click_text(page, PASSWORD_TOGGLES, role="link") or _click_text(page, PASSWORD_TOGGLES)
            human_pause(1, 2)
        pel = _visible(page, GENERIC_PASS) if creds and creds[1] else None
        if pel:
            _type(pel, creds[1])
            human_pause(0.5, 1)
            form_btn = pel.evaluate_handle("e => { const f = e.closest('form');"
                                           " return f && f.querySelector('button[type=submit], input[type=submit]'); }")
            form_btn = form_btn.as_element() if form_btn else None
            if form_btn and form_btn.is_visible():
                form_btn.click()
            elif not _click_text(page, ["Login", "Log in", "Sign in", "Sign In", "Log In"]):
                btn = _visible(page, spec["submit"])
                if btn:
                    btn.click()
                else:
                    pel.press("Enter")
        else:
            # 5. OTP by email
            if "@" not in login_id:
                set_status(portal, "challenge", "mobile-number OTP — click Finish login")
                return "challenge"
            since = datetime.now(timezone.utc)
            if not _click_text(page, OTP_BUTTONS):
                uel.press("Enter")
            human_pause(2.5, 4)
            if not (_visible(page, OTP_INPUTS) or page.query_selector("input[maxlength='1']")):
                set_status(portal, "failed", "no password saved and no OTP field appeared")
                return "failed"
            set_status(portal, "otp_wait", f"waiting for the OTP email to {login_id}")
            code = fetch_email_otp(login_id, portal, since)
            if not code:
                set_status(portal, "challenge", f"OTP email not read — add the App Password for {login_id} in .env, or click Finish login")
                return "challenge"
            _fill_otp(page, code)
            human_pause(0.8, 1.5)
            _click_text(page, ["Verify", "Login", "Submit", "Continue", "Verify OTP"])

        try:
            page.wait_for_load_state("domcontentloaded", timeout=30000)
        except Exception:
            pass
        human_pause(3, 5)
        body = page.inner_text("body")[:6000]
        if BLOCKED_RE.search(body):
            return _fail(page, portal, "challenge", "the site blocked the automated login (Access Denied) — click Finish login once")
        if re.search(CHALLENGE_RE, body, re.I) or page.query_selector("iframe[src*='recaptcha'], iframe[src*='hcaptcha']"):
            return _fail(page, portal, "challenge", "OTP / captcha / new-device check — click Finish login once")
        if re.search(r"incorrect|invalid|wrong password|doesn'?t match|check the email|try again", body, re.I) \
                and _visible(page, GENERIC_PASS + OTP_INPUTS):
            return _fail(page, portal, "failed", "the portal rejected the email/password — re-save the login on Portals & agents")
        if _logged_in(page, spec["user"]):
            set_status(portal, "logged_in", "signed in automatically")
            return "logged_in"
        return _fail(page, portal, "failed", "still on the login form after submitting — click Finish login once")
    except Exception as e:
        return _fail(page, portal, "failed", str(e)[:200])
    finally:
        page.close()


def assisted_login(portal, wait_seconds=600):
    """Finish login: visible window, login id pre-typed, password-login switched on, OTP requested.
    You only type what a robot shouldn't (mobile OTP, captcha). Session is saved for the agents."""
    from .browser import portal_context
    from .portals import LOGIN, PORTALS
    spec = LOGIN.get(portal, {"user": []})
    creds = vault.get(portal) if vault.backend() else None
    login_id = (creds[0] if creds else "") or config.load()["answers"].get("email", "")
    with portal_context(portal, headless=False) as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(PORTALS[portal]["login"])
        human_pause(2.5, 4)
        try:
            if creds and creds[1]:
                _click_text(page, PASSWORD_TOGGLES, role="link") or _click_text(page, PASSWORD_TOGGLES)
                human_pause(1, 2)
            uel = _visible(page, spec["user"] + GENERIC_USER)
            if uel and login_id:
                _type(uel, login_id)
            pel = _visible(page, GENERIC_PASS)
            if pel and creds and creds[1]:
                _type(pel, creds[1])
        except Exception:
            pass
        set_status(portal, "assisting", "finish the login in the open window, then close it")
        deadline = time.time() + wait_seconds
        while time.time() < deadline and ctx.pages:
            time.sleep(2)
            try:
                p0 = ctx.pages[0]
                if _logged_in(p0, spec["user"]):
                    time.sleep(5)
                    set_status(portal, "logged_in", "signed in (assisted)")
                    break
            except Exception:
                break
    return True
