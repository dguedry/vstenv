"""The community library: where a recipe that worked is shared, and where
every app's recipe table comes from (library.stagerig.org, the same Worker
that keeps StageRig's shared sounds; its API is stagerig.org's
library/SCHEMA.md).

A recipe is published the moment it is shared. The people it helps, or does
not, say so (vote), and the table the app applies keeps, for each program,
the recipe that stands. Reading needs nothing; sharing and voting need a
Google sign-in, done once in the browser: Google sends the browser back to a
page this module serves on 127.0.0.1 for a moment, and the code it brings is
traded for a library session by the library itself (Google's desktop
clients need a secret for that, and the secret lives only there). The
session is kept in the config folder for ninety days.

Nothing here can run anything: a recipe is a few words (recipes.py's fixed
menus), and recipes.py cleans the fetched table again before it is applied.

VSTENV_LIBRARY_URL points at another library (a Worker running locally:
`wrangler dev` in stagerig.org/library/worker, with DEV_FAKE_GOOGLE=1);
VSTENV_LIBRARY_FAKE_UID then signs in as that account with no browser, for
tests and development.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

from . import paths
from .download import UA

BASE = os.environ.get("VSTENV_LIBRARY_URL", "https://library.stagerig.org/v1").rstrip("/")
SESSION = paths.CONFIG / "library-session.json"
# Google's Desktop client the sign-in goes through: a public id. No secret is
# anywhere in this app; the library holds it and does the exchange.
GOOGLE_CLIENT_ID = "675919577227-3vvbh4nveuk6ieha1m0qgr50qb7hqlgk.apps.googleusercontent.com"
FAKE_UID = "VSTENV_LIBRARY_FAKE_UID"
ENV_KEYS = ("gpu", "session", "distribution", "wine", "dxvk", "vstenv")


class LibraryError(RuntimeError):
    """What went wrong, in a sentence for the person."""


MAX_ANSWER = 4 << 20        # no answer of the library's is near this; more is not read

# --- the session -----------------------------------------------------------------------
def session() -> dict:
    try: d = json.loads(SESSION.read_text(encoding="utf-8"))
    except (OSError, ValueError): return {}
    return d if isinstance(d, dict) else {}

def signed_in() -> bool: return bool(session().get("token"))
def signed_in_name() -> str: return session().get("name", "")

def sign_out():
    try: SESSION.unlink()
    except OSError: pass

def _save(who: dict):
    SESSION.parent.mkdir(parents=True, exist_ok=True)
    paths.write_atomic(SESSION, json.dumps({k: who.get(k) for k in ("token", "uid", "name", "admin", "banned")}), mode=0o600)   # private from its first byte


# --- the wire --------------------------------------------------------------------------
def request(method: str, path: str, body=None, *, auth=True, timeout=30) -> dict:
    """One call to the library; the answer's JSON, or LibraryError with the
    library's own sentence. A session the library no longer knows is dropped."""
    headers = {"User-Agent": UA, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8"); headers["Content-Type"] = "application/json"
    if auth and session().get("token"): headers["Authorization"] = "Bearer " + session()["token"]
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r: status, text = r.status, r.read(MAX_ANSWER).decode("utf-8", "replace")
    except urllib.error.HTTPError as e: status, text = e.code, e.read(MAX_ANSWER).decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as e:
        raise LibraryError(f"Could not reach the library: {getattr(e, 'reason', e)}") from None
    try: out = json.loads(text) if text else {}
    except ValueError: out = {}
    if not isinstance(out, dict): out = {"data": out}
    if status == 401 and auth and path != "/session":
        sign_out(); raise LibraryError("Sign in again: the library no longer knows this sign-in")
    if status >= 400:
        e = LibraryError(out.get("error") or f"The library answered {status}"); e.status = status; raise e
    return out


# --- signing in ------------------------------------------------------------------------
def _b64url(b: bytes) -> str: return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")

_DONE_PAGE = """<!doctype html><meta charset="utf-8"><title>VST Environment</title>
<body style="font: 16px/1.5 system-ui, sans-serif; margin: 3em auto; max-width: 32em; color: #222">
<h1 style="font-size: 1.3em">{heading}</h1><p>{text}</p></body>"""

def sign_in(open_url=None, timeout=300) -> dict:
    """Signs in and keeps the session; returns {uid, name, admin, banned}.
    `open_url(url)` opens the browser (the default browser when None); the
    call waits until the browser comes back, or `timeout` seconds."""
    fake = os.environ.get(FAKE_UID)
    if fake:
        token = json.dumps({"sub": fake, "name": os.environ.get("VSTENV_LIBRARY_FAKE_NAME", "Test Player")})
        who = request("POST", "/session", {"googleIdToken": token}, auth=False)
    else:
        who = _google(open_url or webbrowser.open, timeout)
    _save(who)
    return who

def _google(open_url, timeout) -> dict:
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = secrets.token_urlsafe(12)
    got = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            for k in ("code", "state", "error"): got[k] = q.get(k, [""])[0]
            ok = got["code"] and got["state"] == state and not got["error"]
            page = _DONE_PAGE.format(heading="Signed in" if ok else "Not signed in",
                                     text="You can close this tab and go back to VST Environment." if ok
                                          else "Google did not sign you in. Close this tab and try again in VST Environment.").encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page))); self.end_headers(); self.wfile.write(page)
        def log_message(self, *a): pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    try:
        redirect = f"http://127.0.0.1:{srv.server_address[1]}"
        url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
            "client_id": GOOGLE_CLIENT_ID, "redirect_uri": redirect, "response_type": "code", "scope": "openid email profile",
            "code_challenge": challenge, "code_challenge_method": "S256", "state": state, "prompt": "select_account"})
        open_url(url)
        srv.timeout = timeout
        srv.handle_request()               # the one request the browser makes on its way back
    finally:
        srv.server_close()
    if not got: raise LibraryError("The browser did not come back in time: try again")
    if got.get("error"): raise LibraryError(f'Google said "{got["error"]}"')
    if got.get("state") != state: raise LibraryError("The browser's reply was not for this sign-in: try again")
    if not got.get("code"): raise LibraryError("The browser's reply had no sign-in code: try again")
    return request("POST", "/session", {"googleCode": got["code"], "codeVerifier": verifier, "redirectUri": redirect, "client": "vstenv"}, auth=False)


# --- signing in with a code sent by email -----------------------------------------------
# For people without a Google account: the library mails six digits to the
# address and the person types them here. The address goes to the library once,
# to send that mail; the library does not keep it, and nor does this app.
def sign_in_ways() -> dict:
    """{"google": True, "email": bool}: what this library can sign people in with.
    A library that does not say (an older one, or one that cannot be reached) offers Google."""
    try: ways = request("GET", "/signin", auth=False, timeout=10)
    except LibraryError: ways = {}
    return {"google": True, "email": bool(ways.get("email"))}

def email_start(email: str, name: str = "") -> dict:
    """Asks the library to mail a code; {request, minutes}. Keep `request` for email_finish."""
    return request("POST", "/session/email", {"email": email.strip(), "name": name.strip()}, auth=False)

def email_finish(request_id: str, code: str) -> dict:
    """The digits from the mail: signs in and keeps the session; {uid, name, admin, banned}."""
    who = request("POST", "/session", {"emailRequest": request_id, "emailCode": "".join(code.split())}, auth=False)
    _save(who)
    return who


# --- recipes ---------------------------------------------------------------------------
def share(kind: str, name: str, settings: dict, why: str = "", version=None, env: dict | None = None) -> dict:
    """Shares a recipe; {id, same, helped, failed}. `same` when the library
    already had this one: then it counted as a vote that it helped."""
    body = {"kind": kind, "name": name, "settings": {k: v for k, v in settings.items() if isinstance(v, str) and v and v != "auto"},
            "why": (why or "")[:300]}
    if version: body["version"] = str(version)[:40]
    if env: body["env"] = {k: str(v)[:120] for k, v in env.items() if k in ENV_KEYS and v}
    return request("POST", "/recipes", body)

def vote(recipe_id: str, helped: bool, env: dict | None = None) -> dict:
    body = {"helped": bool(helped)}
    if env: body["env"] = {k: str(v)[:120] for k, v in env.items() if k in ENV_KEYS and v}
    return request("PUT", f"/recipes/{urllib.parse.quote(recipe_id)}/vote", body)

def unvote(recipe_id: str) -> dict: return request("DELETE", f"/recipes/{urllib.parse.quote(recipe_id)}/vote")
def remove(recipe_id: str) -> dict: return request("DELETE", f"/recipes/{urllib.parse.quote(recipe_id)}")
def recipes() -> list: return request("GET", "/recipes").get("recipes", [])

def recipes_text(timeout=10) -> str:
    """Every recipe the library shows, with its counts (recipes.update keeps the clean ones, per program)."""
    req = urllib.request.Request(BASE + "/recipes", headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r: return r.read(MAX_ANSWER).decode("utf-8", "replace")

def table_text(timeout=10) -> str:
    """The table the app applies, as the library serves it (recipes.update cleans it)."""
    req = urllib.request.Request(BASE + "/recipes/table", headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r: return r.read(MAX_ANSWER).decode("utf-8", "replace")
