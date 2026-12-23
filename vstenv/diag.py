"""What a failure report needs that the logs alone do not say.

Reports of plugins that "did not finish loading" and programs that "did not open a
window" often came with nothing in them (2026-12-22: ABPL, WaveShell, Ephemere,
PITCHMAP, TX16Wx, Archetype Nolly X): the program hung or quietly gave up, and Wine
had nothing to complain about. Four things fill that gap:

1. snapshot(): while it is stuck, what it is waiting on, read from outside (the
   host's /proc and the X server), never by attaching a debugger, which can wedge
   the process: the windows it has (a licence dialog behind the DAW, an off-screen
   or hidden one), the other programs running in the prefix (PACE, iLok, a vendor
   service), its threads (busy or waiting, and on what), the vendor's DLLs it has
   loaded, and the network connections it holds (one stuck at "connecting" is an
   activation server that does not answer).
   Plugins: the host launcher starts WATCH_SCRIPT, which waits STUCK_AFTER seconds
   for yabridge's "Finished initializing" and runs `vstenv snapshot` if the host is
   still there without it. Programs: launchwait takes it when no window came in 30 s.
2. A trace of the next start (TRACE_FILE): after a failure, the next start of that
   one plugin or program runs with Wine's DLL-load and exception trace (TRACE_DEBUG),
   once. "failed to initialize" then shows which DLL was the last to load and which
   exception it threw. The launcher (or programs.run) takes the entry when it uses it.
3. import_problems(): the DLLs and functions the file needs that the prefix does not
   have, found without running anything.
4. file_facts(): which build of it this is: maker, version, 32- or 64-bit, link date.

Window titles can name a project or a song: one that looks like a file name is not
kept, and every snapshot goes through report.scrub like the rest of the report.
"""
from __future__ import annotations

import json
import re
import shlex
import sys
import time
from pathlib import Path

from . import APP_ID, host, paths, pe

TRACE_FILE = paths.DATA / "trace-next"          # <plugin path or program exe>|<epoch armed>, one per line
TRACE_DEBUG = "+loaddll,+seh,fixme-all"
TRACE_NOTE = "vstenv: this start is traced (+loaddll,+seh) because the last one did not finish"
TRACE_DAYS = 14                                  # an entry nobody used goes after this
SNAP_DIR = paths.LOGS / "snapshots"
SNAP_LIMIT = 9000                                # characters kept per snapshot file
WATCH_SCRIPT = paths.DATA / "load-watch.sh"
WATCH_MARK = "# vstenv: plugin load watcher"
STUCK_AFTER = 45                                 # seconds a plugin has to finish loading before it counts as stuck


# ---- 2. trace the next start -------------------------------------------------
def _read_trace() -> list[tuple[str, float]]:
    out = []
    try: lines = TRACE_FILE.read_text(errors="replace").splitlines()
    except OSError: return out
    for l in lines:
        pat, _, when = l.rpartition("|")
        try: out.append((pat, float(when)))
        except ValueError: continue
    return out

def _write_trace(entries: list[tuple[str, float]]):
    try:
        TRACE_FILE.parent.mkdir(parents=True, exist_ok=True)
        paths.write_atomic(TRACE_FILE, "".join(f"{p}|{int(t)}\n" for p, t in entries))
    except OSError: pass

TRACE_ARMED = paths.DATA / "trace-armed.json"     # {match: [epochs it was armed]}
TRACE_TIMES = 2                                  # at most this often a month: a launcher that always exits
TRACE_WINDOW = 30 * 86400                        # without a window must not run traced for good

def arm_trace(match: str, now: float | None = None) -> bool:
    """The next start of this plugin (its path) or program (its exe file name) is traced. True when newly armed."""
    if not match or "|" in match or "\n" in match: return False
    now = time.time() if now is None else now
    entries = [(p, t) for p, t in _read_trace() if now - t < TRACE_DAYS * 86400]
    if any(p.lower() == match.lower() for p, _ in entries): return False
    try: armed = json.loads(TRACE_ARMED.read_text())
    except (OSError, ValueError): armed = {}
    if not isinstance(armed, dict): armed = {}
    armed = {k: [t for t in v if isinstance(t, (int, float)) and now - t < TRACE_WINDOW] for k, v in armed.items() if isinstance(v, list)}
    armed = {k: v for k, v in armed.items() if v}
    if len(armed.get(match.lower(), [])) >= TRACE_TIMES: return False
    armed.setdefault(match.lower(), []).append(int(now))
    try: TRACE_ARMED.parent.mkdir(parents=True, exist_ok=True); paths.write_atomic(TRACE_ARMED, json.dumps(armed))
    except OSError: return False
    _write_trace(entries + [(match, now)]); return True

def take_trace(match: str, now: float | None = None) -> bool:
    """For programs.run: whether this start is to be traced; the entry is used up."""
    now = time.time() if now is None else now
    entries = _read_trace()
    hit = any(p.lower() == match.lower() and now - t < TRACE_DAYS * 86400 for p, t in entries)
    if hit or any(now - t >= TRACE_DAYS * 86400 for _, t in entries):
        _write_trace([(p, t) for p, t in entries if p.lower() != match.lower() and now - t < TRACE_DAYS * 86400])
    return hit

def pending_traces() -> list[str]:
    return [p for p, _ in _read_trace()]


# the host launcher's block (yabridge.py puts it before the exec, after the quiet-WINEDEBUG block)
LAUNCHER_TRACE_MARK = "# vstenv: trace a plugin's next start once when its last one did not finish (trace-next: <plugin path>|<when>)"
LAUNCHER_TRACE = f'''{LAUNCHER_TRACE_MARK}
_vstenv_trace="${{XDG_DATA_HOME:-$HOME/.local/share}}/vstenv/trace-next"
if [ -n "$HOME" ] && [ -s "$_vstenv_trace" ] && {{ [ -z "${{WINEDEBUG+x}}" ] || [ "$WINEDEBUG" = fixme-all ]; }}; then
    while IFS='|' read -r _vstenv_pat _vstenv_when; do
        case "$_vstenv_pat" in ''|'#'*) continue;; esac
        case "$*" in *"$_vstenv_pat"*)
            WINEDEBUG="{TRACE_DEBUG}"; export WINEDEBUG
            echo "{TRACE_NOTE}"
            {{ grep -vF -- "$_vstenv_pat|" "$_vstenv_trace" > "$_vstenv_trace.$$"; mv -f "$_vstenv_trace.$$" "$_vstenv_trace"; }} 2>/dev/null
            break;;
        esac
    done < "$_vstenv_trace"
fi
'''

LAUNCHER_WATCH_MARK = "# vstenv: a plugin that has not finished loading in a while: note what it waits on (load-watch.sh)"
LAUNCHER_WATCH = f'''{LAUNCHER_WATCH_MARK}
_vstenv_watch="${{XDG_DATA_HOME:-$HOME/.local/share}}/vstenv/load-watch.sh"
if [ -n "$HOME" ] && [ -r "$_vstenv_watch" ] && [ -n "$_vstenv_log" ]; then
    case "$1" in VST2|VST3|CLAP)
        _vstenv_off=$(wc -c < "$_vstenv_log" 2>/dev/null || echo 0)
        if command -v setsid >/dev/null 2>&1; then (setsid sh "$_vstenv_watch" "$$" "$_vstenv_off" "$1" "$2" </dev/null >/dev/null 2>&1 &)
        else (sh "$_vstenv_watch" "$$" "$_vstenv_off" "$1" "$2" </dev/null >/dev/null 2>&1 &); fi;;
    esac
fi
'''


def command() -> list[str]:
    """How the watcher, on the host, runs this app's command line."""
    if Path("/.flatpak-info").exists(): return ["flatpak", "run", "--command=vstenv", APP_ID]
    return [sys.executable, "-m", "vstenv"]

def watch_script_text(cmd: list[str] | None = None, after: int = STUCK_AFTER) -> str:
    run = " ".join(shlex.quote(x) for x in (cmd or command()))
    return f'''#!/bin/sh
{WATCH_MARK} (written by VST Environment; rewritten on each update)
# $1: the plugin host's pid, $2: the size of the host log when it started, $3: VST2/VST3/CLAP, $4: the plugin.
# When the host has not written "Finished initializing" for it after {after} s (or ended without it),
# `vstenv snapshot` has the plugin's next start traced and, when the host is still there, notes what it waits on.
pid=$1 off=$2 fmt=$3 plugin=$4
case "$pid" in ''|*[!0-9]*) exit 0;; esac
case "$off" in ''|*[!0-9]*) off=0;; esac
[ -n "$plugin" ] || exit 0
base="${{XDG_DATA_HOME:-$HOME/.local/share}}/vstenv"
log="$base/logs/plugin-host.log"
started() {{ sed 's/.*) //' "/proc/$pid/stat" 2>/dev/null | cut -d' ' -f20; }}
start=$(started)
[ -n "$start" ] || exit 0
finished() {{
    size=$(wc -c < "$log" 2>/dev/null || echo 0)
    if [ "$size" -lt "$off" ]; then cat "$log.1" "$log"; else tail -c +"$((off + 1))" "$log"; fi 2>/dev/null |
        grep -qF -- "Finished initializing '$plugin'"
}}
waited=0
while [ "$waited" -lt {after} ]; do
    sleep 3; waited=$((waited + 3))
    finished && exit 0
    [ "$(started)" = "$start" ] || break
done
finished && exit 0
gone=
[ "$(started)" = "$start" ] || gone=--gone
exec {run} snapshot --pid "$pid" --format "$fmt" --plugin "$plugin" $gone
'''

def write_watch_script(reporter=None) -> bool:
    text = watch_script_text()
    try:
        if WATCH_SCRIPT.read_text() == text: return False
    except OSError: pass
    WATCH_SCRIPT.parent.mkdir(parents=True, exist_ok=True)
    paths.write_atomic(WATCH_SCRIPT, text); WATCH_SCRIPT.chmod(0o755)
    if reporter is not None: reporter.log(f"plugin load watcher: {WATCH_SCRIPT}")
    return True


# ---- 1. what it waits on ----------------------------------------------------
# One host call: every process of the prefix, then for the stuck ones their threads (twice, a
# second apart, for which are busy), the files they have mapped, and their sockets.
PROBE = r"""
printf 'clock\t%s\t%s\n' "$(cut -d' ' -f1 /proc/uptime)" "$(getconf CLK_TCK 2>/dev/null || echo 100)"
grep -lzxF -- "WINEPREFIX=$VSTENV_PREFIX" /proc/[0-9]*/environ 2>/dev/null | while IFS= read -r f; do
    d=${f%/environ}
    printf 'proc\t%s\t%s\t' "${d#/proc/}" "$(sed 's/.*) //' "$d/stat" 2>/dev/null)"; tr '\0' ' ' < "$d/cmdline" 2>/dev/null; echo
done
threads() {
    for pid in $PIDS; do for t in /proc/$pid/task/[0-9]*; do
        printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$1" "$pid" "${t##*/}" "$(cat "$t/comm" 2>/dev/null)" "$(cat "$t/wchan" 2>/dev/null)" "$(sed 's/.*) //' "$t/stat" 2>/dev/null)"
    done; done
}
threads thread1; sleep 1; threads thread2
for pid in $PIDS; do
    awk -v p="$pid" '{ l = $0; sub(/^[^ ]+ +[^ ]+ +[^ ]+ +[^ ]+ +[^ ]+ +/, "", l) }
        l ~ /\.([dD][lL][lL]|[eE][xX][eE]|[vV][sS][tT]3|[aA][xX]|[sS][yY][sS])$/ { if (!s[l]++) print "module\t" p "\t" l }' "/proc/$pid/maps" 2>/dev/null
    for fd in /proc/$pid/fd/*; do l=$(readlink "$fd" 2>/dev/null); case "$l" in socket:*) printf 'sock\t%s\t%s\n' "$pid" "$l";; esac; done
    for n in tcp tcp6 udp udp6; do sed 1d "/proc/$pid/net/$n" 2>/dev/null | sed "s/^/net\t$n\t/"; done
done
"""

STATES = {"01": "connected", "02": "connecting", "03": "connecting", "04": "closing", "05": "closing", "06": "closed",
          "07": "closed", "08": "closed by the other side", "09": "closing", "0A": "listening", "0B": "closing"}
# what a waiting thread's kernel function says, in words
WAITS = (("futex", "a lock or event"), ("ntsync", "a Wine event or lock"), ("poll", "input or the network"),
         ("select", "input or the network"), ("epoll", "input or the network"), ("ep_poll", "input or the network"),
         ("pipe", "a pipe"), ("unix_stream", "another process (a socket)"), ("sock", "the network"), ("tcp", "the network"),
         ("nanosleep", "sleeping"), ("hrtimer", "sleeping"), ("wait4", "a child process"), ("do_wait", "a child process"),
         ("sigsuspend", "a signal"), ("sigtimedwait", "a signal"), ("read", "reading"), ("msleep", "sleeping"))

def _wait_word(wchan: str) -> str:
    w = (wchan or "").strip()
    if not w or w == "0": return "waiting"
    return next((f"waiting for {say}" for key, say in WAITS if key in w), f"waiting in {w[:40]}")

def _ip(hexaddr: str) -> str:
    import ipaddress
    addr, _, port = hexaddr.partition(":")
    try:
        b = bytes.fromhex(addr)
        if len(b) == 4: ip = ipaddress.IPv4Address(b[::-1])
        else:
            ip = ipaddress.IPv6Address(b"".join(b[i:i + 4][::-1] for i in range(0, 16, 4)))
            if ip.ipv4_mapped: ip = ip.ipv4_mapped
        return f"{ip}:{int(port, 16)}"
    except ValueError: return hexaddr

def parse_probe(text: str) -> dict:
    """The probe's lines as {"clock": (uptime, hz), "procs": [...], "threads": {tid: {...}}, "modules": {pid: [...]},
    "sockets": {pid: {inode}}, "net": [...]}."""
    out = {"clock": (0.0, 100), "procs": [], "threads": {}, "modules": {}, "sockets": {}, "net": []}
    for line in text.splitlines():
        f = line.split("\t")
        kind = f[0]
        try:
            if kind == "clock": out["clock"] = (float(f[1]), int(f[2]))
            elif kind == "proc" and len(f) >= 4:
                st = f[2].split()
                out["procs"].append({"pid": int(f[1]), "state": st[0] if st else "?", "ppid": int(st[1]) if len(st) > 1 else 0,
                                     "start": int(st[19]) if len(st) > 19 else 0, "cmd": f[3].strip()})
            elif kind in ("thread1", "thread2") and len(f) >= 6:
                st = f[5].split(); tid = int(f[2])
                cpu = (int(st[11]) + int(st[12])) if len(st) > 12 else 0
                t = out["threads"].setdefault(tid, {"pid": int(f[1]), "name": f[3], "wchan": f[4], "state": st[0] if st else "?"})
                t["cpu1" if kind == "thread1" else "cpu2"] = cpu
                if kind == "thread2": t["state"] = st[0] if st else t["state"]; t["wchan"] = f[4] or t["wchan"]
            elif kind == "module" and len(f) >= 3: out["modules"].setdefault(int(f[1]), []).append(f[2])
            elif kind == "sock" and len(f) >= 3:
                m = re.match(r"socket:\[(\d+)\]", f[2])
                if m: out["sockets"].setdefault(int(f[1]), set()).add(m.group(1))
            elif kind == "net" and len(f) >= 3:
                cols = f[2].split()
                if len(cols) >= 10: out["net"].append({"proto": f[1], "local": cols[1], "remote": cols[2], "state": cols[3], "inode": cols[9]})
        except (ValueError, IndexError): continue
    return out

_FILEY = re.compile(r"[\\/]|\.(?:[a-z][a-z0-9]{1,4})\b|\b[A-Z]:", re.I)

def _title(t: str) -> str:
    """A window title that can travel: one that looks like a file or a path is left out."""
    t = " ".join("".join(c if c.isprintable() else " " for c in t).split())
    if not t: return "(no title)"
    if _FILEY.search(t): return "(a title naming a file: left out)"
    return f'"{t[:80]}"'

def _windows_words(wins: list[dict] | None, screens: list[tuple[int, int, int, int]] | None = None) -> list[str]:
    if wins is None: return ["  (the window list could not be read)"]
    if not wins: return ["  none: it has no window at all, shown or hidden"]
    helpers = [w for w in wins if not w["mapped"] and w["width"] * w["height"] <= 4]     # Wine's IME and message windows
    wins = [w for w in wins if w not in helpers]
    if not wins: return [f"  none of its own: only {len(helpers)} of Wine's 1x1 helper windows, never shown"]
    out = []
    for w in wins[:20]:
        bits = [f"{w['width']}x{w['height']} at {w['x']},{w['y']}", "shown" if w["mapped"] else "NOT shown"]
        if "hidden" in w["state"]: bits.append("minimized")
        if w["override_redirect"]: bits.append("unmanaged (menu, tooltip or splash)")
        if w["type"]: bits.append("/".join(w["type"]))
        if screens and w["mapped"] and not any(x < w["x"] + w["width"] and w["x"] < x + sw and y < w["y"] + w["height"] and w["y"] < y + sh
                                               for x, y, sw, sh in screens):
            bits.append("OFF every screen")
        out.append(f"  {_title(w['title'])} [{w['class'] or 'no class'}] " + ", ".join(bits))
    if len(wins) > 20: out.append(f"  ... and {len(wins) - 20} more")
    return out

def _screens() -> list[tuple[int, int, int, int]] | None:
    s = host.sh("xrandr --current 2>/dev/null | grep ' connected'", timeout=5)
    out = [(int(m.group(3)), int(m.group(4)), int(m.group(1)), int(m.group(2)))
           for m in re.finditer(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", s)]
    return out or None

def _exe(cmd: str) -> str:
    from .wine import _exe_of
    return (_exe_of(cmd) or cmd.split(" ", 1)[0]).replace("/", "\\").rsplit("\\", 1)[-1]

def describe(probe: dict, pids: set[int], wins: list[dict] | None, screens=None, wine_own: set[str] | None = None) -> str:
    """The snapshot in words."""
    from .transfer import WINE_OWN
    wine_own = WINE_OWN if wine_own is None else wine_own
    up, hz = probe["clock"]; out = []; w = out.append
    procs = {x["pid"]: x for x in probe["procs"]}
    mine = [procs[p] for p in sorted(pids) if p in procs]
    if not mine: return "  it was no longer running\n"
    for x in mine:
        ran = up - x["start"] / hz if x["start"] and up else 0
        w(f"process       {_exe(x['cmd'])} (pid {x['pid']}), running {ran:.0f} s")
    w("its windows:"); out += _windows_words(wins, screens)
    # Windows programs only: a shell or the DAW can carry the prefix's WINEPREFIX too
    others = [x for x in probe["procs"] if x["pid"] not in pids and (_exe(x["cmd"]).lower().endswith((".exe", ".com")) or _exe(x["cmd"]).lower() == "wineserver")]
    wine_own = set(wine_own) | {"wineserver", "wine", "wine64", "wine-preloader", "wine64-preloader"}
    own = sorted(_exe(x["cmd"]) for x in others if _exe(x["cmd"]).lower() in wine_own)
    theirs = sorted(f"{_exe(x['cmd'])}{' (its child)' if x['ppid'] in pids else ''}" for x in others if _exe(x["cmd"]).lower() not in wine_own)
    w("also running  " + (", ".join(theirs) if theirs else "no other program") + (f"; Wine's own: {', '.join(sorted(set(own)))}" if own else ""))
    ts = [t for t in probe["threads"].values() if t["pid"] in pids]
    if ts:
        busy = [t for t in ts if t.get("cpu2", 0) - t.get("cpu1", 0) >= hz * 0.3 or t["state"] == "R"]
        w(f"threads       {len(ts)}; " + (f"{len(busy)} BUSY (using the processor)" if busy else "none busy: all waiting"))
        for t in sorted(busy, key=lambda t: t.get("cpu1", 0) - t.get("cpu2", 0))[:6]:
            w(f"  busy: {t['name'] or '?'} ({(t.get('cpu2', 0) - t.get('cpu1', 0)) * 100 // max(hz, 1)}% of a core)")
        waits: dict[str, list[str]] = {}
        for t in ts:
            if t in busy: continue
            waits.setdefault(_wait_word(t["wchan"]), []).append(t["name"] or "?")
        for word, names in sorted(waits.items(), key=lambda kv: -len(kv[1])):
            named = sorted({n for n in names if n and not re.fullmatch(r"(wine|yabridge|.*\.exe|[0-9a-f]+)", n, re.I)})
            w(f"  {len(names)} {word}" + (f" ({', '.join(named[:8])})" if named else ""))
    mods = [m for p in pids for m in probe["modules"].get(p, [])]
    if mods:
        sysdirs = re.compile(r"/drive_c/windows/|/lib/wine/|/lib64/wine/|/lib/i386-linux|/usr/lib", re.I)
        vendor = sorted({m for m in mods if not sysdirs.search(m)})
        system = sorted({Path(m).name.lower() for m in mods if sysdirs.search(m) and "/drive_c/windows/" in m.lower()})
        w(f"its own DLLs  " + (", ".join(_short(m) for m in vendor[:40]) if vendor else "none loaded"))
        if system: w(f"Windows DLLs from the prefix: {', '.join(system[:80])}")
    socks = {i for p in pids for i in probe["sockets"].get(p, set())}
    conns = [n for n in probe["net"] if n["inode"] in socks and n["inode"] != "0"]
    if conns:
        w("network:")
        for n in conns[:20]:
            state = STATES.get(n["state"].upper(), n["state"]) if n["proto"].startswith("tcp") else "udp"
            if state == "listening": w(f"  listening on {_ip(n['local'])}")
            else: w(f"  {_ip(n['remote'])} {state}")
    elif socks: w(f"network       {len(socks)} socket(s), none to the network (local only)")
    else: w("network       no sockets open")
    return "\n".join(out) + "\n"

def _short(m: str) -> str:
    i = m.lower().find("/drive_c/")
    return m[i + len("/drive_c/"):] if i >= 0 else m

def snapshot(p, pids: set[int], probe_text: str | None = None, wins=None, screens=None) -> str:
    """What these processes of the prefix are doing now, in words (see the module's docstring)."""
    if probe_text is None:
        probe_text = host.sh(PROBE, env={"VSTENV_PREFIX": str(p.path), "PIDS": " ".join(str(x) for x in sorted(pids))}, timeout=30)
    if wins is None:
        try:
            from . import xwin
            wins = xwin.describe_windows(pids)
        except Exception: wins = None
    if screens is None:
        try: screens = _screens()
        except Exception: screens = None
    return describe(parse_probe(probe_text), set(pids), wins, screens)

def snap_file(fmt: str, name: str) -> Path:
    return SNAP_DIR / (re.sub(r"[^A-Za-z0-9._-]+", "_", f"{fmt}-{name}")[:100] + ".txt")

def save_snapshot(p, fmt: str, name: str, pids: set[int], why: str) -> Path | None:
    """Take a snapshot and keep it (the two newest per item) for the failure report."""
    from . import report
    try: text = snapshot(p, pids)
    except Exception as e: text = f"  (could not be taken: {str(e)[:120]})\n"
    text = report.scrub(f"== {time.strftime('%Y-%m-%d %H:%M:%S')}: {why}\n" + text)
    f = snap_file(fmt, name)
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        old = f.read_text(errors="replace") if f.exists() else ""
        keep = old.split("\n== ")[-1] if old else ""
        new = (("== " + keep if not keep.startswith("== ") else keep) + "\n" if keep else "") + text
        paths.write_atomic(f, new[-SNAP_LIMIT:])
        return f
    except OSError: return None

def snapshot_for(fmt: str, name: str, since: float = 0) -> str:
    """The kept snapshots of this item, when written after `since`; '' when there are none."""
    f = snap_file(fmt, name)
    try:
        if f.stat().st_mtime < since: return ""
        return f.read_text(errors="replace")
    except OSError: return ""


# ---- 3. what it needs and the prefix lacks ----------------------------------
def _is_wine_builtin(f: Path) -> bool:
    try:
        with open(f, "rb") as h: return b"Wine builtin DLL" in h.read(0x80)
    except OSError: return False

def import_problems(p, f: Path, depth: int = 3, max_files: int = 60) -> dict:
    """{"missing": [(dll, needed by)], "functions": [(dll, function, needed by)], "delay": [(dll, needed by)],
    "checked": n DLLs}: what this PE file and the vendor's DLLs it loads need that cannot be found where
    Windows would look (beside it, the prefix's system folder, Wine's own DLLs). API sets
    (api-ms-win-*, ext-ms-*) Wine resolves without a file, so a missing one is not reported."""
    arch = pe.machine(f)
    x64 = arch == "x64"
    sysdir = p.drive_c / "windows" / ("system32" if x64 else "syswow64")
    try: winedir = p.build.root / "lib" / "wine" / ("x86_64-windows" if x64 else "i386-windows")
    except Exception: winedir = None
    listing: dict[Path, dict[str, Path]] = {}
    def find(name: str, beside: Path) -> Path | None:
        for d in (beside, sysdir, winedir):
            if d is None: continue
            if d not in listing:
                try: listing[d] = {x.name.lower(): x for x in d.iterdir()}
                except OSError: listing[d] = {}
            hit = listing[d].get(name)
            if hit is not None:
                if d == sysdir and winedir is not None and _is_wine_builtin(hit):
                    return listing.setdefault(winedir, {x.name.lower(): x for x in winedir.iterdir()} if winedir.is_dir() else {}).get(name, hit)
                return hit
        return None
    exports: dict[Path, set[str]] = {}
    out = {"missing": [], "functions": [], "delay": [], "checked": 0}
    seen: set[Path] = set(); todo = [(f, 0)]
    while todo and len(seen) < max_files:
        cur, level = todo.pop(0)
        if cur in seen: continue
        seen.add(cur); out["checked"] += 1
        for dll, funcs, delay in pe.import_table(cur):
            apiset = dll.startswith(("api-ms-", "ext-ms-"))
            hit = find(dll, cur.parent)
            if hit is None:
                if not apiset: out["delay" if delay else "missing"].append((dll, cur.name))
                continue
            # comctl32: a program with a manifest gets version 6 from winsxs, which has what version 5 lacks
            if funcs and not delay and not apiset and dll != "comctl32.dll":
                if hit not in exports: exports[hit] = set(pe.exports(hit, limit=50000))
                if exports[hit]:
                    lack = [fn for fn in funcs if fn not in exports[hit]]
                    out["functions"] += [(dll, fn, cur.name) for fn in lack[:10]]
            vendor = not _is_wine_builtin(hit) and (winedir is None or hit.parent != winedir)
            if vendor and level + 1 < depth and hit.parent != sysdir: todo.append((hit, level + 1))
    return out

def imports_words(res: dict) -> str:
    if not res or not res.get("checked"): return "not a Windows program file"
    bits = []
    if res["missing"]: bits.append("MISSING DLLs (it cannot start without them): " + "; ".join(f"{d} (needed by {by})" for d, by in res["missing"][:12]))
    # Wine binds a function it lacks to a stub: the program loads, and stops only if it calls it
    # ("unimplemented function" in the crash report)
    if res["functions"]: bits.append("functions Wine lacks (a problem only if called): " + "; ".join(f"{d}!{fn} (by {by})" for d, fn, by in res["functions"][:12]))
    if res["delay"]: bits.append("loaded later if used, not found: " + ", ".join(sorted({d for d, _ in res["delay"]})[:12]))
    return ("; ".join(bits) if bits else "every DLL and function it needs is there") + f" ({res['checked']} file{'s' if res['checked'] != 1 else ''} checked)"


# ---- 4. which build of it ---------------------------------------------------
def file_facts(f: Path) -> str:
    try: st = f.stat()
    except OSError: return "the file is gone"
    info = pe.strings(f)
    maker = info.get("CompanyName", "").strip(); product = info.get("ProductName", "").strip()
    version = (pe.version(f) or info.get("FileVersion", "") or "").strip()
    bits = {"x64": "64-bit", "x86": "32-bit", "arm64": "ARM64"}.get(pe.machine(f) or "", pe.machine(f) or "not a Windows file")
    out = [x for x in (maker, product, version and f"version {version}") if x]
    out.append(bits)
    t = pe.built(f)
    if 946684800 < t < time.time() + 86400: out.append(f"built {time.strftime('%Y-%m-%d', time.gmtime(t))}")
    out.append(f"{st.st_size / 1e6:.1f} MB, its date {time.strftime('%Y-%m-%d', time.localtime(st.st_mtime))}")
    return f"{f.name}: " + ", ".join(out)

def binary_of(p, fmt: str, path: str) -> Path | None:
    """The PE file of a plugin path as the host loads it (a VST3 bundle's inner .vst3, a VST2 .dll)."""
    f = Path(path)
    if f.is_file(): return f
    if f.is_dir():
        for arch in ("x86_64-win", "x86-win"):
            for g in (f / "Contents" / arch).glob("*.vst3"):
                if g.is_file(): return g
    return None
