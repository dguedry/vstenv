"""Which Windows plugins load and which vendors' store apps open, shared so
others can see what works, and the logs of what crashed or would not open, so
we can fix it. Both are off until the person says yes: on the one-time screen
(should_ask, answer), under Health, or with `vstenv compat on` / `logs-on`.

Store apps (Native Access, Arturia Software Center, ...): every launch goes
through launchwait.watch_and_resync, which waits for the first window and
calls record_launch with what happened. One that ever showed a window opens;
one that exited without one, or twice showed none in time, fails. They are
sent as format "App" with the vendor module's name, maker and version.

Where it comes from: yabridge's plugin host writes "Preparing to load VST3
plugin at '<path>'" and, once the plugin is up, "Finished initializing
'<path>'". The host launcher keeps a copy of that output in
logs/plugin-host.log (yabridge.py), so a plugin that has ever finished
initializing here loads; one that was tried and never did fails.

What is sent: for each plugin that is still installed, its name (the file's
name, never its folder), its format, its maker and version as the plugin's
own file gives them, and loads or fails; with the app's version, the
distribution's short name and the computer's random number from checkin.py.
The library keeps the newest report per computer and shows a plugin's totals
only once several computers report it. preview() is exactly what would go.

It rides on the daily count, so it is off whenever the count is off.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path

from . import __version__, checkin, crashlog, paths, pe

ON = paths.CONFIG / "compat-on"                  # present: the person turned the report on
SENT = paths.DATA / "compat-sent.json"           # {"hash": what was sent, "day": when, "at": epoch seconds}
CACHE = paths.DATA / "compat-cache.json"         # maker and version per plugin file, by size and time
LOGS = ("plugin-host.log.1", "plugin-host.log")  # oldest first
RESEND_DAYS = 7          # unchanged reports are sent again this often, so the library keeps counting this computer
RESEND_MINUTES = 11      # a changed report replaces the last one at most this often (the library allows every 10)
SETTLE = 600             # a plugin still loading this many seconds after its last try has not failed yet
FORMATS = ("VST2", "VST3", "CLAP", "App")
LAUNCHES = paths.DATA / "launches.json"          # {exe name: {"window": n, "exited": n, "timeout": n}}
# Present: the one-time screen was answered, "yes" or "no". The name carries the question's number: 3 asks
# about the logs too and wants an answer (0.1.276); the one-line question before it was easy to miss,
# and 8 of 44 computers shared. Whatever the answer, it is not asked again.
ASKED = paths.CONFIG / "compat-asked-3"
LOGS_ON = paths.CONFIG / "problem-logs-on"       # present: the log of what crashed or would not open is sent without asking
LOGS_SENT = paths.DATA / "problem-logs-sent.json"   # {"App:name": app version it was sent from}
VOTES = paths.CONFIG / "compat-votes.json"       # what this person said: {"VST3:name": {"verdict", "problem"}}
ASK_AFTER = 3            # "Works?" is offered once a plugin loaded this many times (a DAW's scan loads it unused)
APP_ASK_AFTER = 1        # a store app: opening it is already using it

def ask_after(fmt: str) -> int:
    return APP_ASK_AFTER if fmt == "App" else ASK_AFTER
PROBLEMS = {"no-sound": "No sound", "display": "Its window draws wrong", "licence": "Licence or sign-in fails",
            "crash": "Crashes while in use", "other": "Something else"}
# One more question per problem, asked beside the log, and never needed to send it. "The licence fails" or "it
# draws wrong" alone cannot be looked into; which of these it is usually says where to look.
# {problem: (the question, the answers to pick from, what to type)}
FOLLOW_UPS = {
    "no-sound": ("When is there no sound?", ("Never any sound", "It stops after a while", "It crackles or drops out", "Only some presets are silent"),
                 "Anything else? Which preset?"),
    "display": ("What does its window look like?", ("Black, white or empty", "Cut off or the wrong size", "Flickers or smears", "It looks right, but clicks or menus do not work"),
                "Anything else? Which part of it?"),
    "licence": ("What happens when you sign in or activate?", ("The sign-in page does not open", "It signs in, then asks again", "It says it is not activated", "It shows an error message"),
                "What does the message say?"),
    "crash": ("When does it crash?", ("As it opens", "When I click or change something", "While it plays", "When I close it or save"),
              "What did you do just before?"),
}
NOTE_MAX = 200


def note_of(picked: str, typed: str) -> str:
    """The answer to a follow-up as one line: what was picked, then what was typed."""
    return ": ".join(x for x in (picked.strip(), " ".join(typed.split())) if x)[:NOTE_MAX]


_HEADER = re.compile(r"^== (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) pid ")
_PREPARING = re.compile(r"Preparing to load (VST2|VST3|CLAP) plugin at '(.+)'\s*$")
_FINISHED = re.compile(r"Finished initializing '(.+)'\s*$")


def enabled() -> bool:
    return ON.exists() and checkin.enabled()


def set_enabled(on: bool):
    if on:
        ON.parent.mkdir(parents=True, exist_ok=True)
        ON.write_text("Which plugins load is shared (Health > Share which plugins load).\n")
    else:
        try: ON.unlink()
        except OSError: pass


def _seen(log_dir: Path) -> dict[str, dict]:
    """Every plugin path the hosts tried: {path: {"format", "loaded", "loads", "last", "times" (of its
    loads), "pending" (the newest try has not finished)}}."""
    out: dict[str, dict] = {}
    when = 0.0
    for name in LOGS:
        try: f = open(log_dir / name, encoding="utf-8", errors="replace")
        except OSError: continue
        with f:
            for line in f:
                if line.startswith("== "):
                    m = _HEADER.match(line)
                    if m:
                        try: when = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
                        except ValueError: pass
                    continue
                if "Preparing to load" in line:
                    m = _PREPARING.search(line)
                    if m:
                        e = out.setdefault(m.group(2), {"format": m.group(1), "loaded": False, "loads": 0, "last": 0.0, "times": []})
                        e["last"] = max(e["last"], when); e["pending"] = True
                elif "Finished initializing" in line:
                    m = _FINISHED.search(line)
                    if m and m.group(1) in out:
                        e = out[m.group(1)]; e["loaded"] = True; e["loads"] += 1; e["pending"] = False; e["times"].append(when)
    return out


def _name(path: str, fmt: str) -> str:
    """The plugin as people know it: a VST3 bundle's or a file's name, without its folder or extension."""
    parts = Path(path).parts
    ext = {"VST3": ".vst3", "CLAP": ".clap", "VST2": ".dll"}[fmt]
    for part in parts:                                  # the outermost .vst3 is the bundle
        if part.lower().endswith(ext): return part[: -len(ext)]
    return Path(path).stem


def _about(f: Path, cache: dict) -> tuple[str, str]:
    """(maker, version) from the plugin file's version resource, kept by size and time."""
    try: st = f.stat()
    except OSError: return "", ""
    key, stamp = str(f), f"{st.st_size}:{int(st.st_mtime)}"
    hit = cache.get(key)
    if isinstance(hit, list) and len(hit) == 3 and hit[0] == stamp: return hit[1], hit[2]
    vendor = pe.strings(f).get("CompanyName", "")
    version = pe.version(f) or ""
    cache[key] = [stamp, vendor, version]
    return vendor, version


def _clean(s: str, n: int) -> str:
    s = " ".join("".join(c if c.isprintable() else " " for c in s).split())
    return s if len(s) <= n and "/" not in s and "\\" not in s else ""


def plugins(p, log_dir: Path | None = None, now: float | None = None) -> list[dict]:
    """What the report says: plugins still installed in the prefix that a host tried,
    loads or fails, sorted by name."""
    log_dir = log_dir or paths.LOGS
    now = time.time() if now is None else now
    drive_c = str(p.drive_c.resolve()) + "/"
    try: cache = json.loads(CACHE.read_text())
    except (OSError, ValueError): cache = {}
    if not isinstance(cache, dict): cache = {}
    by_name: dict[tuple, dict] = {}
    for path, e in _seen(log_dir).items():
        f = Path(path)
        try: real = str(f.resolve())
        except OSError: continue
        if not real.startswith(drive_c) or not f.is_file(): continue      # another prefix's, or removed since
        if not e["loaded"] and now - e["last"] < SETTLE: continue        # may still be loading
        name = _clean(_name(path, e["format"]), 80)
        if not name: continue
        vendor, version = _about(f, cache)
        entry = {"name": name, "format": e["format"], "vendor": _clean(vendor, 60), "version": _clean(version, 30),
                 "status": "loads" if e["loaded"] else "fails"}
        old = by_name.get((e["format"], name.lower()))
        if old is None or (entry["status"] == "loads" and old["status"] != "loads"): by_name[(e["format"], name.lower())] = entry
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps({k: v for k, v in cache.items() if Path(k).exists()}))
    except OSError: pass
    return sorted(by_name.values(), key=lambda x: (x["name"].lower(), x["format"]))


def record_launch(exe_names, outcome: str) -> bool:
    """What launchwait saw after a launch: 'window', 'exited' or 'timeout' ('unknown' is not kept).
    True when this outcome is new for the app, so the report may have changed."""
    if outcome not in ("window", "exited", "timeout"): return False
    try: d = json.loads(LAUNCHES.read_text())
    except (OSError, ValueError): d = {}
    if not isinstance(d, dict): d = {}
    new = False
    for x in exe_names:
        if not x: continue
        e = d.setdefault(x.lower(), {})
        if isinstance(e, dict):
            new = new or not e.get(outcome)
            e[outcome] = int(e.get(outcome, 0)) + 1
            e["last"] = outcome; e["at"] = int(time.time())        # for failures()
    try:
        LAUNCHES.parent.mkdir(parents=True, exist_ok=True)
        paths.write_atomic(LAUNCHES, json.dumps(d))
    except OSError: return False
    return new


def apps(p, vendor_list=None) -> list[dict]:
    """The vendors' store apps that are installed and were started through this app: opens or fails."""
    try: d = json.loads(LAUNCHES.read_text())
    except (OSError, ValueError): return []
    if not isinstance(d, dict): return []
    if vendor_list is None:
        from . import vendors
        vendor_list = vendors.all()
    out = []
    for v in vendor_list:
        try:
            if not v.manager_name or not v.manager_installed(p): continue
            seen = [d.get(x.lower()) for x in v.manager_exe_names()]
            seen = [e for e in seen if isinstance(e, dict)]
            if not seen: continue
            window = sum(int(e.get("window", 0)) for e in seen)
            bad = sum(int(e.get("exited", 0)) for e in seen) >= 1 or sum(int(e.get("timeout", 0)) for e in seen) >= 2
            if not window and not bad: continue
            name = _clean(v.manager_name, 80)
            if name: out.append({"name": name, "format": "App", "vendor": _clean(v.name or "", 60),
                                 "version": _clean(v.manager_version(p) or "", 30), "status": "opens" if window else "fails"})
        except Exception: continue
    return sorted(out, key=lambda x: x["name"].lower())


def payload(p, log_dir: Path | None = None, vendor_list=None) -> dict:
    return {"v": __version__, "distro": checkin.distro(), "plugins": plugins(p, log_dir) + apps(p, vendor_list)}


def logs_enabled() -> bool:
    return LOGS_ON.exists() and checkin.enabled()


def set_logs_enabled(on: bool):
    if on:
        LOGS_ON.parent.mkdir(parents=True, exist_ok=True)
        LOGS_ON.write_text("The log of a plugin or program that crashed or would not open is sent (Health > Send the log when something fails).\n")
    else: LOGS_ON.unlink(missing_ok=True)


def should_ask() -> bool:
    """The one-time screen: not answered yet, and not both on already. Who turned the update check
    off has said no to anything being sent, and is not asked."""
    return not ASKED.exists() and checkin.enabled() and not (enabled() and logs_enabled())


def answer(what: str):
    """What the person picked on it: "all", "list" (which plugins work, no logs) or "no". Nothing
    that was on goes off; who shared the plugin list before was only asked about the logs."""
    if what in ("all", "list"): set_enabled(True)
    if what == "all": set_logs_enabled(True)
    mark_asked(what)


def mark_asked(what: str = "no"):
    try:
        ASKED.parent.mkdir(parents=True, exist_ok=True)
        ASKED.write_text(what + "\n")
    except OSError: pass


WHAT_IS_SENT = """WHEN SOMETHING CRASHES OR WILL NOT OPEN
(only if you let the logs be sent)

Its log: what Wine wrote while it ran, the log files the program
or its maker's installer wrote, and facts about this computer:
versions of Linux, Wine, graphics and sound, screens, memory and
disk space. Also which version of the plugin or program it is,
whether a file it needs is missing, and, if it got stuck, what it
was doing: its windows (a title that names a file is left out),
the other Windows programs running, what it was waiting on, and
the internet addresses it was connecting to.

Taken out first: your user name, this computer's name, folders in
your home, email addresses, serial numbers and sign-in tokens, as
far as they can be recognised. Only the people who work on VST
Environment can read it. It is deleted after 90 days.

ONCE A DAY, AND WHEN SOMETHING NEW IS INSTALLED

"""

def preview(p, log_dir: Path | None = None, vendor_list=None) -> str:
    """The report in words, exactly what would be sent (the computer's random number aside)."""
    d = payload(p, log_dir, vendor_list)
    def row(x): return (f"  {x['status']:5}  {x['format']:4}  {x['name']}"
                        + (f"  ({', '.join(y for y in (x['vendor'], x['version']) if y)})" if x['vendor'] or x['version'] else ""))
    plugs = [x for x in d["plugins"] if x["format"] != "App"]
    apps_ = [x for x in d["plugins"] if x["format"] == "App"]
    out = [f"VST Environment {d['v']} on {d['distro']},", "and a random number made on this computer.", "",
           f"{len(plugs)} plugin(s):"] + ([row(x) for x in plugs] or ["  none yet: a plugin is listed once a DAW has tried to load it"])
    out += ["", f"{len(apps_)} store app(s):"] + ([row(x) for x in apps_] or ["  none yet: an app is listed once it was started here"])
    return "\n".join(out)


def _sent() -> dict:
    try: s = json.loads(SENT.read_text())
    except (OSError, ValueError): s = {}
    return s if isinstance(s, dict) else {}


def report(p, timeout: float = 20, log_dir: Path | None = None) -> bool:
    """Send the report when it is on, the computer is counted, and the report changed
    (or a week passed). Called at start, hourly, and when an app first opens or
    fails: a changed report goes the same day (a store app opened after the
    morning's report), at most every RESEND_MINUTES. True when the library kept
    it. Quiet on any failure."""
    if p is None or not enabled(): return False
    install = checkin._state().get("id", "")
    if not install: return False                         # not counted yet: the library would refuse it
    try: d = payload(p, log_dir)
    except Exception: return False
    if not d["plugins"]: return False
    digest = hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()
    s, today = _sent(), checkin._today()
    if s.get("day") == today:
        if s.get("hash") == digest: return False
        try: last = float(s.get("at", 0))
        except (TypeError, ValueError): last = 0
        if time.time() - last < RESEND_MINUTES * 60: return False
    elif s.get("hash") == digest:
        try:
            if time.time() - time.mktime(time.strptime(s.get("day", ""), "%Y-%m-%d")) < RESEND_DAYS * 86400: return False
        except ValueError: pass
    from . import library
    try: library.request("POST", "/compat", {"id": install, **d}, auth=False, timeout=timeout)
    except Exception: return False
    try:
        SENT.parent.mkdir(parents=True, exist_ok=True)
        SENT.write_text(json.dumps({"hash": digest, "day": today, "at": time.time()}))
    except OSError: pass
    return True


# --- what the person says: works, or what is wrong (no sign-in; the library ties it to the computer's number) ---
def item_of(bridged_name: str) -> tuple[str, str] | None:
    """(format, name) for a row of the Plugins page's bridged list ("Dexed.clap" -> ("CLAP", "Dexed"))."""
    p = Path(bridged_name)
    fmt = {".vst3": "VST3", ".clap": "CLAP", ".dll": "VST2"}.get(p.suffix.lower())
    name = _clean(p.stem, 80)
    return (fmt, name) if fmt and name else None


def use_counts(log_dir: Path | None = None) -> dict[tuple[str, str], int]:
    """How often each plugin finished loading and each app showed its window: {(format, lower name): n}."""
    out: dict[tuple[str, str], int] = {}
    for path, e in _seen(log_dir or paths.LOGS).items():
        k = (e["format"], _name(path, e["format"]).lower())
        out[k] = out.get(k, 0) + e["loads"]
    out.update(app_use_counts())
    return out


def app_use_counts() -> dict[tuple[str, str], int]:
    """How often each store app was started (opened, or would not open): {("App", lower name): n}. Cheap (one small
    file), so the Works? buttons on store apps can be redrawn right after a launch."""
    out: dict[tuple[str, str], int] = {}
    try: d = json.loads(LAUNCHES.read_text())
    except (OSError, ValueError): d = {}
    if isinstance(d, dict):
        from . import vendors
        for v in vendors.all():
            if not v.manager_name: continue
            n = sum(int(d[x.lower()].get(k, 0)) for x in v.manager_exe_names() if isinstance(d.get(x.lower()), dict)
                    for k in ("window", "exited", "timeout"))
            if n: out[("App", v.manager_name.lower())] = n
    return out


_VERSION_TAIL = re.compile(r"(\s+(version|v)\s*[\d.]+|\s+\d+(\.\d+)+)\s*$", re.I)

def app_name(name: str) -> str:
    """A program's name for its Works? answer, without a version number at the end
    ("SINE Player version 1.4.3.1640" -> "SINE Player"), so an update keeps the answer.
    A number that is part of the name stays ("Cubase 14")."""
    return _VERSION_TAIL.sub("", name).strip() or name


def app_exes(p, only=None) -> dict[str, tuple]:
    """Programs by their Works? names with their exe files, for failures(); `only`: those that start one of these."""
    from . import programs, vendors
    out = {v.manager_name: tuple(v.manager_exe_names()) for v in vendors.with_manager() if v.manager_name}
    known = {x.lower() for xs in out.values() for x in xs if x}
    for x in programs.installed(p):
        exe = x.exe.rsplit("\\", 1)[-1] if x.exe else ""
        if exe and not x.background and exe.lower() not in known: out.setdefault(app_name(x.name), (exe,))
    if only is None: return out
    want = {x.lower() for x in only if x}
    return {n: xs for n, xs in out.items() if want & {x.lower() for x in xs if x}}


def exe_use_counts(app_exes: dict[str, str]) -> dict[tuple[str, str], int]:
    """How often each program showed its window, for any program started through this app
    (launches.json), whether its window showed or not: {Works? name: its exe file name} in,
    {("App", lower name): n} out."""
    out: dict[tuple[str, str], int] = {}
    try: d = json.loads(LAUNCHES.read_text())
    except (OSError, ValueError): d = {}
    if not isinstance(d, dict): return out
    for name, exe in app_exes.items():
        e = d.get((exe or "").lower())
        n = sum(int(e.get(k, 0)) for k in ("window", "exited", "timeout")) if isinstance(e, dict) else 0   # one that would not open is the most worth asking about
        if n: out[("App", name.lower())] = n
    return out


_json_cache: dict[str, tuple] = {}

def _read_json(path: Path):
    """A small JSON file, parsed once per change of the file (size and time): the Works?
    buttons ask for the votes and the fixes once per row, on every redraw."""
    try: st = path.stat(); stamp = (st.st_mtime_ns, st.st_size)
    except OSError: _json_cache.pop(str(path), None); return None
    hit = _json_cache.get(str(path))
    if hit and hit[0] == stamp: return hit[1]
    try: d = json.loads(path.read_text())
    except (OSError, ValueError): d = None
    _json_cache[str(path)] = (stamp, d)
    return d

def _votes() -> dict:
    d = _read_json(VOTES)
    return dict(d) if isinstance(d, dict) else {}


def my_vote(fmt: str, name: str) -> dict | None:
    v = _votes().get(f"{fmt}:{name.lower()}")
    return v if isinstance(v, dict) else None


# ---- "Do these all work?": one answer for everything that was used (GUI, Plugins page) ----
CONFIRM = paths.CONFIG / "confirm-asked.json"    # {"last": when it was shown, "no": times "Not now", "skip": ["VST3:name", ...]}
CONFIRM_MIN = 3          # ask when at least this many used items have no answer
CONFIRM_DAYS = 14        # and not more often than this
CONFIRM_NO = 2           # "Not now" this many times: never again
CONFIRM_MAX = 60         # items in one question
SESSION_GAP = 60         # loads less than this many seconds apart belong together
SCAN_SIZE = 8            # this many different plugins together is a DAW looking for plugins, not somebody playing

def used(log_dir: Path | None = None, since: float = 0) -> set[tuple[str, str]]:
    """(format, lower name) of the plugins that were loaded to be used (at or after `since`). A DAW's
    scan loads every plugin within seconds and says nothing about whether one works (14 to 54 at a
    time here, where real sessions load one or two); those loads are left out."""
    loads = sorted((t, e["format"], _name(path, e["format"]).lower())
                   for path, e in _seen(log_dir or paths.LOGS).items() for t in e["times"] if t >= since)
    out: set[tuple[str, str]] = set(); group: set[tuple[str, str]] = set(); last = None
    for t, fmt, name in loads + [(float("inf"), "", "")]:
        if last is not None and t - last >= SESSION_GAP:
            if len(group) < SCAN_SIZE: out |= group
            group = set()
        if name: group.add((fmt, name))
        last = t
    return out


def _confirm() -> dict:
    d = _read_json(CONFIRM)
    return dict(d) if isinstance(d, dict) else {}


def to_confirm(p, log_dir: Path | None = None, vendor_list=None) -> list[dict]:
    """What "do these all work?" lists: the plugins that were used and the store apps that open,
    with no answer yet and not left unticked before."""
    if p is None: return []
    skip, played = set(_confirm().get("skip", [])), used(log_dir)
    out = [x for x in plugins(p, log_dir) if x["status"] == "loads" and (x["format"], x["name"].lower()) in played]
    out += [x for x in apps(p, vendor_list) if x["status"] == "opens"]
    # a WaveShell is the file that holds every Waves plugin: nobody knows it by that name
    return [x for x in out if not x["name"].lower().startswith("waveshell") and not my_vote(x["format"], x["name"]) and f"{x['format']}:{x['name'].lower()}" not in skip][:CONFIRM_MAX]


def confirm_due(items: list[dict], now: float | None = None) -> bool:
    """Whether to show the question now."""
    if not can_vote() or len(items) < CONFIRM_MIN: return False
    d = _confirm(); now = time.time() if now is None else now
    try:
        if now - ASKED.stat().st_mtime < 86400: return False     # the sharing question was today: one question a day
    except OSError: pass
    try: return int(d.get("no", 0)) < CONFIRM_NO and now - float(d.get("last", 0)) >= CONFIRM_DAYS * 86400
    except (TypeError, ValueError): return True


def mark_confirm(shown: bool = False, no: bool = False, skip=()):
    d = _confirm()
    if shown: d["last"] = int(time.time())
    if no: d["no"] = int(d.get("no", 0)) + 1
    if skip: d["skip"] = sorted({*d.get("skip", []), *(f"{x['format']}:{x['name'].lower()}" for x in skip)})
    try: CONFIRM.parent.mkdir(parents=True, exist_ok=True); paths.write_atomic(CONFIRM, json.dumps(d))
    except OSError: pass


def confirm(p, works: list[dict], rest: list[dict] = ()) -> int:
    """"Works" for each of these; the unticked rest is never read as "does not work", only not asked
    about here again. Returns how many went. Raises RuntimeError when the first one cannot be sent."""
    done = 0
    for x in works:
        try: vote(p, x["format"], x["name"], "works", vendor=x.get("vendor", ""), version=x.get("version", ""))
        except RuntimeError:
            if not done: raise
            break
        done += 1
    mark_confirm(skip=rest)
    return done


# ---- "Tell us about this": something would not open or load ----
OFFERED = paths.CONFIG / "failure-offers.json"   # {"App:name": app version it was offered in}
VERSION_SINCE = paths.DATA / "version-since.json"  # {"v": this app version, "at": when it first ran}

def version_since(now: float | None = None) -> float:
    """When this app version first ran here. A failure from before it happened on the old version:
    after an update it is neither offered nor sent as this one's (try it again first)."""
    d = _read_json(VERSION_SINCE)
    if isinstance(d, dict) and d.get("v") == __version__ and isinstance(d.get("at"), (int, float)): return float(d["at"])
    at = time.time() if now is None else now
    try: VERSION_SINCE.parent.mkdir(parents=True, exist_ok=True); paths.write_atomic(VERSION_SINCE, json.dumps({"v": __version__, "at": at}))
    except OSError: pass
    return at
FRESH = 86400            # only what failed in the last day

def failures(p, app_exes: dict[str, tuple], log_dir: Path | None = None, now: float | None = None,
             fresh: float = FRESH, done: Path | None = None) -> list[dict]:
    """What just failed and is not in `done` for this version (default: what was offered), newest first: {"format", "name",
    "what" (a sentence), "exe"}. app_exes: the programs' Works? names and their exe files.
    An app: it exited without a window, or never showed one in time. A plugin: its newest
    load did not finish."""
    now = time.time() if now is None else now; out = []
    try: d = json.loads(LAUNCHES.read_text())
    except (OSError, ValueError): d = {}
    for name, exes in app_exes.items():
        seen = [e for x in exes if x and isinstance(e := (d.get(x.lower()) if isinstance(d, dict) else None), dict) and e.get("at")]
        if not seen:                # where the desktop does not list its windows nothing is recorded, but a crash is in the log
            seen = [{"last": "window", "at": 0}]
        e = max(seen, key=lambda e: e["at"])
        if e.get("last") == "exited": what = f"{name} closed without opening a window"
        elif e.get("last") == "timeout" and not e.get("window"): what = f"{name} did not open a window"     # one that has opened may only be slow
        elif e.get("last") == "window":                  # it opened: did it crash later?
            hit = next((at for x in exes if x and (at := _program_crashed(x, log_dir or paths.LOGS))), 0)
            if not hit: continue
            out.append({"format": "App", "name": name, "what": f"{name} crashed", "at": hit, "exe": next((x for x in exes if x), None)}); continue
        else: continue
        out.append({"format": "App", "name": name, "what": what, "at": e["at"], "exe": next((x for x in exes if x), None)})
    if p is not None:
        root = str(p.drive_c.resolve()) + "/"
        crashed = [m for _, m in _crashes(log_dir or paths.LOGS)]
        for path, e in _seen(log_dir or paths.LOGS).items():
            crash = any(crashlog.names_module(m, Path(path).name) for m in crashed)
            if not crash and (not e.get("pending") or now - e["last"] < SETTLE): continue
            try: here = str(Path(path).resolve()).startswith(root) and Path(path).is_file()
            except OSError: here = False
            name = _clean(_name(path, e["format"]), 80)
            if here and name: out.append({"format": e["format"], "name": name, "what": f"{name} ({e['format']}) " + ("crashed" if crash else "did not finish loading"), "at": e["last"], "exe": None})
    offered = _read_json(done or OFFERED); offered = offered if isinstance(offered, dict) else {}
    since = version_since()
    def wanted(x):
        mine = my_vote(x["format"], x["name"])
        return (now - x["at"] < fresh and x["at"] >= since and offered.get(f"{x['format']}:{x['name'].lower()}") != __version__
                and not (mine and mine.get("verdict") == "broken"))
    return sorted((x for x in out if wanted(x)), key=lambda x: -x["at"]) if can_vote() else []


def _program_crashed(exe: str, log_dir: Path) -> float:
    """When this program's last start ended in a crash after its window had opened; 0 when it did
    not. A helper of it that crashed while the program went on, or an ordinary exit, is not one."""
    from . import programs
    f = log_dir / programs.program_log_name(exe)
    try: text = f.read_text(encoding="utf-8", errors="replace")[-LOG_LIMIT:]; at = f.stat().st_mtime
    except OSError: return 0
    end = re.search(r"^== ended after \d+ s, exit code (-?\d+)", text, re.M)
    if not end or end.group(1) == "0": return 0
    return at if "\nX Error of failed request" in text or any(crashlog.names_module(m, exe.rsplit("\\", 1)[-1]) for _, m in crashlog.dumps(text)) else 0


def mark_offered(x: dict, f: Path | None = None, done: bool = True):
    f = f or OFFERED; d = _read_json(f); d = dict(d) if isinstance(d, dict) else {}; k = f"{x['format']}:{x['name'].lower()}"
    if done: d[k] = __version__
    else: d.pop(k, None)
    try: f.parent.mkdir(parents=True, exist_ok=True); paths.write_atomic(f, json.dumps(d))
    except OSError: pass


LOGS_FRESH = 7 * 86400   # the app may not be open on the day a plugin crashed in the DAW
LOGS_AT_ONCE = 5
_sending = threading.Lock()

def send_failures(p, app_exes: dict[str, tuple], log_dir: Path | None = None, timeout: float = 30) -> list[dict]:
    """For who said yes: the logs of what crashed or would not open go out by themselves, each item
    once per app version. Returns what went. Never raises: nothing here is worth a message."""
    if p is None or not logs_enabled() or not _sending.acquire(blocking=False): return []
    out = []
    try:
        if update_first(p) is not None: return []      # the library refuses them too: after the update, a new failure is sent
        from . import library
        for x in failures(p, app_exes, log_dir, fresh=LOGS_FRESH, done=LOGS_SENT)[:LOGS_AT_ONCE]:
            mark_offered(x, LOGS_SENT)                  # before it goes: the launcher's process looks at the same time
            try:
                checkin.check_in(); install = checkin._state().get("id", "")
                if not install: raise RuntimeError("not counted yet")
                log = problem_log(p, x["format"], x["name"], exe=x.get("exe"), log_dir=log_dir)
                if not logs_enabled(): raise RuntimeError("turned off meanwhile")
                library.request("POST", "/compat/log", {"id": install, "v": __version__, "distro": checkin.distro(), "format": x["format"], "name": x["name"],
                                                        "what": x["what"].removeprefix(x["name"]).strip()[:120], "log": log[-LOG_LIMIT:]}, auth=False, timeout=timeout)
            except Exception as e:
                if getattr(e, "status", 0) in (400, 413): continue      # refused for what it is: trying it again would hold up the others for ever
                mark_offered(x, LOGS_SENT, done=False); break      # no connection, or enough for today: the next look tries again
            mark_offered(x); out.append(x)
    except Exception: pass
    finally: _sending.release()
    return out


# ---- fixes.json: what was fixed (and in which version) or is a known problem ----
FIXES = Path(__file__).with_name("fixes.json")

def _ver(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:4])

def fixes() -> list[dict]:
    d = _read_json(FIXES)
    if not isinstance(d, dict) or not isinstance(d.get("fixes"), list): return []
    return [f for f in d.get("fixes", []) if isinstance(f, dict) and f.get("names") and f.get("status") in ("fixed", "known")]

def fix_for(fmt: str, name: str) -> dict | None:
    """The newest entry about this plugin (or store app) in fixes.json; None when there is none."""
    found = [f for f in fixes() if name.lower() in (n.lower() for n in f["names"])
             and (not f.get("formats") or fmt.upper() in (x.upper() for x in f["formats"]))]
    return max(found, key=lambda f: (f["status"] == "fixed", _ver(f.get("fixed_in", ""))), default=None)

def ask_again(fmt: str, name: str) -> dict | None:
    """The fix to mention when this person said it does not work before a fix that this
    version already has: Works? asks them once more."""
    mine, f = my_vote(fmt, name), fix_for(fmt, name)
    if not mine or mine.get("verdict") != "broken" or not f or f["status"] != "fixed": return None
    shipped = _ver(f.get("fixed_in", ""))
    return f if shipped and _ver(mine.get("v", "0")) < shipped <= _ver(__version__) else None


def can_vote() -> bool:
    """Votes need the computer to be counted (the library checks its number)."""
    return checkin.enabled()


LOG_LIMIT = 60000        # characters of a plugin's log that may go with a "does not work" answer: the end, where the trouble is
LOG_SECTIONS = 3         # its last few starts
_SECTION = re.compile(r"^== \S+ \S+ pid \d+: (VST2|VST3|CLAP) (.+)$")
# After the plugin's path come the socket and the DAW's pid. The socket is named after the plugin, so it
# has spaces when the plugin has ("/run/user/1000/yabridge-Kontakt 8-3456JLMT 213010"): cutting one word
# off left half of it on the path, and until 0.1.330 every such plugin's log went out empty.
_SOCKET = re.compile(r" (?:/\S*/yabridge-[^/]*|\S+) \d+$")

def _section_path(rest: str) -> str:
    """The plugin's path from a host log's header (_SECTION's second part)."""
    return _SOCKET.sub("", rest)

def crash_log(fmt: str, name: str, log_dir: Path | None = None, exe: str | None = None, p=None) -> str:
    """What the plugin hosts wrote the last few times they loaded this plugin, with the person's
    name, folders, e-mail addresses and serials removed (report.scrub): what a "does not work" answer
    may carry, if the person says so. For a program ("App"), what Wine wrote the last two times it was
    started from `exe` (programs.program_log). '' when there is no log."""
    log_dir = log_dir or paths.LOGS
    if fmt == "App":
        if not exe: return ""
        from . import programs
        base = programs.program_log_name(exe); parts = []; since = None
        for f in (base + ".1", base):                    # the launch before, then the last one
            try:
                text = (log_dir / f).read_text(encoding="utf-8", errors="replace")[-10 * LOG_LIMIT:]
                parts.append(f"== {f}\n" + crashlog.condense(text))
                if since is None: since = _run_start(log_dir / f, text)
            except OSError: continue
        if not parts: return ""
        if p is not None:
            # a helper it started (a plugin scanner) crashed with its output going to the program or nowhere:
            # the report reached only the crash folder (tools/crashout)
            own = "".join(parts)
            for when, who, text in crashlog.reports_for(p, exe, since or 0)[-3:]:
                itself = who == exe.replace("/", "\\").rsplit("\\", 1)[-1].lower()
                if itself and "Backtrace:" in own: continue          # already in its own log
                head = "its crash report, kept apart" if itself else f"crash report of {who}, which it started"
                parts.append(f"\n== {head} ({_ago(when)})\n" + crashlog.condense(text)[:LOG_LIMIT // 3])
        from . import report
        text = report.scrub("".join(parts))
        return "".join(c if c.isprintable() or c in "\n\t" else " " for c in text)[-LOG_LIMIT:]
    if fmt not in ("VST2", "VST3", "CLAP"): return ""
    sections: list[list[str]] = []
    for f in LOGS:
        try: fh = open(log_dir / f, encoding="utf-8", errors="replace")
        except OSError: continue
        with fh:
            cur = None
            for line in fh:
                if line.startswith("== "):
                    m = _SECTION.match(line.rstrip("\n"))
                    cur = None
                    if m and m.group(1) == fmt:
                        path = _section_path(m.group(2))
                        try: mine = _name(path, fmt).lower() == name.lower()
                        except Exception: mine = False
                        if mine:
                            cur = [line]; sections.append(cur); del sections[:-LOG_SECTIONS]
                    continue
                if cur is not None:
                    cur.append(line)
                    if len(cur) > 6000: cur[60:3000] = ["...\n"]       # a long run: how it began and how it ended
    if not sections: return ""
    from . import report
    text = "".join("".join(x) for x in sections)
    # Plugins open at the same time write to one file, so this one's crash can stand under another's header
    stray = [d for d, mods in _crashes(log_dir) if crashlog.names_module(mods, name) and d not in text]
    if stray: text += "\n== its crash report, from among another plugin's lines\n" + stray[-1]
    text = report.scrub(crashlog.condense(text))
    text = "".join(c if c.isprintable() or c in "\n\t" else " " for c in text)
    return text[-LOG_LIMIT:]

def _run_start(f: Path, text: str) -> float:
    """When the launch that wrote this program log began: its last write less how long it ran,
    0 when it has not ended: still running, its start is unknown (the crash folder keeps 30 days)."""
    try: mtime = f.stat().st_mtime
    except OSError: return 0
    m = None
    for m in re.finditer(r"^== ended after (\d+) s", text, re.M): pass
    return mtime - int(m.group(1)) - 5 if m else 0

def _crashes(log_dir: Path) -> list[tuple[str, set[str]]]:
    """Wine's crash reports in the plugin hosts' logs, oldest first: (report, the vendor's modules loaded then)."""
    out = []
    for f in LOGS:
        try: out += crashlog.dumps((log_dir / f).read_text(encoding="utf-8", errors="replace"))
        except OSError: continue
    return out

SNAP_LIMIT = 6000         # characters of the snapshots of it while it was stuck (diag.py)
CONTEXT_LIMIT = 8000      # characters of the setup facts at the head of a "does not work" log; the item's own log gets the rest

def _ago(t: float) -> str: return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))

def _launch_words(exe: str | None) -> str:
    """What became of a program's starts: "window 4, exited 1; last: exited at ..."."""
    d = _read_json(LAUNCHES); e = d.get((exe or "").rsplit("\\", 1)[-1].lower()) if isinstance(d, dict) else None
    if not isinstance(e, dict): return ""
    words = {"window": "opened a window", "exited": "ended without a window", "timeout": "no window in 30 s"}
    return (", ".join(f"{w} {e[k]}x" for k, w in words.items() if e.get(k))
            + (f"; last: {words.get(e.get('last'), '?')}, {_ago(e['at'])}" if e.get("at") else ""))

def _load_words(fmt: str, name: str, log_dir: Path) -> str:
    """The same for a plugin."""
    mine = [e for path, e in _seen(log_dir).items() if e["format"] == fmt and _name(path, fmt).lower() == name.lower()]
    if not mine: return "never loaded"
    e = max(mine, key=lambda e: e["last"]); n = sum(crashlog.names_module(m, name) for _, m in _crashes(log_dir))
    return (f"finished {e['loads']}x; last {_ago(e['last'])}, {'NOT finished' if e['pending'] else 'finished'}"
            + (f"; {n} crash report{'s' if n != 1 else ''} with it loaded" if n else ""))

def _tail_lines(text: str, limit: int) -> str:
    return text if len(text) <= limit else "...\n" + text[-limit:].split("\n", 1)[-1]

def problem_context(p, fmt: str, name: str, exe: str | None = None, log_dir: Path | None = None) -> str:
    """The facts every "does not work" needs, so nobody has to ask for them: versions, the Wine
    fixes in place, graphics, audio, the session, what was changed for this item, related
    installs, and what the last update pass could not do. No Wine call: Wine may be what is
    stuck, and the answer must not wait on it."""
    import os, platform
    from . import host, wine as wine_mod
    log_dir = log_dir or paths.LOGS
    out = []; w = out.append
    def fact(label, fn):
        try: w(f"{label:<14}{fn()}")
        except Exception as e: w(f"{label:<14}(unknown: {str(e)[:60]})")
    w(f"== {fmt} {name}" + (f" ({exe.rsplit(chr(92), 1)[-1]})" if exe else ""))
    fact("vstenv", lambda: f"{__version__}{' (Flatpak)' if host.in_flatpak() else ''}")
    if fmt == "App": fact("last starts", lambda: _launch_words(exe) or "none from VST Environment")
    else: fact("loads", lambda: _load_words(fmt, name, log_dir))
    fact("system", lambda: f"{checkin.distro_name()}, kernel {platform.release()}")
    def room():
        import shutil
        mem = re.search(r"MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text()); at = p.path if p is not None else paths.DATA
        return f"{int(mem.group(1)) / 1048576:.0f} GB memory, {shutil.disk_usage(at).free / 1e9:.0f} GB free on the disk with the Windows programs"
    fact("computer", room)
    def screens():
        s = host.sh("xrandr --current 2>/dev/null | grep ' connected' | cut -d'(' -f1", timeout=5)
        dpi = None
        if p is not None:
            m = re.search(r'^"LogPixels"=dword:([0-9a-f]{8})', (p.path / "user.reg").read_text(errors="replace"), re.M | re.I)
            dpi = int(m.group(1), 16) if m else 96
        return "; ".join(" ".join(l.split()) for l in s.splitlines()) + (f"; Wine scaling {round(dpi / 0.96)}%" if dpi else "")
    fact("screens", screens)
    fact("session", lambda: f"{os.environ.get('XDG_SESSION_TYPE', '?')} / {os.environ.get('XDG_CURRENT_DESKTOP', '?')}"
                            + (" (Wayland display present)" if os.environ.get("WAYLAND_DISPLAY") else ""))
    def gpu():
        from . import dxvk
        devs = dxvk.vulkan_devices()
        kinds = {"type 1": "integrated", "type 2": "discrete", "type 3": "virtual", "type 4": "software"}
        names = "; ".join(f"{d['name']} ({kinds.get(d['type'], d['type'].replace('PHYSICAL_DEVICE_TYPE_', '').lower())})" for d in devs) or dxvk.vulkan_ok()[1]
        try: names += "; NVIDIA driver " + re.search(r"Kernel Module(?: for x86_64)?\s+([\d.]+)", Path("/proc/driver/nvidia/version").read_text()).group(1)
        except (OSError, AttributeError): pass
        return names
    fact("graphics", gpu)
    fact("audio", lambda: (host.sh("pactl info 2>/dev/null | grep -E '^Server (Name|Version)' | cut -d: -f2- | tr '\\n' ' '", timeout=5).strip() or "pactl gave nothing"))
    fact("ntsync", lambda: "yes" if Path("/dev/ntsync").exists() else "no")
    def usb():
        from . import devaccess
        return devaccess.facts()
    fact("USB devices", usb)
    b = wine_mod.installed_build()
    fact("wine", lambda: (str(b.root.name) if b else "not provisioned"))
    def fixes():
        from . import winefixes
        m = winefixes.marker(b) or {}; st = winefixes.status(b)
        return (f"release {m.get('release', '?')}, installed {m.get('installed', '?')}"
                + (f"; NOT in place: {', '.join(st['missing'])}" if st["missing"] else "")
                + (f"; rejected: {', '.join(m.get('rejected') or {})}" if m.get("rejected") else ""))
    if b is not None: fact("wine fixes", fixes)
    def dx():
        from . import dxvk
        m = dxvk.marker(p) or {}
        return f"{m.get('version') or 'not installed'}" + ("" if dxvk.complete(p) else " (incomplete)")
    if p is not None: fact("dxvk", dx)
    def yab():
        from . import yabridge
        return yabridge.installed() or "not installed"
    fact("yabridge", yab)
    # Which build of it this is, and whether everything it links to is there (diag.py)
    try: binary = _item_file(p, fmt, name, exe, log_dir)
    except Exception: binary = None
    if binary is not None:
        from . import diag
        fact("file", lambda: diag.file_facts(binary))
        fact("imports", lambda: diag.imports_words(diag.import_problems(p, binary)))
    if p is not None:
        try: out += _drawing_words(p, fmt, name, exe, log_dir)
        except Exception as e: w(f"drawing       (unknown: {str(e)[:60]})")
    # What a person or a recipe changed for this item, and what they tried
    try:
        from . import recipes
        low = name.lower(); keys = {low}
        if exe: keys.add(exe.rsplit("\\", 1)[-1].lower())
        mine = {k: {n: v for n, v in d.items() if any(x in n.lower() for x in keys)} for k, d in recipes.choices(p).items()} if p is not None else {}
        mine = {k: d for k, d in mine.items() if d}
        if mine: w("settings      " + json.dumps(mine)[:600])
        tried = recipes._read_tried(p) if p is not None else {}
        hits = {n: v for d in tried.values() for n, v in d.items() if any(x in str(n).lower() for x in keys)}
        if hits: w("tried         " + json.dumps(hits)[:800])
    except Exception: pass
    # Installs that look like this item's (vstenv's own install journal): which installer, its exit, the log's end
    try:
        words = {x for x in re.findall(r"[a-z0-9]{4,}", name.lower())} - {"audio", "editor", "plugin", "version", "free"}
        lines = (log_dir / "installs.jsonl").read_text(errors="replace").splitlines()[-200:]
        seen = []
        for line in reversed(lines):
            try: e = json.loads(line)
            except ValueError: continue
            f = str(e.get("file", "")).lower()
            if words and any(x in f for x in words): seen.append(e)
            if len(seen) >= 3: break
        for e in reversed(seen):
            w(f"install       {e.get('time')} {e.get('file')} ({e.get('tech')}) exit {e.get('exit')}"
              + (f", diagnosis {e.get('diagnosis')}" if e.get("diagnosis") else ""))
            lf = e.get("log")
            if lf and seen and e is seen[0]:
                try: w(_tail_lines((log_dir / Path(lf).name).read_text(errors="replace"), 1500))
                except OSError: pass
    except OSError: pass
    # The last update pass: only what failed or was slow
    try:
        task = log_dir / "task-applying-this-update-s-fixes.log"
        bad = [l for l in task.read_text(errors="replace").splitlines() if " fail " in l or re.search(r": \d{2,} s\)$", l)]
        if bad: w("last update pass:"); out.extend(bad[-15:])
    except OSError: pass
    from . import report
    return _tail_lines(report.scrub("\n".join(out)), CONTEXT_LIMIT) + "\n"

def _drawing_words(p, fmt: str, name: str, exe: str | None, log_dir: Path) -> list[str]:
    """What "its window looks wrong" cannot be looked into without: Wine's settings for the program it
    draws in, the plugin's own overrides and variables, the web page runtime, and its windows, when it
    is open now. Read from files, /proc and the display: no Wine call."""
    from . import programs, webview2, xwin, yabridge, diag
    plugin = fmt in ("VST2", "VST3", "CLAP"); out = []
    host_exe = "yabridge-host.exe" if plugin else (exe or "").replace("/", "\\").rsplit("\\", 1)[-1]
    if host_exe:
        root = f"software\\wine\\appdefaults\\{host_exe}".lower(); found = []
        for k, v in programs.hive_sections(p.path / "user.reg").items():
            if v and (k.lower() == root or k.lower().startswith(root + "\\")):
                found.append((k[len(root) + 1:] or "general") + ": " + ", ".join(f"{a}={b}" for a, b in sorted(v.items())))
        out.append(f"{'drawing':<14}" + ("; ".join(found)[:500] or f"nothing set apart for {host_exe}: DXVK when it is installed"))
    seen = [x for x in _seen(log_dir) if _name(x, fmt).lower() == name.lower()] if plugin else []
    for label, f in (("overrides", yabridge.PLUGIN_OVERRIDES_FILE), ("variables", yabridge.PLUGIN_ENV_FILE)) if plugin else ():
        try: lines = [l.split("|", 1) for l in f.read_text(errors="replace").splitlines() if "|" in l and not l.startswith("#")]
        except OSError: continue
        mine = sorted({val for pat, val in lines if pat and any(pat in x for x in seen)})
        if mine: out.append(f"{label:<14}" + "; ".join(mine)[:400])
    web = sorted({d.name for d in webview2.runtime_dirs(p) if re.fullmatch(r"[\d.]+", d.name)})
    out.append(f"{'web pages':<14}" + (f"WebView2 {', '.join(web)}" if web else "WebView2 is not installed"))
    if host_exe:
        pids = {pid for pid, cmd in p.processes(host_exe) if not plugin or any(x in cmd for x in seen)}
        if pids:
            out.append(f"{'windows now':<14}(it is open while this is sent)")
            out += diag._windows_words(xwin.describe_windows(pids), diag._screens())
    return out

def _item_file(p, fmt: str, name: str, exe: str | None, log_dir: Path) -> Path | None:
    """The Windows file a plugin or program is: the plugin as its host last loaded it, the program's exe."""
    if p is None: return None
    from . import diag
    if fmt in ("VST2", "VST3", "CLAP"):
        mine = [(e["last"], path) for path, e in _seen(log_dir).items() if e["format"] == fmt and _name(path, fmt).lower() == name.lower()]
        return diag.binary_of(p, fmt, max(mine)[1]) if mine else None
    if fmt == "App" and exe:
        if "\\" in exe or ":" in exe:
            f = Path(p.to_host(exe)); return f if f.is_file() else None
        from . import programs
        base = exe.rsplit("\\", 1)[-1].lower()
        for x in programs.installed(p):
            if x.exe and x.exe.rsplit("\\", 1)[-1].lower() == base:
                f = Path(p.to_host(x.exe))
                if f.is_file(): return f
    return None

STORY_LIMIT = 36000       # characters of the install story (install_story) in a "does not work" log
INSTALL_TASKS = ("task-an-installer-stopped-responding*", "task-finishing-up-after-*", "task-*install*", "task-finishing-*")

def _vendors_of(p, fmt: str, name: str, exe: str | None) -> list:
    """The vendors this item belongs to: its manager app, or one of the products it installed."""
    from . import vendors
    low = name.lower(); base = (exe or "").rsplit("\\", 1)[-1].lower(); out = []
    for v in vendors.all():
        try:
            if fmt == "App" and (base in {x.lower() for x in v.manager_exe_names()} or low == (v.manager_name or "").lower()):
                out.append(v); continue
            if p is not None and any(x.name.lower() == low for x in v.products(p)): out.append(v)
        except Exception: continue
    return out

def install_story(p, fmt: str, name: str, exe: str | None = None, log_dir: Path | None = None) -> str:
    """For a vendor's manager (Native Access, the Download Assistant...) or a product it installs:
    how the installs went, from the vendor's own logs (Vendor.install_diagnostics) and from
    vstenv's (the stalled-installer rescue, the pass after the manager closes). A failed
    install is what most "does not work" answers about these are, and the item's own log
    says nothing about it. '' for anything else."""
    log_dir = log_dir or paths.LOGS
    vs = _vendors_of(p, fmt, name, exe)
    if not vs: return ""
    out = []
    for v in vs:
        try: text = v.install_diagnostics(p) if p is not None else ""
        except Exception as e: text = f"(could not read: {str(e)[:100]})"
        if text: out.append(f"== {v.name}: installs\n{text}")
    seen = set(); tasks = []
    for pat in INSTALL_TASKS:
        for f in log_dir.glob(pat + ".log"):
            if f not in seen: seen.add(f); tasks.append(f)
    # vstenv's own task logs and setup traces go only with the vendor they are about
    mention = {x.lower() for v in vs for x in (v.name, v.manager_name or "") if x} | {name.lower()}
    story = "\n".join(out).lower()
    kept = []
    for f in sorted(tasks, key=lambda f: f.stat().st_mtime):
        try: t = f.read_text(errors="replace")
        except OSError: continue
        # what the task was about: its title and its install lines, not the handlers and fixes every pass re-applies
        lines = t.splitlines()
        low = "\n".join(lines[:3] + [l for l in lines if "install" in l.lower() and not re.search(r"handler|callback", l)]).lower()
        if any(m in low for m in mention) or (re.search(r"setup pc\.exe|staged installer", low) and "native instruments" in mention):
            kept.append((f, t))
    for f, t in kept[-4:]:
        # the start holds what was stopped, re-run and deployed; the end, how it finished
        if len(t) > 3000: t = t[:2400].rsplit("\n", 1)[0] + "\n...\n" + "\n".join(t.splitlines()[-3:])
        out.append(f"== vstenv {f.name}\n" + t)
    for f in sorted(log_dir.glob("*-failed-trace.log"), key=lambda f: f.stat().st_mtime)[-2:]:   # installaware.keep_trace_tail
        if f.name[:-len("-failed-trace.log")].lower() not in story + "\n".join(t for _, t in kept).lower(): continue
        try: out.append(f"== vstenv {f.name}\n" + _tail_lines(f.read_text(errors="replace"), 6000))
        except OSError: continue
    if not out: return ""
    from . import report
    text = report.scrub("\n".join(out))
    return _tail_lines("".join(c if c.isprintable() or c in "\n\t" else " " for c in text), STORY_LIMIT) + "\n"

OWN_FILES_LIMIT = 12000   # characters of the logs a program or plugin writes itself (own_log_files)
_GENERIC = {"program", "files", "common", "vst3", "vst2", "vst", "clap", "vstplugins", "plugins", "plugin", "steinberg",
            "audio", "software", "music", "sound", "studio", "users", "public", "documents", "appdata", "local",
            "roaming", "programdata", "windows", "system32", "drive_c", "bit", "x86", "x64", "the", "free", "editor"}
# "log" starts a word ("App log.txt", "AppLog.txt", "LOG_2.txt"), not "Pelog2 MT.txt" (a tuning table)
_LOG_FILE = re.compile(r"((?i:\.log)|(?:^|(?<=[^A-Za-z])|(?<=[a-z])(?=L))(?:log|Log|LOG)[^/\\]*(?i:\.txt))$")
_SKIP_DIRS = re.compile(r"ebwebview|webview2|cache|crashpad|gpucache|code cache|service worker|blob_storage|indexeddb|"
                        r"session storage|local storage|leveldb|_cookies", re.I)

def _vendor_words(fmt: str, name: str, exe: str | None, log_dir: Path) -> set[str]:
    """Folder names that likely belong to this item's maker: the folders on its path below
    Program Files / the plugin folders, and the first word of its name."""
    parts: list[str] = []
    if exe: parts += re.split(r"[\\/]", exe)[:-1]
    if fmt in ("VST2", "VST3", "CLAP"):
        for path in _seen(log_dir):
            try:
                if _name(path, fmt).lower() == name.lower(): parts += Path(path).parts[:-1]; break
            except Exception: continue
    first = name.split()[0] if name.split() else ""
    words = {x.lower() for x in parts[-4:] + [first] if len(x) >= 4}
    # "Common Files" is generic too: every word of the folder name must not be
    return {w for w in words if not set(re.findall(r"[a-z0-9_]+", w)) <= _GENERIC and not re.fullmatch(r"[a-z]:|.*\.(vst3|dll|clap|exe)", w)}

def own_log_files(p, fmt: str, name: str, exe: str | None = None, log_dir: Path | None = None) -> str:
    """The log files the program, plugin or its maker's helper apps write themselves (Arturia's
    Software Center in ProgramData, iZotope's Product Portal beside its exe, a plugin's own
    logs folder): the newest few, their ends. Found by the maker's folder names under the places
    Windows software keeps logs, so it works for any vendor without a list."""
    if p is None: return ""
    log_dir = log_dir or paths.LOGS
    words = _vendor_words(fmt, name, exe, log_dir)
    if not words: return ""
    d = p.drive_c; roots = [d / "ProgramData", d / "Program Files", d / "Program Files (x86)", p.public_docs]
    try: roots += [p.user_dir / "AppData/Roaming", p.user_dir / "AppData/Local", p.user_dir / "Documents"]
    except Exception: pass
    import os, time
    cutoff = time.time() - 30 * 86400; found = []; visited = 0
    for root in roots:
        try: kids = [k for k in root.iterdir() if k.is_dir() and any(w in k.name.lower() for w in words)]
        except OSError: continue
        for top in kids:
            for dirpath, dirs, files in os.walk(top):
                depth = len(Path(dirpath).relative_to(top).parts)
                dirs[:] = [] if depth >= 4 else [x for x in dirs if not _SKIP_DIRS.search(x)]
                visited += len(files)
                for f in files:
                    if _LOG_FILE.search(f) and not re.fullmatch(r"\d+\.log", f):     # numbered .log: a browser's database
                        fp = Path(dirpath) / f
                        try: st = fp.stat()
                        except OSError: continue
                        if st.st_size: found.append((st.st_mtime, fp))
                if visited > 20000: break
    if not found: return ""
    found.sort(); recent = [x for x in found if x[0] >= cutoff]
    out = []
    for mtime, fp in (recent[-4:] or found[-1:]):            # nothing this month: its newest, whose date says when it last wrote
        try:
            with open(fp, "rb") as fh:
                size = fh.seek(0, 2); fh.seek(max(0, size - 3000)); t = fh.read().decode("utf-8", "replace")
        except OSError: continue
        out.append(f"-- {fp.relative_to(p.drive_c)} ({time.strftime('%Y-%m-%d %H:%M', time.localtime(mtime))})\n" + (t.split("\n", 1)[-1] if size > 3000 else t))   # a cut first line only
    from . import report
    text = report.scrub("== log files it writes itself (newest last)\n" + "\n".join(out))
    return _tail_lines("".join(c if c.isprintable() or c in "\n\t" else " " for c in text), OWN_FILES_LIMIT) + "\n"

def problem_log(p, fmt: str, name: str, exe: str | None = None, log_dir: Path | None = None) -> str:
    """What a "does not work" answer carries: problem_context(), how its installs went when it
    is a vendor's manager or product (install_story), then the item's own log (crash_log),
    within what the library keeps (LOG_LIMIT)."""
    head = problem_context(p, fmt, name, exe, log_dir); facts = len(head)
    try: story = install_story(p, fmt, name, exe, log_dir)
    except Exception as e: story = f"(install story unavailable: {str(e)[:100]})\n"
    if story: head += "\n" + story
    try: files = own_log_files(p, fmt, name, exe, log_dir)
    except Exception as e: files = f"(its log files unavailable: {str(e)[:100]})\n"
    if files: head += "\n" + files
    try: own = crash_log(fmt, name, log_dir, exe=exe, p=p)
    except Exception: own = ""
    if fmt == "App" and not own and _vendors_of(p, fmt, name, exe):
        # a vendor's manager is started by vstenv's launcher, which keeps Wine's output as <slug>-launch.log
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        f = (log_dir or paths.LOGS) / f"{slug}-launch.log"
        try:
            from . import report
            own = f"== {f.name}\n" + report.scrub(crashlog.condense(f.read_text(encoding="utf-8", errors="replace")[-LOG_LIMIT:]))
        except OSError: pass
    if fmt == "App" and not own:
        # opened from its maker's manager (Arturia Software Center's Open button), it wrote into the manager's log
        from . import report
        for v in _vendors_of(p, fmt, name, exe):
            for x in v.manager_exe_names():
                t = crash_log("App", v.manager_name or "", log_dir, exe=x, p=p)
                if t: own += f"(not started from VST Environment; this is {v.manager_name}'s log, which may have opened it)\n" + t; break
    if fmt == "App" and not own:
        own = "(no log of its own: it was not started from VST Environment's Run button since 2026-12-13)\n"
    # what it was waiting on while it was stuck (diag.py): the two newest, from the last week
    from . import diag
    snap = diag.snapshot_for(fmt, (exe or name).rsplit("\\", 1)[-1].lower() if fmt == "App" else name, since=time.time() - LOGS_FRESH)
    if snap: head += "\n== while it was stuck: what it was doing (read from outside, newest last)\n" + _tail_lines(snap, SNAP_LIMIT)
    # the item's own log is where the trouble is: a long install story must not push it out
    keep = min(len(own), LOG_LIMIT // 2); spare = LOG_LIMIT - keep - 100
    if len(head) > spare: head = head[:facts] + "\n" + _tail_lines(head[facts:], max(0, spare - facts - 10))
    room = LOG_LIMIT - len(head) - 50
    return head + "\n== its own log\n" + _tail_lines(own, room)

NOTIFY_EMAIL = paths.CONFIG / "notify-email"     # the address last typed for "email me when it's fixed", to offer it again

def remember_vote(fmt: str, name: str, verdict: str):
    """An answer the library took down by itself (questions.answer: "does it work now?")."""
    d = _votes(); k = f"{fmt}:{name.lower()}"; old = d.get(k) if isinstance(d.get(k), dict) else {}
    d[k] = {"verdict": verdict, "problem": "" if verdict == "works" else old.get("problem") or "other", "v": __version__}
    try: VOTES.parent.mkdir(parents=True, exist_ok=True); paths.write_atomic(VOTES, json.dumps(d))
    except OSError: pass

def notify_email() -> str:
    try: return NOTIFY_EMAIL.read_text().strip()[:254]
    except OSError: return ""

def looks_like_email(text: str) -> bool:
    return bool(re.fullmatch(r"[^\s@<>\"',;]+@[^\s@<>\"',;]+\.[^\s@<>\"',;.]{2,}", text.strip())) and len(text.strip()) <= 254

# A "does not work" is taken from the newest version only (the user, 2026-12-23): reports came from
# 0.1.292 for things fixed in 0.1.296, and their logs describe code that has changed since. Before the
# report step the app says what to update; the library refuses them from older versions as well.
_BEHIND_FOR = 120.0
_behind_cache: tuple[float, dict | None] | None = None

def update_first(p=None, name: str = "it", fresh: bool = False) -> dict | None:
    """What has to be brought up to date before a "does not work" for `name` is taken:
    {"what": "app" | "restart" | "fixes", "version", "text"}, or None when this is the newest.
    Asks the network (latest.json, the release list) at most every two minutes; never raises."""
    global _behind_cache
    if not fresh and _behind_cache and time.monotonic() - _behind_cache[0] < _BEHIND_FOR: got = _behind_cache[1]
    else:
        got = None
        try:
            checkin.check_in(); checkin.refresh_latest(force=True)
            latest = checkin.latest()[0]
            if checkin.is_newer(latest, __version__):
                from . import selfupdate
                try: on_disk = selfupdate.installed_version() if selfupdate.can_install() else ""
                except Exception: on_disk = ""
                got = {"what": "restart" if on_disk and not checkin.is_newer(latest, on_disk) else "app", "version": latest}
            elif p is not None and getattr(p, "build", None) is not None:
                from . import winefixes, published
                have = (winefixes.marker(p.build) or {}).get("release", "")
                a = published.find(name=winefixes.asset_name(p.build))
                if a is not None and have and checkin.is_newer(a["tag"], have): got = {"what": "fixes", "version": a["tag"]}
        except Exception: got = None
        _behind_cache = (time.monotonic(), got)
    if got is None: return None
    v = got["version"]
    text = {"app": f"VST Environment {v} is out. Please update first, then try {name} again: it may already be fixed. If it still does not work, tell us then.",
            "restart": f"VST Environment {v} is installed, but this window is still {__version__}. Restart it, then try {name} again. If it still does not work, tell us then.",
            "fixes": f"Newer Wine fixes ({v}) are out and not in yet. Put them in, then try {name} again. If it still does not work, tell us then."}[got["what"]]
    return {**got, "text": text}


def vote(p, fmt: str, name: str, verdict: str, problem: str = "", note: str = "", vendor: str = "", version: str = "",
         timeout: float = 20, log_dir: Path | None = None, email: str = "", log: str = ""):
    """Send what the person says ('works', 'broken' with a problem, or 'none' to take it back).
    Raises RuntimeError with a sentence for the person when it cannot be sent."""
    if verdict not in ("works", "broken", "none"): raise ValueError(verdict)
    if verdict == "broken" and problem not in PROBLEMS: raise ValueError(problem)
    if not can_vote(): raise RuntimeError("Turn on Health → Check for updates first: answers are tied to it")
    if verdict == "broken" and (behind := update_first(p, name)) is not None: raise RuntimeError(behind["text"])
    checkin.check_in()
    install = checkin._state().get("id", "")
    if not install: raise RuntimeError("Could not reach the library to count this computer. Try again in a minute")
    if not (vendor or version) and p is not None:
        try:
            for x in plugins(p, log_dir) + apps(p):
                if x["format"] == fmt and x["name"].lower() == name.lower(): vendor, version = x["vendor"], x["version"]; break
        except Exception: pass
    if not vendor and fmt == "App":       # a store app without a vendor module: its vendor from that list
        from . import vendors
        vendor = next((v for n, v, _u in vendors.STORES if n.lower() == name.lower()), "")
    body = {"id": install, "v": __version__, "distro": checkin.distro(), "format": fmt, "name": name, "verdict": verdict,
            "vendor": _clean(vendor, 60), "version": _clean(version, 30)}
    if verdict == "broken":
        body["problem"] = problem
        if note.strip():
            from . import report
            body["note"] = " ".join(report.scrub(note).replace("/", " ").replace("\\", " ").split())[:NOTE_MAX]
        if verdict == "broken" and log: body["log"] = log[-LOG_LIMIT:]     # crash_log(): only when the person said to send it
        email = email.strip()
        if email:        # "email me when it's fixed": kept by the library for that one mail, then deleted
            if not looks_like_email(email): raise RuntimeError("That does not look like an email address")
            body["email"] = email
    from . import library
    try: library.request("POST", "/compat/vote", body, auth=False, timeout=timeout)
    except Exception as e: raise RuntimeError(str(e)) from None
    d = _votes(); k = f"{fmt}:{name.lower()}"
    if verdict == "none": d.pop(k, None)
    else: d[k] = {"verdict": verdict, "problem": body.get("problem", ""), "v": __version__, **({"notify": True} if body.get("email") else {})}
    if body.get("email"):
        try: paths.write_atomic(NOTIFY_EMAIL, body["email"] + "\n", mode=0o600)
        except OSError: pass
    try:
        VOTES.parent.mkdir(parents=True, exist_ok=True)
        paths.write_atomic(VOTES, json.dumps(d))
    except OSError: pass


# --- stars: how good a plugin is, 1 to 5, shared through the library ---------------------
RATINGS = paths.CONFIG / "plugin-ratings.json"   # this person's stars: {"VST3:name": n}
RATINGS_CACHE = paths.CACHE / "plugin-ratings.json"   # everyone's: {"at": epoch, "ratings": [{format, name, stars, ratings}]}
RATINGS_EVERY = 6 * 3600     # fetch everyone's stars again after this long
RATED_FORMATS = ("VST2", "VST3", "CLAP")
_ratings_lock = threading.Lock()
_ratings_fetching = False

def my_rating(fmt: str, name: str) -> int:
    d = _read_json(RATINGS)
    n = d.get(f"{fmt}:{name.lower()}", 0) if isinstance(d, dict) else 0
    return n if isinstance(n, int) and 0 < n <= 5 else 0


def _ratings_table() -> dict:
    d = _read_json(RATINGS_CACHE)
    rows = d.get("ratings") if isinstance(d, dict) else None
    out = {}
    for x in rows if isinstance(rows, list) else ():
        try: out[f"{x['format']}:{str(x['name']).lower()}"] = (float(x["stars"]), int(x["ratings"]))
        except (KeyError, TypeError, ValueError): pass
    return out


def rating_of(fmt: str, name: str) -> tuple[float, int]:
    """Everyone's average and how many rated it, from the last fetch: (0, 0) when nobody has."""
    return _ratings_table().get(f"{fmt}:{name.lower()}", (0.0, 0))


def refresh_ratings(timeout: float = 15, force: bool = False) -> bool:
    """Fetch everyone's stars when the copy here is old; True when a new copy was saved."""
    global _ratings_fetching
    d = _read_json(RATINGS_CACHE)
    if not force and isinstance(d, dict) and time.time() - float(d.get("at") or 0) < RATINGS_EVERY: return False
    with _ratings_lock:
        if _ratings_fetching: return False
        _ratings_fetching = True
    try:
        from . import library
        try: got = library.request("GET", "/ratings", auth=False, timeout=timeout)
        except Exception: return False
        rows = got.get("ratings")
        if not isinstance(rows, list): return False
        try:
            RATINGS_CACHE.parent.mkdir(parents=True, exist_ok=True)
            paths.write_atomic(RATINGS_CACHE, json.dumps({"at": time.time(), "ratings": rows}))
        except OSError: return False
        return True
    finally:
        with _ratings_lock: _ratings_fetching = False


def _remember_average(fmt: str, name: str, vendor: str, stars: float, count: int):
    """Put the library's new average for one plugin into the saved copy, so the button shows it at once."""
    d = _read_json(RATINGS_CACHE)
    d = dict(d) if isinstance(d, dict) else {"at": 0}
    rows = [x for x in (d.get("ratings") or []) if isinstance(x, dict)
            and not (x.get("format") == fmt and str(x.get("name", "")).lower() == name.lower())]
    if count: rows.append({"format": fmt, "name": name, "vendor": vendor, "stars": stars, "ratings": count})
    d["ratings"] = rows
    try:
        RATINGS_CACHE.parent.mkdir(parents=True, exist_ok=True)
        paths.write_atomic(RATINGS_CACHE, json.dumps(d))
    except OSError: pass


def rate(fmt: str, name: str, stars: int, vendor: str = "", timeout: float = 20) -> tuple[float, int]:
    """Give a plugin 1 to 5 stars (0 takes them back). Answers everyone's new average and count.
    Raises RuntimeError with a sentence for the person when it cannot be sent."""
    if fmt not in RATED_FORMATS: raise ValueError(fmt)
    if not isinstance(stars, int) or not 0 <= stars <= 5: raise ValueError(stars)
    if not can_vote(): raise RuntimeError("Turn on Health → Check for updates first: stars are tied to it")
    checkin.check_in()
    install = checkin._state().get("id", "")
    if not install: raise RuntimeError("Could not reach the library to count this computer. Try again in a minute")
    body = {"app": "vstenv", "id": install, "v": __version__, "format": fmt, "name": " ".join(name.split())[:80],
            "vendor": _clean(vendor, 60), "stars": stars}
    from . import library
    try: got = library.request("POST", "/ratings", body, auth=False, timeout=timeout)
    except Exception as e: raise RuntimeError(str(e)) from None
    avg, count = float(got.get("stars") or 0), int(got.get("ratings") or 0)
    d = _read_json(RATINGS); d = dict(d) if isinstance(d, dict) else {}
    k = f"{fmt}:{name.lower()}"
    if stars: d[k] = stars
    else: d.pop(k, None)
    try:
        RATINGS.parent.mkdir(parents=True, exist_ok=True)
        paths.write_atomic(RATINGS, json.dumps(d))
    except OSError: pass
    _remember_average(fmt, name, vendor, avg, count)
    return avg, count


RANK_WEIGHT = 3          # ratings' worth of "average plugin" each one starts with when sorting

def rank_score(avg: float, count: int, mean: float = 3.5) -> float:
    """For "best rated first": the average pulled toward everyone's mean until enough people
    rated it, so one 5 does not outrank 4.8 from fifty. Nobody rated it: everyone's mean, so an
    unknown plugin sits above one many found poor."""
    if not count: return mean
    return (RANK_WEIGHT * mean + avg * count) / (RANK_WEIGHT + count)


def rated_order(items, key):
    """`items` best rated first (rank_score); among equal scores the more rated first, then their own order.
    `key(item)` gives (format, name)."""
    table = _ratings_table()
    total = sum(c for _a, c in table.values())
    mean = sum(a * c for a, c in table.values()) / total if total else 3.5
    def score(x):
        fmt, name = key(x) or ("", "")
        avg, count = table.get(f"{fmt}:{name.lower()}", (0.0, 0))
        return (-rank_score(avg, count, mean), -count)
    return sorted(items, key=score)       # stable: equal scores keep their order


def stars_text(avg: float, count: int) -> str:
    """'★ 4.3 from 27 ratings', or '' when nobody rated it."""
    if not count: return ""
    return f"★ {avg:.1f} from {count} rating{'s' if count != 1 else ''}"
