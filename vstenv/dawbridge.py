"""The service that starts plugin hosts for a DAW in a Flatpak sandbox.

Such a DAW cannot run vstenv's Wine, and must not be given the right to run
programs on the computer. Instead (flatpakdaws.py) it may contact this service
by its D-Bus name, which the system starts on demand in vstenv's own sandbox.
The small helper that stands in for Wine inside the DAW's sandbox
(tools/dawhelper) then asks, over a socket in $XDG_RUNTIME_DIR/vstenv, for one
plugin host. The service starts only that: yabridge's host launcher, for a
plugin inside a vstenv prefix, with a yabridge socket folder of this login.

The helper's connection is the plugin's life line. yabridge's own check that
the DAW still runs follows /proc/<pid>/exe, which for a sandboxed program names
a file that does not exist out here, so it is switched off; when the connection
drops, the host is ended.

The idea of a narrow service instead of host access is Cabinet's
(https://github.com/Mark12870/cabinet); the code is not.
"""
from __future__ import annotations

import os
import re
import signal
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

from . import APP_ID, host, paths, prefixes, yabridge

BUS_NAME = f"{APP_ID}.Bridge"
RUN_NAME = "vstenv"                 # the folder under $XDG_RUNTIME_DIR shared with allowed DAWs
MAX_REQUEST = 16384
IDLE_EXIT = 60                      # seconds without a plugin before the service ends
GRACE = 3                           # seconds a host gets to end by itself once its DAW is gone
LOG = paths.LOGS / "flatpak-daws.log"


def run_dir() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / RUN_NAME


def log(*a):
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > 1_000_000: LOG.replace(LOG.with_name(LOG.name + ".1"))
        with LOG.open("a") as f: print(time.strftime("%F %T"), *a, file=f)
    except OSError: pass


class Refused(ValueError): pass


def _plugin_allowed(plugin: Path, prefix: Path) -> bool:
    real = plugin.resolve()
    if real.is_relative_to((prefix / "drive_c").resolve()): return True
    try:                            # a plugin folder linked to another disk
        from .wine import Prefix
        return any(real.is_relative_to(d.resolve()) for d in yabridge.plugin_dirs(Prefix(prefix)))
    except Exception: return False


def check(fields: list[str], known: list[Path] | None = None) -> dict:
    """What to start for a request, or Refused. Nothing in the request is trusted: it comes from
    inside another program's sandbox."""
    if len(fields) != 7: raise Refused("only single plugins can be started (not plugin groups)")
    launcher, prefix, app, kind, plugin, endpoint, _pid = fields
    if launcher not in yabridge.HOST_LAUNCHERS or not (yabridge.YAB_DIR / launcher).exists(): raise Refused("unknown plugin host")
    if kind not in ("VST2", "VST3", "CLAP"): raise Refused("unknown plugin format")
    pfx = next((k for k in (prefixes.app_prefixes() if known is None else known) if prefix and prefixes._same(k, Path(prefix))), None)
    if pfx is None: raise Refused("the plugin is not in VST Environment's Windows folder")
    if not plugin.startswith("/") or not Path(plugin).is_file() or not _plugin_allowed(Path(plugin), pfx):
        raise Refused("the plugin is not in VST Environment's Windows folder")
    if ".." in endpoint.split("/") or not re.fullmatch(rf"/run/user/{os.getuid()}/(?:[A-Za-z0-9._-]+/)?yabridge-[^/\n]+", endpoint):
        raise Refused("unexpected socket folder")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", app): app = "a Flatpak program"
    return {"launcher": str(yabridge.YAB_DIR / launcher), "prefix": str(pfx), "app": app, "args": [kind, plugin, endpoint]}


def start(req: dict) -> tuple[subprocess.Popen, int]:
    """Start the host on the host side. Returns (process, its pid out there)."""
    # The shell says its pid, then becomes the launcher, which becomes Wine. The last argument is
    # where yabridge passes the DAW's pid; that one means nothing outside the DAW's sandbox.
    cmd = host.wrap(["sh", "-c", 'echo $$; exec "$@"', "sh", req["launcher"], *req["args"], "0"],
                    env={"WINEPREFIX": req["prefix"], "YABRIDGE_NO_WATCHDOG": "1", "VSTENV_DAW": req["app"]})
    if cmd[:2] == ["flatpak-spawn", "--host"]: cmd.insert(2, "--watch-bus")      # ends with this service, never without an owner
    kw = {} if host.in_flatpak() else {"env": {**os.environ, "WINEPREFIX": req["prefix"], "YABRIDGE_NO_WATCHDOG": "1", "VSTENV_DAW": req["app"]}}
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **kw)
    line = proc.stdout.readline().strip()
    return proc, int(line) if line.isdigit() else 0


def end(proc: subprocess.Popen, pid: int):
    """The DAW is gone: the host ends by itself when its sockets close; make sure it does."""
    for sig, wait in ((None, GRACE), (signal.SIGTERM, 2), (signal.SIGKILL, 2)):
        if sig and pid: host.sh(f"kill -{int(sig)} {pid} 2>/dev/null", timeout=10)
        try: proc.wait(wait); return
        except subprocess.TimeoutExpired: pass
    host.stop(proc)


class Service:
    def __init__(self, folder: Path | None = None):
        self.folder = folder or run_dir(); self.path = self.folder / "bridge.sock"
        self.live = 0; self.last = time.monotonic(); self.lock = threading.Lock(); self.sock: socket.socket | None = None

    def listen(self):
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.unlink(missing_ok=True)
        s = socket.socket(socket.AF_UNIX); s.bind(str(self.path)); os.chmod(self.path, 0o600); s.listen(128); self.sock = s

    def loop(self):
        while self.sock is not None:
            try: c, _ = self.sock.accept()
            except OSError: return
            with self.lock: self.live += 1
            threading.Thread(target=self._client, args=(c,), daemon=True).start()

    def _client(self, c: socket.socket):
        try: self.handle(c)
        except Exception as e: log("error:", type(e).__name__, str(e)[:200])
        finally:
            try: c.close()
            except OSError: pass
            with self.lock: self.live -= 1; self.last = time.monotonic()

    def idle(self, seconds: float) -> bool:
        with self.lock: return self.live == 0 and time.monotonic() - self.last > seconds

    def close(self):
        """Stop taking requests. The file goes first: a helper that finds none starts a new service."""
        self.path.unlink(missing_ok=True); s, self.sock = self.sock, None
        if s: s.close()

    def handle(self, c: socket.socket):
        c.settimeout(10)
        head = c.recv(4, socket.MSG_WAITALL)
        if len(head) != 4: return
        n = struct.unpack("=I", head)[0]
        try:
            if not 0 < n <= MAX_REQUEST: raise Refused("request too long")
            fields = os.fsdecode(c.recv(n, socket.MSG_WAITALL)).split("\0")[:-1]
            req = check(fields)
        except Refused as e:
            log("refused:", e); c.sendall(b"R" + str(e).encode()); return
        proc, pid = start(req)
        log(req["app"], "opened", req["args"][0], Path(req["args"][1]).name, "pid", pid)
        c.settimeout(None)
        try: c.sendall(b"K")
        except OSError: end(proc, pid); return
        def watch():                # the helper never writes again: readable means it is gone
            try: gone = c.recv(1) == b""
            except OSError: gone = True
            if gone and proc.poll() is None: log("its program is gone: ending pid", pid); end(proc, pid)
        threading.Thread(target=watch, daemon=True).start()
        rc = proc.wait(); log("pid", pid, "ended", rc)
        try: c.sendall(struct.pack("=i", rc & 255)); c.shutdown(socket.SHUT_RDWR)
        except OSError: pass


def main() -> int:
    from gi.repository import Gio, GLib
    loop = GLib.MainLoop(); svc = Service(); code = 0
    def acquired(*_):
        # only the owner of the name may replace the socket: a second copy never gets here
        svc.listen(); threading.Thread(target=svc.loop, daemon=True).start()
    def lost(*_): loop.quit()
    def tick():
        if svc.sock is not None and svc.idle(IDLE_EXIT): svc.close(); loop.quit(); return False
        return True
    owner = Gio.bus_own_name(Gio.BusType.SESSION, BUS_NAME, Gio.BusNameOwnerFlags.DO_NOT_QUEUE, None, acquired, lost)
    GLib.timeout_add_seconds(5, tick)
    loop.run(); Gio.bus_unown_name(owner)
    while svc.live: time.sleep(.5)          # name lost while plugins play: see them through
    return code


if __name__ == "__main__": raise SystemExit(main())
