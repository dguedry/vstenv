"""Run Wine on the host from inside the Flatpak sandbox.

wineserver addresses its clients by pid (tgkill, ptrace, process_vm_readv).
Every `flatpak run` is its own pid namespace and the host is another, so a
wineserver in one namespace cannot serve a client in another: Electron's
renderer dies at once, Chromium's process broker fails, the server can spin
forever. DAWs load NI plugins on the host, so the prefix's wineserver has to
live on the host, and therefore so does every Wine process this app starts.

flatpak-spawn --host asks the Flatpak session helper to run a command in the
host session (permission --talk-name=org.freedesktop.Flatpak). The binary is
still the app's own pinned Wine build under the app's data directory, never
the distribution's wine. Outside Flatpak commands run directly.
"""
import os, shutil, subprocess
from pathlib import Path

FLATPAK_INFO = Path("/.flatpak-info")
# Variables that must never reach a Wine program. VS Code exports the first in its
# terminals; an Electron app started with it runs as plain Node and exits at once.
UNSET = ("ELECTRON_RUN_AS_NODE",)

def in_flatpak() -> bool:
    return FLATPAK_INFO.exists()

# Host commands inherit the environment of the Flatpak session helper, fixed when it
# started. Started before the desktop was (an SSH login first, or kept from an earlier
# login), it has no DISPLAY or a dead XAUTHORITY: Wine then falls back to its Wayland
# driver, where typing into JUCE programs did not work (Fedora KDE VM, 2026-12-22).
# The desktop's own values are in the systemd user environment. The sandbox's DISPLAY
# is no help: Flatpak renumbers the X display inside it.
DISPLAY_VARS = ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY")
_display_env: dict | None = None

def _host_out(cmd: list[str]) -> str:
    try: return subprocess.run(["flatpak-spawn", "--host", *cmd], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError): return ""

def display_env() -> dict:
    """The desktop's display variables when the session helper lacks working ones,
    else {}. Asked once per run."""
    global _display_env
    if _display_env is not None: return _display_env
    probe = _host_out(["sh", "-c", 'printf "%s\\n" "$DISPLAY"; [ -z "$XAUTHORITY" ] || [ -r "$XAUTHORITY" ] && echo ok'])
    lines = probe.splitlines()
    if not probe or (len(lines) >= 2 and lines[0] and lines[-1] == "ok"):
        _display_env = {}; return _display_env      # working (or the host cannot be asked)
    manager = dict(l.split("=", 1) for l in _host_out(["systemctl", "--user", "show-environment"]).splitlines() if "=" in l)
    _display_env = {k: manager[k] for k in DISPLAY_VARS if manager.get(k) and "$" not in manager[k]}
    if "DISPLAY" not in _display_env: _display_env = {}
    return _display_env

def wrap(cmd: list[str], env: dict | None = None, cwd: str | os.PathLike | None = None) -> list[str]:
    """The argv that runs `cmd` on the host with `env` added to the host session
    environment (unchanged outside Flatpak; the caller merges env then)."""
    if not in_flatpak(): return list(cmd)
    out = ["flatpak-spawn", "--host", *(f"--unset-env={v}" for v in UNSET)]
    if cwd: out.append(f"--directory={cwd}")
    env = {**display_env(), **(env or {})}
    out += [f"--env={k}={v}" for k, v in env.items()]
    return out + ["--", *cmd]

def _kw(env: dict | None, cwd, kw: dict) -> dict:
    if in_flatpak():
        kw.pop("cwd", None)             # passed as --directory
    else:
        merged = {k: v for k, v in os.environ.items() if k not in UNSET}
        if env: merged.update(env)
        kw["env"] = merged
        if cwd: kw["cwd"] = cwd
    return kw

def stop(proc: subprocess.Popen, grace: float = 5.0):
    """End a command started here that overran. In the sandbox the process we hold is
    flatpak-spawn: it passes SIGTERM on to the host command but cannot pass SIGKILL, so
    a plain kill() ended only the messenger and left the Wine program running on the
    host behind a step that had been reported as failed (checked 2026-12-12: after TERM
    the host process was gone, after KILL it was still there). TERM first, then KILL."""
    try: proc.terminate()
    except OSError: return
    try: proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try: proc.kill()
        except OSError: pass

def run(cmd: list[str], env: dict | None = None, cwd=None, **kw) -> subprocess.CompletedProcess:
    timeout = kw.get("timeout")
    if timeout is None or not in_flatpak(): return subprocess.run(wrap(cmd, env, cwd), **_kw(env, cwd, kw))
    # subprocess.run's own timeout SIGKILLs: see stop()
    kw.pop("timeout"); data = kw.pop("input", None); check = kw.pop("check", False)
    if kw.pop("capture_output", False): kw["stdout"] = kw["stderr"] = subprocess.PIPE
    if data is not None: kw["stdin"] = subprocess.PIPE
    with subprocess.Popen(wrap(cmd, env, cwd), **_kw(env, cwd, kw)) as proc:
        try: out, err = proc.communicate(data, timeout=timeout)
        except subprocess.TimeoutExpired:
            stop(proc)
            try: proc.communicate(timeout=5)
            except (subprocess.TimeoutExpired, ValueError, OSError): pass
            raise
    cp = subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
    if check: cp.check_returncode()
    return cp

def popen(cmd: list[str], env: dict | None = None, cwd=None, **kw) -> subprocess.Popen:
    return subprocess.Popen(wrap(cmd, env, cwd), **_kw(env, cwd, kw))

def sh(script: str, env: dict | None = None, timeout=60) -> str:
    """Run a POSIX sh script on the host (for /proc scans: the sandbox's /proc
    only shows the sandbox). Returns stdout."""
    try:
        return run(["sh", "-c", script], env=env, capture_output=True, text=True, timeout=timeout).stdout
    except (subprocess.TimeoutExpired, OSError):
        return ""

def available() -> tuple[bool, str]:
    """Can we reach the host? Outside Flatpak always; inside, only with the
    org.freedesktop.Flatpak portal permission."""
    if not in_flatpak(): return True, "not sandboxed: Wine runs directly"
    if not shutil.which("flatpak-spawn"): return False, "flatpak-spawn not found in the sandbox"
    try:
        cp = subprocess.run(["flatpak-spawn", "--host", "--", "true"], capture_output=True, text=True, timeout=20)
    except (subprocess.TimeoutExpired, OSError) as e:
        return False, f"flatpak-spawn --host failed: {e}"
    if cp.returncode != 0:
        return False, "the sandbox may not run commands on the host (needs --talk-name=org.freedesktop.Flatpak): " + (cp.stderr.strip().splitlines() or ["?"])[-1]
    return True, "Wine processes run on the host (flatpak-spawn --host), in the same pid namespace as DAW plugins"


def which(name: str) -> str | None:
    """Path of a program on the HOST (the sandbox's PATH says nothing about the
    desktop the user actually runs)."""
    if not in_flatpak():
        import shutil
        return shutil.which(name)
    out = sh(f"command -v {name}", timeout=20).strip()
    return out or None

def desktop_tool(cmd: list[str], timeout=30) -> subprocess.CompletedProcess | None:
    """Run a desktop-database tool (xdg-mime, update-desktop-database) on the
    host, where the menu and mime databases it edits live. None when the tool
    is missing there or fails to start; nothing else is worth failing over."""
    if which(cmd[0]) is None: return None
    try: return run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError): return None

def notify(summary: str, body: str = "") -> None:
    """A desktop notification, shown by the host's notification daemon. Best
    effort: background work (e.g. an install finished behind a vendor app's
    back) should be announced, never fail over a missing notify-send."""
    from . import APP_ID, APP_NAME
    desktop_tool(["notify-send", "--app-name", APP_NAME, "--icon", APP_ID,
                  summary, *([body] if body else [])], timeout=15)
