"""After the DAW closes: one notification asking whether the plugins it used worked.

Answers on stagerig.org's Works page came from the app's own "Do these all work?" strip, which
people see only when they open the app again; most use plugins in their DAW and never do.
Asking inside the DAW would interrupt a recording or a gig, so the question waits until the
program that loaded the plugins has closed:

1. yabridge's host launcher (yabridge.py, LAUNCHER_AFTER_MARK) starts SCRIPT in the background
   with the pid of the program that asked for the plugin (yabridge's last argument).
2. SCRIPT keeps one watcher per program (a lock directory), waits for it to end, then runs
   `vstenv after-daw` once.
3. That looks at which plugins were loaded to be played since the watcher began (a DAW's scan
   is left out, compat.used), keeps those with no answer yet, and shows a desktop notification
   through the notification portal: "They all work" sends "works" for them, "Not all" opens
   the app's own list, where each can be unticked.

Never while the DAW runs, at most once a day, never to who said yes to everything on the sharing
screen (promised no more questions), and after IGNORED_MAX unanswered ones, never again.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

from . import APP_ID, checkin, compat, paths

SCRIPT = paths.DATA / "after-daw.sh"
CONFIRM_NOW = paths.CONFIG / "confirm-now.json"   # the GUI shows "Do these all work?" with these at its next activation
WAIT = 1800              # seconds a notification waits for a button before it is taken back
GAP = 20 * 3600          # at most one a day
IGNORED_MAX = 3          # unanswered this many times: never again
SHOW = 3                 # names in the notification; the rest are counted
MARK = "# vstenv: after-daw watcher"


def command() -> list[str]:
    """How the watcher, on the host, runs this app's command line."""
    if Path("/.flatpak-info").exists(): return ["flatpak", "run", "--command=vstenv", APP_ID]
    return [sys.executable, "-m", "vstenv"]


def script_text(cmd: list[str] | None = None) -> str:
    run = " ".join(shlex.quote(x) for x in (cmd or command()))
    return f'''#!/bin/sh
{MARK} (written by VST Environment; rewritten on each update)
# $1: the pid of the program that loaded a plugin. One watcher per program; when it ends,
# `vstenv after-daw` decides whether to ask about the plugins it used.
pid=$1
case "$pid" in ''|*[!0-9]*) exit 0;; esac
[ -r "/proc/$pid/stat" ] || exit 0
lock="${{XDG_RUNTIME_DIR:-/tmp}}/vstenv-after-daw-$pid"
mkdir "$lock" 2>/dev/null || exit 0
since=$(date +%s)
by=$(cat "/proc/$pid/comm" 2>/dev/null)
started() {{ sed 's/.*) //' "/proc/$pid/stat" 2>/dev/null | cut -d' ' -f20; }}
start=$(started)
while [ -n "$start" ] && [ "$(started)" = "$start" ]; do sleep 15; done
rmdir "$lock" 2>/dev/null
sleep 5
exec {run} after-daw --since "$since" --by "$by"
'''


def write_script(reporter=None) -> bool:
    """SCRIPT with this app's command line. True when it changed."""
    text = script_text()
    try:
        if SCRIPT.read_text() == text: return False
    except OSError: pass
    SCRIPT.parent.mkdir(parents=True, exist_ok=True)
    paths.write_atomic(SCRIPT, text); SCRIPT.chmod(0o755)
    if reporter is not None: reporter.log(f"after-daw question: {SCRIPT}")
    return True


def items(p, since: float, log_dir: Path | None = None) -> list[dict]:
    """The plugins loaded to be played since `since` that have no answer yet."""
    played = compat.used(log_dir, since=since)
    return [x for x in compat.to_confirm(p, log_dir, vendor_list=[]) if x["format"] != "App" and (x["format"], x["name"].lower()) in played]


def due(found: list[dict], now: float | None = None) -> bool:
    if not found or not compat.can_vote() or compat.logs_enabled() or compat.should_ask(): return False
    d = compat._confirm(); now = time.time() if now is None else now
    try:
        if int(d.get("no", 0)) >= compat.CONFIRM_NO or int(d.get("ignored", 0)) >= IGNORED_MAX: return False
        return now - float(d.get("notified", 0)) >= GAP
    except (TypeError, ValueError): return True


def _note(**kw):
    d = compat._confirm()
    for k, v in kw.items(): d[k] = v(d.get(k, 0)) if callable(v) else v
    try: compat.CONFIRM.parent.mkdir(parents=True, exist_ok=True); paths.write_atomic(compat.CONFIRM, json.dumps(d))
    except OSError: pass


# The program's name as Linux has it (/proc/<pid>/comm, 15 characters at most) -> what people call it.
# Anything else is left out: "java" or a cut-off name helps nobody.
DAWS = (("reaper", "REAPER"), ("bitwig", "Bitwig Studio"), ("ardour", "Ardour"), ("mixbus", "Mixbus"), ("carla", "Carla"),
        ("qtractor", "Qtractor"), ("renoise", "Renoise"), ("zrythm", "Zrythm"), ("lmms", "LMMS"), ("waveform", "Waveform"),
        ("tracktion", "Waveform"), ("stagerig", "StageRig"), ("musescore", "MuseScore"), ("rosegarden", "Rosegarden"),
        ("audacity", "Audacity"), ("hydrogen", "Hydrogen"), ("giada", "Giada"), ("element", "Element"), ("studio-one", "Studio One"))


def daw_name(comm: str) -> str:
    c = comm.strip().lower()
    return next((nice for key, nice in DAWS if c.startswith(key)), "")


def wording(found: list[dict], by: str) -> tuple[str, str]:
    names = [x["name"] for x in found]
    said = ", ".join(names[:SHOW]) + (f" and {len(names) - SHOW} more" if len(names) > SHOW else "")
    where = f" in {daw_name(by)}" if daw_name(by) else ""
    return ("Did your plugins work?",
            f"You used {said}{where}. One click tells other musicians whether they work with VST Environment. No name is attached.")


def notify(title: str, body: str, timeout: float = WAIT, bus=None) -> str:
    """Show the question through the notification portal and wait for a button:
    "works", "check", or "" (no answer in time, or no portal)."""
    from gi.repository import Gio, GLib
    try:
        bus = bus or Gio.bus_get_sync(Gio.BusType.SESSION, None)
        portal = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES, None, "org.freedesktop.portal.Desktop",
                                        "/org/freedesktop/portal/desktop", "org.freedesktop.portal.Notification", None)
    except GLib.Error: return ""
    nid = f"after-daw-{os.getpid()}"; got = {"action": ""}; loop = GLib.MainLoop()
    def on_signal(_proxy, _sender, name, params):
        if name != "ActionInvoked": return
        i, action = params.unpack()[:2]
        if i == nid: got["action"] = action; loop.quit()
    portal.connect("g-signal", on_signal)
    button = lambda label, action: {"label": GLib.Variant("s", label), "action": GLib.Variant("s", action)}
    note = {"title": GLib.Variant("s", title), "body": GLib.Variant("s", body), "default-action": GLib.Variant("s", "check"),
            "buttons": GLib.Variant("aa{sv}", [button("They all work", "works"), button("Not all", "check")])}
    try: portal.call_sync("AddNotification", GLib.Variant("(sa{sv})", (nid, note)), Gio.DBusCallFlags.NONE, 10000, None)
    except GLib.Error: return ""
    GLib.timeout_add_seconds(int(timeout), lambda: (loop.quit(), False)[1])
    loop.run()
    if not got["action"]:
        try: portal.call_sync("RemoveNotification", GLib.Variant("(s)", (nid,)), Gio.DBusCallFlags.NONE, 5000, None)
        except GLib.Error: pass
    return got["action"]


def open_list(found: list[dict]):
    """The app's own "Do these all work?" list, with these: written for the GUI, which is started (or raised)."""
    try:
        CONFIRM_NOW.parent.mkdir(parents=True, exist_ok=True)
        paths.write_atomic(CONFIRM_NOW, json.dumps({"at": int(time.time()), "items": found}))
    except OSError: return
    from . import host
    cmd = ["flatpak", "run", APP_ID] if Path("/.flatpak-info").exists() else [sys.executable, "-m", "vstenv.gui"]
    try: subprocess.Popen(host.wrap(cmd) if host.in_flatpak() else cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError: pass


def take_list(max_age: float = 3600) -> list[dict]:
    """For the GUI: the list a notification asked it to show, once."""
    try: d = json.loads(CONFIRM_NOW.read_text()); CONFIRM_NOW.unlink()
    except (OSError, ValueError): return []
    if not isinstance(d, dict) or time.time() - float(d.get("at", 0)) > max_age: return []
    return [x for x in d.get("items", []) if isinstance(x, dict) and x.get("format") and x.get("name")]


def run(p, since: float, by: str = "", log_dir: Path | None = None, ask=notify) -> str:
    """What `vstenv after-daw` does. Returns what happened, for the log and the tests."""
    found = items(p, since, log_dir)
    if not due(found): return "not due" if found else "nothing to ask"
    checkin.check_in()
    _note(notified=int(time.time())); compat.mark_confirm(shown=True)       # the app's own strip waits its 14 days too
    action = ask(*wording(found, by))
    if action == "works":
        _note(ignored=0)
        try: n = compat.confirm(p, found); return f"works: {n} sent"
        except RuntimeError as e: return f"not sent: {e}"
    if action == "check": _note(ignored=0); open_list(found); return "opened the list"
    _note(ignored=lambda n: int(n) + 1); return "no answer"
