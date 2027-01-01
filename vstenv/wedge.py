"""Detect and clear the session-wide DirectComposition wedge.

Seen 2026-10-01: after a plugin load went wrong, *every* program that draws
through DirectComposition (SWAM standalones, HALion, the Spitfire app) hung
windowless at 0% CPU right after dcomp.dll loaded. Killing the hung processes
did not help -- the state lived in the wineserver session, so only a
`wineserver -k` cleared it. The cost was an evening of chasing DLL contents
that turned out to be fine.

A wedged process looks like: dcomp.dll mapped, no window, no CPU. One such
process is just a program still starting up; what makes it the session wedge
is that *several* are stuck at once, or one has been stuck well past any
reasonable startup. Both checks are deliberately conservative -- bouncing the
wineserver kills the user's running plugins, so a false positive costs them
work.
"""
from __future__ import annotations

import subprocess
import time

from . import host
from .progress import null_reporter

# dcomp.dll mapped, plus utime+stime from /proc/<pid>/stat (fields 14 and 15
# after the comm field, which is why the cut on ')' comes first -- a process
# name can contain spaces).
_SCAN = r"""for p in /proc/[0-9]*; do
  pid=${p#/proc/}
  [ -r "$p/stat" ] || continue
  tr '\0' '\n' < "$p/environ" 2>/dev/null | grep -qxF -- "WINEPREFIX=$VSTENV_PREFIX" || continue
  grep -qi 'dcomp\.dll' "$p/maps" 2>/dev/null || continue
  set -- $(cut -d')' -f2- "$p/stat" 2>/dev/null)
  printf '%s %s\n' "$pid" "$((${12} + ${13}))"
done"""

SETTLE = 4.0          # seconds of CPU observation
MIN_STUCK = 2         # this many windowless, idle dcomp processes = a wedge
SOLO_GRACE = 90.0     # or one of them stuck this long (a slow first launch is fine)


def _cpu(prefix_path) -> dict[int, int]:
    """{pid: cpu_ticks} for this prefix's processes that have dcomp.dll mapped."""
    out = {}
    for line in host.sh(_SCAN, env={"VSTENV_PREFIX": str(prefix_path)}).splitlines():
        pid, _, ticks = line.partition(" ")
        if pid.isdigit() and ticks.strip().isdigit(): out[int(pid)] = int(ticks)
    return out


def windowed_pids() -> set[int] | None:
    """Public name of _windowed_pids, for launchwait."""
    return _windowed_pids()


def windows_of(pids) -> list[str]:
    """X window ids (hex, as wmctrl prints them) owned by any of these pids."""
    want = {int(p) for p in pids}
    from . import xwin
    ws = xwin.windows()
    if ws is not None: return [f"0x{w:08x}" for w, pid in ws if pid in want]
    out = host.sh("wmctrl -l -p 2>/dev/null")
    ids = []
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 3 and f[2].isdigit() and int(f[2]) in want: ids.append(f[0])
    return ids


def _windowed_pids() -> set[int] | None:
    """Pids owning a mapped X11 window, or None when the window list cannot be
    read at all (no display, no wmctrl). None means "cannot judge" -- distinct
    from an empty set, which is what the wedge itself looks like once every
    program has failed to draw."""
    from . import xwin
    ws = xwin.windows()                  # from the X server itself: wmctrl is not on every host
    if ws is not None: return {pid for _, pid in ws if pid}
    out = host.sh("wmctrl -l -p 2>/dev/null; echo __rc=$?")
    if "__rc=0" not in out: return None
    pids = set()
    for line in out.splitlines():
        if line.startswith("__rc="): continue
        f = line.split()
        if len(f) >= 3 and f[2].isdigit(): pids.add(int(f[2]))
    return pids


def _age(pid: int) -> float:
    """Seconds since the process started, or 0.0 if it cannot be read."""
    out = host.sh(f"ps -o etimes= -p {int(pid)} 2>/dev/null || true").strip()
    try: return float(out)
    except ValueError: return 0.0


def stuck_processes(p) -> list[int]:
    """Pids of this prefix's dcomp programs that are windowless and burning no
    CPU. Samples twice: a program mid-startup is busy, and the wedge is not."""
    first = _cpu(p.path)
    if not first: return []
    windowed = _windowed_pids()
    if windowed is None: return []      # no window list to judge by -- say nothing
    candidates = [pid for pid in first if pid not in windowed]
    if not candidates: return []
    time.sleep(SETTLE)
    second = _cpu(p.path)
    later = _windowed_pids()            # it may have drawn its window meanwhile
    if later is None: return []
    return [pid for pid in candidates
            if pid in second and pid not in later and second[pid] == first[pid]]


def detect(p) -> list[int]:
    """The stuck pids when they amount to the session wedge, else []."""
    stuck = stuck_processes(p)
    if len(stuck) >= MIN_STUCK: return stuck
    if len(stuck) == 1 and _age(stuck[0]) >= SOLO_GRACE: return stuck
    return []


PROBE_SECONDS = 10.0   # a healthy session answers the probe in ~0.15s
PROBE = ["rundll32", "user32.dll,GetDesktopWindow"]

def probe_session(p, timeout: float = PROBE_SECONDS) -> bool | None:
    """Can a new GUI process get as far as a window in this Wine session?

    The 2026-10-16 wedge was wider than dcomp: nothing new got a window --
    Native Access, Kontakt, notepad -- while console Wine answered instantly.
    Each newcomer stopped in user32's process attach waiting for the desktop
    window, and spawned yet another explorer.exe /desktop that stopped the same
    way. detect() never saw it: no dcomp.dll was loaded by then.

    The probe is rundll32 calling an implemented, harmless user32 export.
    rundll32 is a GUI-subsystem program that creates a hidden window on the
    way, so it passes exactly the point that hung, and exits at once when the
    session is healthy. Returns True (healthy), False (hung past the timeout,
    probe killed) or None (could not run it, so no verdict)."""
    try:
        cp = p.run(PROBE, timeout=timeout)
    except subprocess.TimeoutExpired:
        try: p.kill_exe("rundll32.exe", wait=1.0)
        except Exception: pass
        return False
    except Exception:
        return None
    return True if cp.returncode == 0 else None


# The Wine session is the screen its desktop process was started on. On 2026-12-22 a
# test ran a bridged plugin under xvfb-run with the user's real prefix: that started the
# session, and every Windows program afterwards drew on Xvfb's default 1280x1024 screen
# (FL Studio filled a corner of the real one, black elsewhere, its buttons out of view);
# when the Xvfb went, the desktop process died and new windows hung. Nothing showed it
# until a restart. The desktop process (explorer.exe /desktop) tells the session's
# display; without one, the wineserver's, as the first program started it.
_ENV_END = "__env_read__"

def _environ(pid: int) -> dict | None:
    out = host.sh(f"tr '\\0' '\\n' < /proc/{int(pid)}/environ 2>/dev/null; echo {_ENV_END}")
    lines = out.splitlines()
    if _ENV_END not in lines or lines[0] == _ENV_END: return None      # gone, or not ours to read
    return dict(l.split("=", 1) for l in lines if "=" in l)

def session_display(p) -> tuple[str, bool] | None:
    """(DISPLAY of the running session, whether a desktop process holds it), or
    None when no session runs or it cannot be read."""
    desk = [pid for pid, cmd in p.processes("explorer.exe") if "/desktop" in cmd.lower()]
    for pid in desk:
        env = _environ(pid)
        if env is not None: return env.get("DISPLAY", ""), True
    holders = p.lock_holders()
    for pid in holders or ():
        env = _environ(pid)
        if env is not None: return env.get("DISPLAY", ""), False
    return None

def desktop_display() -> str:
    """The DISPLAY Wine programs started from here get: this desktop's."""
    return host.sh('printf "%s" "$DISPLAY"').strip()

def _norm(d: str) -> str:
    d = d.strip()
    return d[:-2] if d.endswith(".0") and ":" in d else d

def wrong_display(p, session=None, desktop=None) -> str | None:
    """The screen the running Wine session is on when it is not this desktop's
    (":99"), else None. A session started without a screen (a plugin host with no
    display) is wrong only while its desktop process exists: without one, the next
    program brings the desktop up on its own screen."""
    s = session_display(p) if session is None else session
    if s is None: return None
    d = desktop_display() if desktop is None else desktop
    if not d: return None
    shown, has_desktop = s
    if _norm(shown) == _norm(d): return None
    if not shown and not has_desktop: return None
    return shown or "no screen"

SCREEN_TROUBLE = ("Windows programs open on a different screen from yours, cut off or not at all. "
                  "Restart Wine closes every Windows program and plugin, then starts Wine again on your screen.")
HUNG_TROUBLE = ("Windows programs no longer open. Restart Wine closes every Windows program and plugin, "
                "then starts Wine again.")

def trouble(p, probe=None) -> str:
    """'' when the session is fine (or none runs), else what to tell the user: the
    session is on another screen, or it no longer opens windows."""
    try:
        if wrong_display(p): return SCREEN_TROUBLE
        if not p.wineserver_running(): return ""
        if (probe or probe_session)(p) is False: return HUNG_TROUBLE
    except Exception:
        return ""
    return ""


# This prefix's processes that are Wine programs: they have Wine's ntdll.so loaded. A
# shell or a DAW that merely has WINEPREFIX set does not.
_LEFT_SCAN = r"""grep -lzxF -- "WINEPREFIX=$VSTENV_PREFIX" /proc/[0-9]*/environ 2>/dev/null | while IFS= read -r f; do
  p=${f%/environ}; grep -q '/ntdll\.so' "$p/maps" 2>/dev/null && echo "${p#/proc/}"
done"""

def leftovers(p) -> list[int]:
    """Pids of this prefix's Wine programs, asked once its server has gone."""
    return [int(x) for x in host.sh(_LEFT_SCAN, env={"VSTENV_PREFIX": str(p.path)}).split() if x.isdigit()]

def end_leftovers(p, tries: int = 8) -> int:
    """End the programs that outlived their server. Most close by themselves at their
    next request to it; one that is stuck makes none and stays, holding its files and
    ports (#61: the banner came back until they were ended by hand). Returns how many."""
    left = leftovers(p)
    for _ in range(tries):
        if not left: return 0
        time.sleep(0.25); now = set(leftovers(p)); left = [x for x in left if x in now]
    if left: p.kill_pids(left, "KILL", wait=0)
    return len(left)


def clear(p, reporter=None) -> bool:
    """Bounce the wineserver, which is the only thing that clears this, then
    boot the prefix so its auto-start services come back. Returns True if it
    was done. The caller decides whether the moment is right: this ends every
    Windows program in the prefix, a DAW's plugin hosts included.

    A bare wineserver kill brings the next session up with services.exe and
    nothing it is meant to start: NI's NTK daemon stayed down and Native
    Access opened on "grant permission to install dependencies" (2026-10-16).
    wineboot runs the boot sequence that starts them."""
    r = null_reporter(reporter)
    r.step("Clearing the wedge (restarting the Wine session)")
    try:
        left = p.kill()
    except Exception as e:
        r.fail(str(e)[:100]); return False
    if left:
        # wineboot would only join the old session, and this used to say "restarted"
        r.fail("Wine did not stop"); r.log(left); return False
    try:
        n = end_leftovers(p)
        if n: r.log(f"ended {n} stuck program(s) that had stayed behind")
    except Exception as e: r.log(f"programs left behind not checked: {str(e)[:80]}")
    try:
        p.run(["wineboot"], timeout=300)
        r.ok("Wine session restarted and booted; reopen the program")
    except Exception as e:
        r.ok(f"Wine session restarted; its services may not have started ({str(e)[:60]}) -- reopen the program")
    return True


def check(p, reporter=None, fix=False) -> list[int]:
    """Report the wedge, and clear it when asked. Returns the stuck pids."""
    r = null_reporter(reporter)
    if probe_session(p) is False:
        r.step("Wine session wedge")
        r.log("No new program can open a window: a probe hung waiting for the session's desktop.")
        r.log("Every GUI program stays hung until the Wine session is restarted.")
        if fix: clear(p, r)
        else: r.log("Run `vstenv wedge clear` to restart it (this closes running plugins).")
        return [-1]
    stuck = detect(p)
    if not stuck: return []
    r.step("DirectComposition wedge")
    r.log(f"{len(stuck)} program(s) hung windowless after loading dcomp.dll "
          f"(pids {', '.join(str(s) for s in stuck)}).")
    r.log("Every DirectComposition program stays hung until the Wine session is restarted.")
    if fix: clear(p, r)
    else: r.log("Run `vstenv doctor --fix` to restart it (this closes running plugins).")
    return stuck
