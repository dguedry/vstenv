"""A vendor's update that cannot replace its files because they are in use.

Windows installers refuse to overwrite a file a running process has open: Inno
Setup stops on "DeleteFile failed; code 5. Access denied." with Abort / Retry /
Ignore, Arturia's installer says "Cannot start installation. Files are in use.",
InstallAware fails silently. Under Wine two kinds of process hold a vendor's
files:

- a plugin a DAW has loaded (its yabridge host maps the plugin, and the plugin
  may have started the vendor's helper). It is named, never stopped: stopping
  it pulls the plugin out of a DAW mid-session;
- the vendor's background helper (Arturia's Software Center Agent, which an
  Arturia plugin starts and which outlives it). Safe to stop: whatever needs it
  starts it again. A vendor lists these in Vendor.helper_exe_names().

Seen 2026-12-01: the Arturia Software Center updated itself to 2.13 while
Analog Lab V was loaded in StageRig; two ArturiaSoftwareCenterAgent.exe were
running and the installer could not replace the Agent.

This module says which of those are running for a vendor, whether that vendor's
installer is running right now, and stops the helpers. The GUI shows it as a
dialog (while a manager is open, and before installing a vendor's file), a
manager started from the desktop menu as a notification, Health as a Repair
row, the CLI as `vstenv helpers`.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from .progress import null_reporter
from .wine import Prefix

# A resident service installed under Program Files (Softube's "Installer
# Helper (x64).exe" runs all the time) is not an install in progress.
_RESIDENT = re.compile(r"^\"?[a-z]:\\program files", re.I)
# A manager's self-updater (Arturia Software Center's updater.exe), which runs
# between the manager closing and its new installer starting.
_UPDATER = re.compile(r"updat", re.I)


@dataclass
class Holders:
    """What keeps one vendor's files in use right now."""
    vendor: object
    plugins: list[str] = field(default_factory=list)          # plugin names a DAW has loaded
    helpers: list[tuple[int, str]] = field(default_factory=list)   # (pid, exe name) of its helpers

    def __bool__(self): return bool(self.plugins or self.helpers)

    def helper_names(self) -> list[str]:
        return list(dict.fromkeys(name for _, name in self.helpers))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def _vendor_plugins(p: Prefix, v, loaded: list[str]) -> list[str]:
    """The loaded plugins that are this vendor's: plugin file name against the
    vendor's product names ("SQ80 V.vst3" is the product "SQ80 V")."""
    if not loaded: return []
    try: names = {_norm(x.name) for x in v.products(p)}
    except Exception: names = set()
    names.discard("")
    out = []
    for f in loaded:
        stem = _norm(Path(f).stem)
        if stem and any(stem == n or stem.startswith(n) or n.startswith(stem) for n in names): out.append(f)
    return out


def holders(p: Prefix, v, procs: list[tuple[int, str]] | None = None, loaded: list[str] | None = None) -> Holders:
    """The vendor's plugins a DAW has loaded and its helpers that are running."""
    from . import yabridge
    if procs is None: procs = p.processes()
    if loaded is None: loaded = yabridge.plugins_in_use(p)
    h = Holders(v, plugins=_vendor_plugins(p, v, loaded))
    for exe in v.helper_exe_names():
        for pid, cmd in procs:
            if exe.lower() in cmd.lower() and not cmd.startswith(("python", "bash", "sh ", "/")):
                h.helpers.append((pid, exe))
    return h


def installers(p: Prefix, v, procs: list[tuple[int, str]] | None = None) -> list[tuple[int, str]]:
    """(pid, name) of this vendor's installers running now: an installer-shaped
    process (programs.INSTALLER_PROC) outside Program Files whose command line
    names the vendor (its publisher pattern: "Arturia_Software_Center__2_13_0_3440.tmp")."""
    from . import programs
    if procs is None: procs = p.processes()
    out = []
    for pid, cmd in procs:
        if "yabridge-host" in cmd or _RESIDENT.search(cmd): continue
        if programs.INSTALLER_PROC.search(cmd) and v.publisher.search(cmd):
            out.append((pid, programs._exe_name(cmd)))
    return out


def blocked(p: Prefix, vs=None, procs: list[tuple[int, str]] | None = None) -> list[tuple[Holders, list[tuple[int, str]]]]:
    """For each vendor (default: all) whose installer is running while its files
    are held: (holders, installers). One process scan for all of them."""
    from . import vendors, yabridge
    if procs is None: procs = p.processes()
    loaded = None; out = []
    for v in (vs if vs is not None else vendors.all()):
        inst = installers(p, v, procs)
        if not inst: continue
        if loaded is None: loaded = yabridge.plugins_in_use(p)
        h = holders(p, v, procs, loaded)
        if h: out.append((h, inst))
    return out


def message(h: Holders, updating: bool = True, how: str = "Close helpers stops it") -> str:
    """What the person reads, in plain words: what to close and what the button does."""
    v = h.vendor
    lead = (f"{v.name}'s installer is running, but some of {v.name}'s files are in use, so it cannot replace them "
            f"(it may say \"access denied\" or \"files are in use\").") if updating else \
           (f"Some of {v.name}'s files are in use, so its installer will not be able to replace them.")
    parts = [lead]
    if h.plugins:
        parts.append("Loaded in your DAW or StageRig: " + ", ".join(Path(x).stem for x in h.plugins) +
                     ". Remove " + ("it" if len(h.plugins) == 1 else "them") + " from the project (or close the DAW) first.")
    if h.helpers:
        parts.append(f"{v.name}'s background helper is running ({', '.join(h.helper_names())}). "
                     f"{how}; it starts again when it is needed.")
    if updating: parts.append("Then press Retry in the installer.")
    return "\n\n".join(parts)


def close_helpers(p: Prefix, h: Holders, reporter=None) -> list[str]:
    """Stop the vendor's helpers (TERM, then KILL what is left). Plugin hosts are
    never touched. Returns the exe names that are no longer running."""
    r = null_reporter(reporter)
    pids = [pid for pid, _ in h.helpers]
    if not pids: return []
    r.step(f"Closing {h.vendor.name}'s helpers")
    p.kill_pids(pids, "TERM", wait=2.0)
    alive = {pid for pid, _ in p.processes()}
    left = [pid for pid in pids if pid in alive]
    if left:
        p.kill_pids(left, "KILL", wait=1.0)
        alive = {pid for pid, _ in p.processes()}
        left = [pid for pid in pids if pid in alive]
    gone = list(dict.fromkeys(name for pid, name in h.helpers if pid not in left))
    (r.ok if not left else r.fail)(", ".join(gone) + (f"; still running: pid {', '.join(map(str, left))}" if left else ""))
    return gone


def _vendor_busy(v, procs) -> bool:
    """A process of the vendor's own other than a plugin host or a helper: its
    updater or installer, which outlive the manager that started them."""
    from . import programs
    helpers = [x.lower() for x in v.helper_exe_names()]
    return any(v.publisher.search(c) and (_UPDATER.search(c) or programs.INSTALLER_PROC.search(c))
               and "yabridge-host" not in c and not any(x in c.lower() for x in helpers)
               for _, c in procs)


def watch(p: Prefix, v, alive, on_blocked, interval: float = 5.0, grace: float = 60.0):
    """While the vendor's manager is open (alive()), and afterwards while an updater
    or installer of the vendor's still runs (a manager that updates itself exits
    and leaves the installer running), call on_blocked(holders, installers) once
    each time an installer of the vendor starts while its files are held. Blocks;
    run it on a thread."""
    told: set[int] = set(); last = time.time()
    while True:
        try:
            procs = p.processes()
            now = time.time()
            if alive() or _vendor_busy(v, procs): last = now
            elif now - last > grace: return
            for h, inst in blocked(p, [v], procs):
                pids = {pid for pid, _ in inst}
                if not pids <= told:
                    told |= pids; on_blocked(h, inst)
        except Exception: pass
        time.sleep(interval)


def notify_while_running(p: Prefix, v, proc):
    """For a manager started outside the app's window (`vstenv run`, a desktop-menu
    entry): watch() on a daemon thread, telling the person by desktop
    notification. Returns the thread; the CLI joins it so the watch outlives a
    manager that closes to update itself."""
    import threading
    from . import host, APP_NAME
    def told(h, _inst):
        host.notify(f"{v.name} can't replace files that are in use",
                    message(h, how=f"Open {APP_NAME} > Health > Close vendor helpers to stop it"))
    t = threading.Thread(target=lambda: watch(p, v, lambda: proc.poll() is None, told),
                         daemon=True, name=f"in-use:{v.id}")
    t.start(); return t
