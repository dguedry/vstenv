"""Is there a newer VST Environment? Once a day the app asks the community
library (library.stagerig.org, the Worker StageRig's update check uses), which
answers with the newest version the Flatpak repository serves and counts the
computers that ask.

What is sent, and nothing else: the app's version, the distribution's short
name (`ubuntu`, `fedora`, ...) and a random number made once for this
computer. The library keeps a keyed hash of the number, never the number or
an address, and only ever shows totals. No plugin, program, path or name.
When the library does not answer, the repository's latest.json does, and
nothing is counted.

On unless turned off (Health → "Check for updates", or `vstenv updates off`);
VSTENV_NO_UPDATE_CHECK=1 turns it off too (and VSTENV_NO_COUNT=1, its old
name; a count-off file from before the rename still counts as off). The number
lives beside the app's data and is left out of a copy to another computer
(transfer.SKIP_DATA), so a copy is counted as the second computer it is.
Installing the update and restarting are selfupdate.py.
"""
from __future__ import annotations

import json
import os
import secrets
import time
import urllib.parse
from pathlib import Path

from . import __version__, paths

STATE = paths.DATA / "install-count.json"     # {"id": 32 hex, "day": "YYYY-MM-DD", "latest": "0.1.x", "url": ...}
OFF = paths.CONFIG / "update-check-off"       # present: never asks (so never counted)
OLD_OFF = paths.CONFIG / "count-off"          # the same switch before it was the update check
ENV_OFF = "VSTENV_NO_UPDATE_CHECK"
OLD_ENV_OFF = "VSTENV_NO_COUNT"
SAID = paths.CONFIG / "update-check-said"     # present once the app has said that it looks
LATEST_JSON = "https://dguedry.github.io/vstenv/latest.json"   # the Flatpak repo's version; written by CI's Pages job
RELEASES = "https://github.com/dguedry/vstenv/releases/latest"
OURS = "https://github.com/dguedry/vstenv/"                     # the only pages a reply may send the person to


def enabled() -> bool:
    return (not OFF.exists() and not OLD_OFF.exists()
            and all(os.environ.get(v, "") in ("", "0") for v in (ENV_OFF, OLD_ENV_OFF)))


def set_enabled(on: bool):
    if on:
        for f in (OFF, OLD_OFF):
            try: f.unlink()
            except OSError: pass
    else:
        OFF.parent.mkdir(parents=True, exist_ok=True)
        OFF.write_text("This computer does not look for updates (Health > Check for updates).\n")


def is_newer(candidate: str, current: str) -> bool:
    """"0.1.101" is newer than "0.1.100" and "0.1.99"; anything unreadable is not."""
    def parts(v):
        v = (v or "").strip().lstrip("vV")
        if not v or not v.split(".")[0].isdigit(): return None
        return [int(x) if x.isdigit() else 0 for x in v.split(".")]
    a, b = parts(candidate), parts(current)
    if a is None: return False
    b = b or []
    n = max(len(a), len(b)); a += [0] * (n - len(a)); b += [0] * (n - len(b))
    return a > b


def latest() -> tuple[str, str]:
    """The newest version the last check heard of, and its release page ("" when none)."""
    s = _state()
    v, url = s.get("latest", ""), s.get("url", "")
    if not (isinstance(v, str) and v[:1].isdigit()): return "", ""
    return v, url if isinstance(url, str) and url.startswith(OURS) else RELEASES


def update_available() -> bool:
    return enabled() and is_newer(latest()[0], __version__)


FAR_BEHIND = 10                                    # releases: from here the app says so, and asks now and then
REMINDED = paths.CONFIG / "update-reminded"        # the day the app last asked by itself


def releases_behind(candidate: str, current: str | None = None) -> int:
    """How many releases `current` is behind `candidate` (0.1.287 vs 0.1.254: 33); 0 when it is not."""
    current = current or __version__
    if not is_newer(candidate, current): return 0
    a = [int(x) if x.isdigit() else 0 for x in candidate.strip().lstrip("vV").split(".")]
    b = [int(x) if x.isdigit() else 0 for x in (current or "").strip().lstrip("vV").split(".")]
    if a[:-1] != b[:-1] or len(a) != len(b): return 99
    return a[-1] - b[-1]


def remind_due(days: int = 3, today=None) -> bool:
    """Far behind and not asked in the last few days: the app asks once by itself, and remembers the day."""
    if not update_available() or releases_behind(latest()[0]) < FAR_BEHIND: return False
    import datetime
    today = today or datetime.date.today()
    try:
        last = datetime.date.fromisoformat(REMINDED.read_text().strip())
        if (today - last).days < days: return False
    except (OSError, ValueError): pass
    try:
        REMINDED.parent.mkdir(parents=True, exist_ok=True); REMINDED.write_text(today.isoformat() + "\n")
    except OSError: return False           # better never than every time
    return True


def first_time() -> bool:
    """True once: before the first check, so the app can say that it looks and where to stop it."""
    if SAID.exists() or not enabled(): return False
    try: SAID.parent.mkdir(parents=True, exist_ok=True); SAID.write_text("said\n")
    except OSError: pass
    return True


def distro() -> str:
    """The host's distribution: inside the Flatpak /etc/os-release is the runtime's."""
    for f in ("/run/host/os-release", "/etc/os-release", "/usr/lib/os-release"):
        try: text = Path(f).read_text(errors="replace")
        except OSError: continue
        for line in text.splitlines():
            if line.startswith("ID="):
                v = line[3:].strip().strip('"\'').lower()
                v = "".join(c for c in v if c.isalnum() or c in "._-")[:32]
                if v: return v
    return "linux"


def distro_name() -> str:
    """The same in words, with its version ("Linux Mint 22.3")."""
    for f in ("/run/host/os-release", "/etc/os-release", "/usr/lib/os-release"):
        try: text = Path(f).read_text(errors="replace")
        except OSError: continue
        d = dict(l.split("=", 1) for l in text.splitlines() if "=" in l)
        if d.get("PRETTY_NAME"): return d["PRETTY_NAME"].strip().strip("\"'")[:80]
    return "Linux"


def _state() -> dict:
    try: s = json.loads(STATE.read_text())
    except (OSError, ValueError): s = {}
    return s if isinstance(s, dict) else {}


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def due() -> bool:
    return enabled() and _state().get("day") != _today()


def _fallback_latest(timeout: float) -> str:
    """The repository's own word, when the library does not answer: nothing counted."""
    import urllib.request
    try:
        req = urllib.request.Request(LATEST_JSON, headers={"User-Agent": f"vstenv/{__version__}", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            v = str(json.loads(r.read(4096).decode()).get("version", ""))
        return v if v[:1].isdigit() else ""
    except Exception: return ""


REFRESH_SECONDS = 3600     # between the day's ask and the next day's, the repository's latest.json is read again this often


def refresh_latest(timeout: float = 10, now=None, force: bool = False) -> bool:
    """Between daily asks, read the repository's latest.json again (it counts
    nothing): a version released after the day's ask was otherwise not offered
    until the next day (2026-12-13: asked while the site still said 0.1.231,
    then three releases went unseen). True when it learned a newer version."""
    if not enabled(): return False
    now = now or time.time
    s = _state()
    try: last = float(s.get("latest_at", 0))
    except (TypeError, ValueError): last = 0.0
    if (not force and now() - last < REFRESH_SECONDS) or not s.get("id"): return False
    v = _fallback_latest(timeout)
    s["latest_at"] = now()
    newer = v[:1].isdigit() and is_newer(v, s.get("latest", ""))
    if newer: s.update(latest=v, url=f"{OURS}releases/tag/v{v}")
    try: paths.write_atomic(STATE, json.dumps(s))
    except OSError: pass
    return newer


def check_in(timeout: float = 10) -> bool:
    """Ask, once a day: is there a newer version (kept for latest())? The ask is
    what counts this computer. True when the library counted it. Quiet on any
    failure: a day that could not be sent is tried again at the next start.
    Later the same day, the version is still looked up (refresh_latest)."""
    if not due():
        refresh_latest(timeout); return False
    from . import library
    s = _state()
    install = s.get("id", "")
    if not (isinstance(install, str) and len(install) == 32 and all(c in "0123456789abcdef" for c in install)):
        install = secrets.token_hex(16)
    q = urllib.parse.urlencode({"app": "vstenv", "v": __version__, "id": install, "distro": distro()})
    answered = True
    try: reply = library.request("GET", "/checkin?" + q, auth=False, timeout=timeout)
    except Exception: reply, answered = {}, False
    counted = bool(reply.get("counted"))
    new = {"id": install, "day": _today() if answered else s.get("day", ""), "latest_at": time.time()}
    v = str(reply.get("version", "") or "")
    url = str(reply.get("url", "") or "")
    if not v[:1].isdigit():
        v, url = _fallback_latest(timeout), ""
    if v[:1].isdigit(): new.update(latest=v, url=url if url.startswith(OURS) else RELEASES)
    elif s.get("latest"): new.update(latest=s["latest"], url=s.get("url", RELEASES))
    if not answered and not v and not s.get("id"): return False   # nothing learned: keep nothing
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        paths.write_atomic(STATE, json.dumps(new))       # a cut-off file would mean a new id: counted twice, votes orphaned
    except OSError: pass
    return counted
