"""Which Windows plugins load, shared so others can see what works (off until
the person turns it on: Health → "Share which plugins load", or
`vstenv compat on`).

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
SENT = paths.DATA / "compat-sent.json"           # {"hash": what was sent, "day": when}
CACHE = paths.DATA / "compat-cache.json"         # maker and version per plugin file, by size and time
LOGS = ("plugin-host.log.1", "plugin-host.log")  # oldest first
RESEND_DAYS = 7          # unchanged reports are sent again this often, so the library keeps counting this computer
SETTLE = 600             # a plugin still loading this many seconds after its last try has not failed yet
FORMATS = ("VST2", "VST3", "CLAP")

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
                        e = out.setdefault(m.group(2), {"format": m.group(1), "loaded": False, "last": 0.0})
                        e["last"] = max(e["last"], when)
                elif "Finished initializing" in line:
                    m = _FINISHED.search(line)
                    if m and m.group(1) in out: out[m.group(1)]["loaded"] = True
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


def payload(p, log_dir: Path | None = None) -> dict:
    return {"v": __version__, "distro": checkin.distro(), "plugins": plugins(p, log_dir)}


def preview(p, log_dir: Path | None = None) -> str:
    """The report in words, exactly what would be sent (the computer's random number aside)."""
    d = payload(p, log_dir)
    head = (f"VST Environment {d['v']} on {d['distro']},\nand a random number made on this computer.\n\n"
            f"{len(d['plugins'])} plugin(s):")
    rows = [f"  {x['status']:5}  {x['format']:4}  {x['name']}" + (f"  ({', '.join(y for y in (x['vendor'], x['version']) if y)})"
                                                                     if x['vendor'] or x['version'] else "")
            for x in d["plugins"]]
    return "\n".join([head] + (rows or ["  none yet: a plugin is listed once a DAW has tried to load it"]))


def _sent() -> dict:
    try: s = json.loads(SENT.read_text())
    except (OSError, ValueError): s = {}
    return s if isinstance(s, dict) else {}


def report(p, timeout: float = 20, log_dir: Path | None = None) -> bool:
    """Send the report when it is on, the computer is counted, and the report changed
    (or a week passed). True when the library kept it. Quiet on any failure."""
    if p is None or not enabled(): return False
    install = checkin._state().get("id", "")
    if not install: return False                         # not counted yet: the library would refuse it
    try: d = payload(p, log_dir)
    except Exception: return False
    if not d["plugins"]: return False
    digest = hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()
    s, today = _sent(), checkin._today()
    if s.get("day") == today: return False
    if s.get("hash") == digest:
        try:
            if time.time() - time.mktime(time.strptime(s.get("day", ""), "%Y-%m-%d")) < RESEND_DAYS * 86400: return False
        except ValueError: pass
    from . import library
    try: library.request("POST", "/compat", {"id": install, **d}, auth=False, timeout=timeout)
    except Exception: return False
    try:
        SENT.parent.mkdir(parents=True, exist_ok=True)
        SENT.write_text(json.dumps({"hash": digest, "day": today}))
    except OSError: pass
    return True
