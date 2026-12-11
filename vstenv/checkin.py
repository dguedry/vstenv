"""How many computers run VST Environment: once a day the app tells the
community library (library.stagerig.org, the Worker StageRig's update check
counts its players with) that this computer ran it today.

What is sent, and nothing else: the app's version, the distribution's short
name (`ubuntu`, `fedora`, ...) and a random number made once for this
computer. The library keeps a keyed hash of the number, never the number or
an address, and only ever shows totals. No plugin, program, path or name.

On unless turned off (Health → "Count this computer", or `vstenv count off`);
VSTENV_NO_COUNT=1 turns it off too. The number lives beside the app's data and
is left out of a copy to another computer (transfer.SKIP_DATA), so a copy is
counted as the second computer it is.
"""
from __future__ import annotations

import json
import os
import secrets
import time
import urllib.parse
from pathlib import Path

from . import __version__, paths

STATE = paths.DATA / "install-count.json"     # {"id": 32 hex digits, "day": "YYYY-MM-DD"}
OFF = paths.CONFIG / "count-off"              # present: never counted
ENV_OFF = "VSTENV_NO_COUNT"


def enabled() -> bool:
    return not OFF.exists() and os.environ.get(ENV_OFF, "") in ("", "0")


def set_enabled(on: bool):
    if on:
        try: OFF.unlink()
        except OSError: pass
    else:
        OFF.parent.mkdir(parents=True, exist_ok=True)
        OFF.write_text("This computer is not counted (Health > Count this computer).\n")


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


def _state() -> dict:
    try: s = json.loads(STATE.read_text())
    except (OSError, ValueError): s = {}
    return s if isinstance(s, dict) else {}


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def due() -> bool:
    return enabled() and _state().get("day") != _today()


def check_in(timeout: float = 10) -> bool:
    """Count today, once. True when the library counted it. Quiet on any failure:
    a day that could not be sent is tried again at the next start."""
    if not due(): return False
    from . import library
    s = _state()
    install = s.get("id", "")
    if not (isinstance(install, str) and len(install) == 32 and all(c in "0123456789abcdef" for c in install)):
        install = secrets.token_hex(16)
    q = urllib.parse.urlencode({"app": "vstenv", "v": __version__, "id": install, "distro": distro()})
    try: counted = bool(library.request("GET", "/checkin?" + q, auth=False, timeout=timeout).get("counted"))
    except Exception: return False
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps({"id": install, "day": _today()}))
    except OSError: pass
    return counted
