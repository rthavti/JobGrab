"""Credential vault. Passwords never touch config.json, the DB, logs or the API responses.

Backends, in order:
  1. `keyring` -> Windows Credential Manager / macOS Keychain / Linux Secret Service
  2. Windows DPAPI (stdlib ctypes) -> data/vault.json, decryptable only by your Windows user account
If neither is available, saving is refused with a clear error (no plaintext fallback, ever).
"""
import base64
import json
import os
import sys

from .config import DATA

SERVICE = "jobgrab"
_FILE = DATA / "vault.json"


def _keyring():
    try:
        import keyring
        from keyring.backends import fail
        kr = keyring.get_keyring()
        if isinstance(kr, fail.Keyring):
            return None
        return keyring
    except Exception:
        return None


# ---------- Windows DPAPI ----------
def _dpapi(data: bytes, encrypt: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    src, dst = BLOB(len(data), buf), BLOB()
    fn = ctypes.windll.crypt32.CryptProtectData if encrypt else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(dst)):  # 0x1 = UI_FORBIDDEN
        raise OSError("DPAPI call failed")
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(dst.pbData)


def _file_load():
    return json.loads(_FILE.read_text()) if _FILE.exists() else {}


def _file_save(d):
    _FILE.write_text(json.dumps(d))


def backend():
    if _keyring():
        return "keyring"
    if sys.platform == "win32":
        return "dpapi"
    return None


def save(portal, username, password):
    b = backend()
    if b == "keyring":
        kr = _keyring()
        kr.set_password(SERVICE, f"{portal}:username", username)
        kr.set_password(SERVICE, f"{portal}:password", password)
    elif b == "dpapi":
        d = _file_load()
        d[portal] = {"username": username,
                     "password": base64.b64encode(_dpapi(password.encode(), True)).decode()}
        _file_save(d)
    else:
        raise RuntimeError("No secure store available. Run: pip install keyring")
    return b


def get(portal):
    """Returns (username, password) or None. Only the browser login step calls this."""
    b = backend()
    if b == "keyring":
        kr = _keyring()
        u, p = kr.get_password(SERVICE, f"{portal}:username"), kr.get_password(SERVICE, f"{portal}:password")
        return (u, p) if u and p else None
    if b == "dpapi":
        e = _file_load().get(portal)
        if not e:
            return None
        return e["username"], _dpapi(base64.b64decode(e["password"]), False).decode()
    return None


def has(portal):
    try:
        return get(portal) is not None
    except Exception:
        return False


def username(portal):
    c = get(portal)
    return c[0] if c else ""


def delete(portal):
    b = backend()
    if b == "keyring":
        kr = _keyring()
        for k in ("username", "password"):
            try:
                kr.delete_password(SERVICE, f"{portal}:{k}")
            except Exception:
                pass
    elif b == "dpapi":
        d = _file_load()
        d.pop(portal, None)
        _file_save(d)
