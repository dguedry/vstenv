"""Which Windows plugins load and which vendors' store apps open, shared so
others can see what works (off until the person turns it on: Health →
"Share which plugins and apps work", the one-time question on the Plugins
page, or `vstenv compat on`).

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
import time
from pathlib import Path

from . import __version__, checkin, paths, pe

ON = paths.CONFIG / "compat-on"                  # present: the person turned the report on
SENT = paths.DATA / "compat-sent.json"           # {"hash": what was sent, "day": when, "at": epoch seconds}
CACHE = paths.DATA / "compat-cache.json"         # maker and version per plugin file, by size and time
LOGS = ("plugin-host.log.1", "plugin-host.log")  # oldest first
RESEND_DAYS = 7          # unchanged reports are sent again this often, so the library keeps counting this computer
RESEND_MINUTES = 11      # a changed report replaces the last one at most this often (the library allows every 10)
SETTLE = 600             # a plugin still loading this many seconds after its last try has not failed yet
FORMATS = ("VST2", "VST3", "CLAP", "App")
LAUNCHES = paths.DATA / "launches.json"          # {exe name: {"window": n, "exited": n, "timeout": n}}
# Present: the one-time question was shown. The name carries the question's number: when the wording
# changes enough to ask again (2: it now says the answers also show us what to fix first, 0.1.237),
# a new name asks once more everyone who has not turned sharing on; the old file is left alone.
ASKED = paths.CONFIG / "compat-asked-2"
VOTES = paths.CONFIG / "compat-votes.json"       # what this person said: {"VST3:name": {"verdict", "problem"}}
ASK_AFTER = 3            # "Works?" is offered once a plugin loaded this many times (a DAW's scan loads it unused)
APP_ASK_AFTER = 1        # a store app: opening it is already using it

def ask_after(fmt: str) -> int:
    return APP_ASK_AFTER if fmt == "App" else ASK_AFTER
PROBLEMS = {"no-sound": "No sound", "display": "Its window draws wrong", "licence": "Licence or sign-in fails",
            "crash": "Crashes while in use", "other": "Something else"}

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
    """Every plugin path the hosts tried: {path: {"format", "loaded", "last"}}."""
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
                        e = out.setdefault(m.group(2), {"format": m.group(1), "loaded": False, "loads": 0, "last": 0.0})
                        e["last"] = max(e["last"], when)
                elif "Finished initializing" in line:
                    m = _FINISHED.search(line)
                    if m and m.group(1) in out: out[m.group(1)]["loaded"] = True; out[m.group(1)]["loads"] += 1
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


def should_ask(p, log_dir: Path | None = None, vendor_list=None) -> bool:
    """The one-time question on the Plugins page: not asked before, the update check on, the report
    off, and something here that works (a plugin that loads or an app that opens)."""
    if ASKED.exists() or enabled() or not checkin.enabled() or p is None: return False
    try: return any(x["status"] in ("loads", "opens") for x in payload(p, log_dir, vendor_list)["plugins"])
    except Exception: return False


def mark_asked():
    try:
        ASKED.parent.mkdir(parents=True, exist_ok=True)
        ASKED.write_text("The question about sharing which plugins and apps work was shown once.\n")
    except OSError: pass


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

def crash_log(fmt: str, name: str, log_dir: Path | None = None, exe: str | None = None) -> str:
    """What the plugin hosts wrote the last few times they loaded this plugin, with the person's
    name, folders, e-mail addresses and serials removed (report.scrub): what a "does not work" answer
    may carry, if the person says so. For a program ("App"), what Wine wrote the last two times it was
    started from `exe` (programs.program_log). '' when there is no log."""
    log_dir = log_dir or paths.LOGS
    if fmt == "App":
        if not exe: return ""
        from . import programs
        base = programs.program_log_name(exe); parts = []
        for f in (base + ".1", base):                    # the launch before, then the last one
            try: parts.append(f"== {f}\n" + (log_dir / f).read_text(encoding="utf-8", errors="replace")[-LOG_LIMIT:])
            except OSError: continue
        if not parts: return ""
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
                        path = re.sub(r" \S+ \d+$", "", m.group(2))       # "<plugin path> <socket> <host pid>"
                        try: mine = _name(path, fmt).lower() == name.lower()
                        except Exception: mine = False
                        if mine:
                            cur = [line]; sections.append(cur); del sections[:-LOG_SECTIONS]
                    continue
                if cur is not None and sum(map(len, cur)) < 4 * LOG_LIMIT: cur.append(line)
    if not sections: return ""
    from . import report
    text = report.scrub("".join("".join(x) for x in sections))
    text = "".join(c if c.isprintable() or c in "\n\t" else " " for c in text)
    return text[-LOG_LIMIT:]

NOTIFY_EMAIL = paths.CONFIG / "notify-email"     # the address last typed for "email me when it's fixed", to offer it again

def notify_email() -> str:
    try: return NOTIFY_EMAIL.read_text().strip()[:254]
    except OSError: return ""

def looks_like_email(text: str) -> bool:
    return bool(re.fullmatch(r"[^\s@<>\"',;]+@[^\s@<>\"',;]+\.[^\s@<>\"',;.]{2,}", text.strip())) and len(text.strip()) <= 254

def vote(p, fmt: str, name: str, verdict: str, problem: str = "", note: str = "", vendor: str = "", version: str = "",
         timeout: float = 20, log_dir: Path | None = None, email: str = "", log: str = ""):
    """Send what the person says ('works', 'broken' with a problem, or 'none' to take it back).
    Raises RuntimeError with a sentence for the person when it cannot be sent."""
    if verdict not in ("works", "broken", "none"): raise ValueError(verdict)
    if verdict == "broken" and problem not in PROBLEMS: raise ValueError(problem)
    if not can_vote(): raise RuntimeError("Turn on Health → Check for updates first: answers are tied to it")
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
        if problem == "other": body["note"] = " ".join(note.replace("/", " ").replace("\\", " ").split())[:200]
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
