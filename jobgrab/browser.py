"""Playwright helpers: one persistent Chromium profile per portal, so you log in once by hand
and the agents reuse your session cookies. Passwords are never stored by JobGrab."""
import random
import time
from contextlib import contextmanager

from .config import BROWSER_DIR

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")


@contextmanager
def portal_context(portal, headless=True):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        kw = dict(headless=headless, viewport={"width": 1366, "height": 860}, locale="en-IN",
                  timezone_id="Asia/Kolkata", args=["--disable-blink-features=AutomationControlled"])
        try:      # your installed Google Chrome: its own, current user agent (a fixed fake one is easy to spot)
            ctx = p.chromium.launch_persistent_context(str(BROWSER_DIR / portal), channel="chrome", **kw)
        except Exception:
            ctx = p.chromium.launch_persistent_context(str(BROWSER_DIR / portal), user_agent=UA, **kw)
        try:
            yield ctx
        finally:
            try:
                ctx.close()
            except Exception:
                pass          # already closed (you closed the window, or a crash): nothing left to clean up


def human_pause(lo=1.2, hi=3.5):
    time.sleep(random.uniform(lo, hi))


def first_text(el, selectors):
    for s in selectors:
        try:
            node = el.query_selector(s)
            if node:
                t = (node.inner_text() or "").strip()
                if t:
                    return t
        except Exception:
            continue
    return ""


def first_attr(el, selectors, attr="href"):
    for s in selectors:
        try:
            node = el.query_selector(s)
            if node and node.get_attribute(attr):
                return node.get_attribute(attr)
        except Exception:
            continue
    return ""


def is_logged_out(page, portal):
    url = page.url.lower()
    return any(k in url for k in ("login", "signin", "auth", "checkpoint"))


def open_login(portal, login_url, wait_seconds=300):
    """Opens a visible browser at the portal's login page. You sign in (OTP/2FA included); close the
    window when done. The session is saved in data/browser/<portal>."""
    with portal_context(portal, headless=False) as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(login_url)
        deadline = time.time() + wait_seconds
        while time.time() < deadline and ctx.pages:
            time.sleep(2)
            try:
                if not is_logged_out(ctx.pages[0], portal) and "login" not in ctx.pages[0].url:
                    time.sleep(5)  # give cookies a moment to persist
                    break
            except Exception:
                break
    return True


# ---------------- automatic login with stored credentials ----------------
import json as _json
import re as _re

from .config import DATA as _DATA

_STATUS = _DATA / "portal_status.json"


def set_status(portal, state, detail=""):
    d = _json.loads(_STATUS.read_text()) if _STATUS.exists() else {}
    from datetime import datetime
    d[portal] = {"state": state, "detail": detail, "at": datetime.now().isoformat(timespec="seconds")}
    _STATUS.write_text(_json.dumps(d))


def get_status():
    return _json.loads(_STATUS.read_text()) if _STATUS.exists() else {}


def _fill(page, selectors, value):
    for s in selectors:
        el = page.query_selector(s)
        if el and el.is_visible():
            el.click()
            el.fill("")
            el.type(value, delay=random.randint(40, 110))  # human-ish typing
            return True
    return False


def _click(page, selectors):
    for s in selectors:
        el = page.query_selector(s)
        if el and el.is_visible():
            el.click()
            return True
    return False


def ensure_session(ctx, portal):
    from .login import ensure_session as _es
    return _es(ctx, portal)
