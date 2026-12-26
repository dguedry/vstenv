"""Waiting for a launched program's first window.

A Wine program takes a few seconds to draw its first window, and the GUI has
nothing to show for the click until then. This watches for the moment: the
launched program's pids (a host /proc scan) against the pids that own a
mapped X window (read from the X server by xwin.py; wmctrl on the host when the
display cannot be opened here), the same list the wedge detector reads.
"""
from __future__ import annotations

import threading
import time

from . import host

TIMEOUT = 30.0      # a program that has not drawn by then is not about to; stop waiting
GRACE = 3.0         # seconds before "no process" counts as "it exited" (the spawn takes a moment)

def wait_for_window(pids_of, windowed, timeout: float = TIMEOUT, sleep=time.sleep, now=time.monotonic) -> str:
    """Block until the program draws a window. Returns 'window', 'exited'
    (its processes are gone), 'timeout', or 'unknown' (the window list cannot
    be read, so there is nothing to wait on)."""
    t0 = now()
    while True:
        pids = set(pids_of())
        if not pids and now() - t0 >= GRACE: return "exited"
        w = windowed()
        if w is None: return "unknown"
        if pids & w: return "window"
        if now() - t0 >= timeout: return "timeout"
        sleep(0.7)


def resync_if_maximized(win: str, sh=host.sh) -> bool:
    """A Wine window the window manager maximized as it appeared has Wine's
    idea of its position out of step with X's, and every pointer event lands
    off by that difference. Gig Performer 5 (2026-10-18): it asked for a
    1920x1008 client, Cinnamon maximized it in place and moved it to 0,32,
    Wine kept its own placement at 258,50 -- the move came with no size
    change, which Wine ignores -- and hover and clicks were 258 px to the
    left of the pointer. Toggling the maximized state makes Wine re-read the
    geometry; verified to put Wine's client origin at 0,32, matching X.

    Returns True when the window was maximized and the toggle was done."""
    if sh is host.sh:                     # straight from the X server (xwin): no host wmctrl/xprop needed
        from . import xwin
        w = int(win, 16); m = xwin.maximized(w)
        if m is not None:
            if not m: return False
            xwin.set_maximized(w, False); time.sleep(0.4); xwin.set_maximized(w, True)
            return True
    state = sh(f"xprop -id {win} _NET_WM_STATE 2>/dev/null")
    if "_NET_WM_STATE_MAXIMIZED" not in state: return False
    sh(f"wmctrl -i -r {win} -b remove,maximized_vert,maximized_horz; sleep 0.4; "
       f"wmctrl -i -r {win} -b add,maximized_vert,maximized_horz")
    return True


OFFSCREEN_WATCH = 60.0   # seconds after the first window during which a window that opens off the screen is moved back
                         # (FL Studio's main window comes about 30 s after its splash screen)
SLACK = 8                # pixels a window may stick out (shadows, rounding) before it counts as off the screen

def into_view(win: dict, whole, free) -> tuple[int, int] | None:
    """Where to move a window so that it is on the screen, or None when it is fine
    where it is. FL Studio 2026 (2026-12-25) remembered a 1920x1080 window at
    35,189 on a 1920x1080 screen -- Cinnamon had placed it there once, as a new
    window too tall for the space above the panel -- and every start put its own
    minimize/restore/close buttons, drawn at the top right, off the screen, with no
    window-manager frame to fall back on. Only ordinary windows that stick out past
    the edge of the whole screen count; full-screen, maximized and hidden ones are
    the window manager's business. The window keeps its size: its top-left corner
    goes where as much of it as possible fits in the free area, and never above or
    left of it, so its title bar and buttons can be reached."""
    if not win.get("mapped") or win.get("override_redirect"): return None
    if set(win.get("type") or ["normal"]) - {"normal", "dialog"}: return None
    if {"fullscreen", "maximized_vert", "maximized_horz", "hidden"} & set(win.get("state") or []): return None
    x, y, w, h = win["x"], win["y"], win["width"], win["height"]
    wx, wy, ww, wh = whole
    if x >= wx - SLACK and y >= wy - SLACK and x + w <= wx + ww + SLACK and y + h <= wy + wh + SLACK: return None
    fx, fy, fw, fh = free
    nx = max(fx, min(x, fx + fw - w)); ny = max(fy, min(y, fy + fh - h))
    return None if (nx, ny) == (x, y) else (nx, ny)


def bring_into_view(pids, describe=None, areas=None, move=None, watch=OFFSCREEN_WATCH,
                    sleep=time.sleep, now=time.monotonic) -> list[int]:
    """For a while after the program's first window, move any of its windows that
    opens (partly) off the screen back onto it, each window once. Returns the ids moved."""
    from . import xwin
    describe = describe or xwin.describe_windows; areas = areas or xwin.screen_areas; move = move or xwin.move
    done: list[int] = []; t0 = now()
    while True:
        a = areas(); wins = describe(pids()) if a else None
        if not a or wins is None: return done
        for win in wins:
            if win["id"] in done: continue
            to = into_view(win, *a)
            if to is not None and move(win["id"], *to): done.append(win["id"])
        if now() - t0 >= watch: return done
        sleep(1.5)


RAISE_WAIT = 6.0    # seconds for a second copy to show its own window before the running one is raised

def running_pids(p, exe_names) -> set[int]:
    """Pids of these programs in the prefix now; taken before a launch for raise_if_already_running."""
    try: return {pid for x in exe_names if x for pid, _ in p.processes(x)}
    except Exception: return set()


def raise_if_already_running(p, exe_names, before: set[int], windowed=None, windows_of=None,
                             sh=host.sh, sleep=time.sleep, now=time.monotonic) -> bool:
    """Opening a program that is already running: most hand the request to the
    running copy and exit, and that copy does not come forward by itself (a
    Wine program in the background may not take focus), so the click seemed
    to do nothing. Steinberg's Activation Manager (2026-11-30) sat behind the
    browser showing "No License Found" for twenty minutes while each new click
    started and ended a second copy. When no new copy shows a window within
    RAISE_WAIT seconds, the running copy's windows are raised. `before` is the
    pids of the program from before the launch; nothing is done when empty.
    Blocks; watch_and_resync runs it on its thread. True when it raised."""
    if not before: return False
    from . import wedge
    exe_names = tuple(x for x in exe_names if x)
    windowed = windowed or wedge.windowed_pids; windows_of = windows_of or wedge.windows_of
    try:
        t0 = now()
        while now() - t0 < RAISE_WAIT:
            new = running_pids(p, exe_names) - before
            w = windowed()
            if w is None: return False                  # no window list on this host
            if new & w: return False                    # a second copy has its own window
            sleep(0.5)
        wins = windows_of(running_pids(p, exe_names) & before)
        from . import xwin
        for win in wins:
            if not (sh is host.sh and xwin.activate(int(win, 16))): sh(f"wmctrl -i -a {win}")
        return bool(wins)
    except Exception: return False


# Wine writes the registry to disk some time after a change (30-45 s for the
# UJAM App's ujam:// key), so look a few times while the program is open.
SCHEME_CHECKS = (5, 40, 90, 180)

def hand_over_new_schemes(p, pids, checks=None, sleep=time.sleep) -> list[str]:
    """A program that registers its link scheme when it first runs (the UJAM App,
    #50) signs in through the browser, which hands the result back on that scheme:
    give the desktop a handler for it while the program is still open, not only
    after it closes."""
    from . import urlschemes
    done, waited = [], 0
    for at in (SCHEME_CHECKS if checks is None else checks):
        sleep(max(0, at - waited)); waited = at
        if not pids(): break
        try: done += urlschemes.register_new(p)
        except Exception: pass
    return done

SERVICE_CHECK_EVERY = 10          # seconds
SERVICE_CHECK_SOON = (3, 120)     # every 3 s for the first two minutes: the UJAM App waits 8 s for its service
SERVICE_CHECK_FOR = 30 * 60       # a program's first half hour

def register_new_services(p, pids, every=SERVICE_CHECK_EVERY, limit=SERVICE_CHECK_FOR, sleep=time.sleep) -> list[str]:
    """A program that sets up its own WinSW service while it runs (the UJAM App's
    Install Service, #50) waits for it to answer; WinSW cannot register it under
    Wine, so register it in WinSW's place while the program is still open."""
    from . import winsw
    done, waited = [], 0
    while waited < limit:
        step = SERVICE_CHECK_SOON[0] if waited < SERVICE_CHECK_SOON[1] else every
        sleep(step); waited += step
        if not pids(): break
        try: done += winsw.ensure(p, clean=False)
        except Exception: pass
    return done

def watch_and_resync(p, exe_names, windowed=None, windows_of=None, before: set[int] | None = None,
                     on_outcome=None) -> threading.Thread:
    """Start a daemon thread that waits for the program's first window and, if
    the window manager maximized it on sight, toggles the maximized state so
    Wine re-reads the geometry (resync_if_maximized). Attached to every launch
    by programs.run, so the GUI, `vstenv run` and the desktop-menu entries all
    get it; the CLI joins the thread so it is not killed by exiting."""
    from . import wedge
    exe_names = tuple(x for x in exe_names if x)
    windowed = windowed or wedge.windowed_pids; windows_of = windows_of or wedge.windows_of
    def pids(): return {pid for x in exe_names for pid, _ in p.processes(x)}
    def work():
        try:
            if before and raise_if_already_running(p, exe_names, before, windowed, windows_of): return
            if not exe_names: return
            outcome = wait_for_window(pids, windowed)
            # whether it opened, for the report of which apps work (compat.py; sent only when the person turned it on)
            if outcome in ("exited", "timeout"):
                # what the failure report needs (diag.py): while it is still there, what it waits on;
                # and the next start traced, which shows what it loaded and threw
                try:
                    from . import diag
                    if outcome == "timeout" and (now_pids := pids()):
                        diag.save_snapshot(p, "App", exe_names[0].lower(), now_pids, f"no window {TIMEOUT:.0f} s after it started")
                    diag.arm_trace(exe_names[0])
                except Exception: pass
            if not before:
                try:
                    from . import compat
                    # a first verdict for this app: share it now, not at tomorrow's start
                    if compat.record_launch(exe_names, outcome): compat.report(p)
                    if outcome != "window" and compat.logs_enabled():      # started from the menu, the app's window may not be open to do it
                        names = compat.app_exes(p, exe_names)
                        if names: compat.send_failures(p, names)
                except Exception: pass
                if on_outcome is not None:          # the GUI redraws its Works? buttons (the count just changed)
                    try: on_outcome(outcome)
                    except Exception: pass
            if outcome == "window":
                # only the copy just started: one already open is in step, and toggling
                # its maximized state made a second Cubase window flicker the first
                for win in windows_of(pids() - set(before or ())): resync_if_maximized(win)
                threading.Thread(target=register_new_services, args=(p, pids), daemon=True, name="service-watch").start()
                into_view = threading.Thread(target=bring_into_view, args=(lambda: pids() - set(before or ()),),
                                             daemon=True, name="into-view")
                into_view.start()
                hand_over_new_schemes(p, pids)
                # `vstenv run` (the menu entries) waits for this thread only: a daemon thread it does not wait for dies with it
                into_view.join()
        except Exception: pass
    t = threading.Thread(target=work, daemon=True, name="window-watch")
    t.start(); return t
