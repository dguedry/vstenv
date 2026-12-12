"""Install a newer VST Environment, and start it again.

checkin.py learns that a newer version is out. In the Flatpak this installs
it the way the desktop's software updater would -- `flatpak update` on the
host (flatpak-spawn --host), for the installation the app runs from -- and the
version Flatpak then lists is what says it worked: an update can end well with
nothing new while the repository is still catching up.

The running app stays the old version until it is started again; restart()
quits and has the host start the app anew a moment later. Wine programs and
DAWs are not touched: Wine runs on the host (host.py), not in this sandbox.

Outside the Flatpak (a source checkout) nothing is installed here: the
release page is the way.
"""
from __future__ import annotations

import re
import subprocess

from . import APP_ID, host

FLATPAK_INFO = host.FLATPAK_INFO
RESTART_DELAY = 2    # seconds: the old process has let go of its D-Bus name by then


def installation(info_text: str | None = None) -> str | None:
    """"user" or "system": where this Flatpak is installed. None outside Flatpak."""
    if info_text is None:
        try: info_text = FLATPAK_INFO.read_text()
        except OSError: return None
    m = re.search(r"^app-path=(.*)$", info_text, re.M)
    if not m: return None
    return "system" if m.group(1).startswith("/var/lib/flatpak/") else "user"


def can_install() -> bool:
    return installation() is not None


def _flatpak(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    return host.run(["flatpak", *args], capture_output=True, text=True, timeout=timeout)


def installed_version(where: str | None = None) -> str:
    """The version Flatpak lists as installed (it may be newer than this running app)."""
    where = where or installation()
    if not where: return ""
    try: out = _flatpak(["info", f"--{where}", APP_ID], timeout=30).stdout
    except (subprocess.TimeoutExpired, OSError): return ""
    m = re.search(r"^\s*Version:\s*(\S+)", out, re.M)
    return m.group(1) if m else ""


def install(timeout: float = 900) -> tuple[bool, str]:
    """`flatpak update` for this app only. (ok, output). A system-wide install
    may ask for a password through the desktop's own prompt."""
    where = installation()
    if not where: return False, "Not installed as a Flatpak: get the new version from the release page."
    try:
        cp = _flatpak(["update", f"--{where}", "-y", "--noninteractive", APP_ID], timeout=timeout)
    except subprocess.TimeoutExpired: return False, "flatpak update did not finish in time."
    except OSError as e: return False, f"flatpak update could not start: {e}"
    return cp.returncode == 0, (cp.stdout + cp.stderr).strip()


def restart_command() -> list[str] | None:
    """What starts the app anew on the host once this one has quit."""
    if not can_install(): return None
    return host.wrap(["sh", "-c", f"sleep {RESTART_DELAY}; exec flatpak run {APP_ID}"])


def restart(quit_app) -> bool:
    """Start a new copy in a moment, then quit this one. False when it cannot."""
    cmd = restart_command()
    if not cmd: return False
    try: subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError: return False
    quit_app()
    return True
