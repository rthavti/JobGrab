"""python run.py --doctor : checks everything JobGrab needs and says exactly what to fix."""
import importlib
import json
import socket
import sys
import urllib.request

from . import config


def _ok(m):
    print(f"  OK    {m}")


def _bad(m, fix):
    print(f"  FAIL  {m}\n        fix: {fix}")
    return 1


def run(port=8765):
    bad = 0
    print(f"JobGrab doctor — Python {sys.version.split()[0]} on {sys.platform}")
    if sys.version_info < (3, 10):
        bad += _bad("Python 3.10+ required", "install Python 3.12 from python.org")
    else:
        _ok("Python version")
    for mod, pip in (("playwright", "playwright"), ("docx", "python-docx"), ("pypdf", "pypdf"),
                     ("tzdata", "tzdata"), ("keyring", "keyring")):
        try:
            importlib.import_module(mod)
            _ok(f"package {pip}")
        except ImportError:
            bad += _bad(f"package {pip} missing", "pip install -r requirements.txt")
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            b.close()
        _ok("Chromium launches")
    except Exception as e:
        bad += _bad(f"Chromium won't start ({str(e).splitlines()[0][:120]})", "python -m playwright install chromium")
    tz = config.tz(config.load()["timezone"])
    _ok(f"time zone {tz}")
    from . import vault
    b = vault.backend()
    if b:
        _ok(f"password store: {b}")
    else:
        bad += _bad("no secure password store", "pip install keyring")
    from . import db, profile
    n = db.one("SELECT COUNT(*) n FROM jobs")["n"]
    pr = profile.get()
    _ok(f"database: {n} jobs") if n else print("  WARN  database has 0 jobs — run: python seed.py <resume>  (or Run full cycle)")
    if pr:
        _ok(f"resume loaded: {pr['parsed'].get('name')}, {len(pr['parsed'].get('skills', []))} skills")
    else:
        bad += _bad("no resume loaded", 'python seed.py "C:\\path\\to\\Resume.docx"')
    s = socket.socket()
    s.settimeout(1)
    listening = s.connect_ex(("127.0.0.1", port)) == 0
    s.close()
    if not listening:
        bad += _bad(f"nothing is running on 127.0.0.1:{port}", "start it in another window: python run.py  (keep that window open)")
    else:
        try:
            h = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5).read())
            _ok(f"server answering on :{port} (v{h.get('version')})")
            page = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read().decode("utf-8", "ignore")
            if 'name="jg-token"' in page:
                _ok("UI served with security token")
            else:
                bad += _bad("UI served without token (old server still running?)",
                            "close every python window, then start python run.py again")
        except Exception as e:
            bad += _bad(f"port {port} is used by something else or an old JobGrab ({e})",
                        f"close it, or run: python run.py --port 8780  and open http://127.0.0.1:8780")
    print("\nAll good — open http://127.0.0.1:%d" % port if not bad else f"\n{bad} problem(s) above.")
    return bad
