"""Windows programs and plugins as large as the desktop shows everything else.

On a high-resolution screen the desktop tells X11 programs how large to draw through the
X resource Xft.dpi (96 is 100%, 192 is 200%). Wine does not read it: it uses LogPixels in
the registry, 96 unless somebody ran winecfg, so on a 3072x1728 laptop at 200% every
plugin came out at half its size (2026-12-29).

Here LogPixels follows Xft.dpi, unless the person chose a size (Health). It is looked at
again whenever something starts: a prefix moves between computers, and a laptop gets
docked. A Wine process reads the value once, as it starts, so what is open keeps its size.

- programs: apply(), from programs.run() and the setup pass;
- plugins in a DAW: SCRIPT, run by yabridge's host launcher (yabridge.py,
  LAUNCHER_SCALE_MARK). It does the same in sh, as the app is not running then.

Both keep `<choice> <LogPixels last written>` in STATE, inside the prefix. While that
matches the desktop nothing is written, so an ordinary start costs one xrdb call.
Desktops that enlarge X11 windows themselves (GNOME without native Xwayland scaling)
report 96, and 96 is right there: a second enlargement would double it.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import host, paths
from .progress import null_reporter

STATE = "vstenv-scaling"                 # in drive_c: "auto 192" or "150 144"
AUTO = "auto"
CHOICES = (AUTO, "100", "125", "150", "175", "200", "250", "300")
SCRIPT = paths.DATA / "scaling.sh"
KEY = r"HKCU\Control Panel\Desktop"
MARK = "# vstenv: the size of Windows plugins follows the desktop"


def snap(dpi: float) -> int:
    """LogPixels for an Xft.dpi: steps of 25%, 100% to 400%. Below 115% it is somebody's font
    size, not a high-resolution screen, and plugins drawn at 110% are only blurry."""
    if dpi < 110: return 96
    return max(96, min(384, int(dpi + 12) // 24 * 24))


def desktop_dpi() -> int | None:
    """The desktop's scale as LogPixels; None when it does not say (nothing is changed then)."""
    cp = host.desktop_tool(["xrdb", "-query"], timeout=5)
    m = re.search(r"^Xft\.dpi:\s*([0-9.]+)", cp.stdout or "", re.M) if cp is not None and cp.returncode == 0 else None
    try: return snap(float(m.group(1))) if m else None
    except ValueError: return None


def _registry_dpi(p) -> int:
    """The LogPixels Wine goes by. Another one, under Software\\Wine\\Fonts, is always 96 and counts for nothing."""
    try: text = (p.path / "user.reg").read_text(errors="replace")
    except OSError: return 96
    m = re.search(r'^\[Control Panel\\\\Desktop\][^\n]*\n(.*?)(?=^\[|\Z)', text, re.M | re.S | re.I)
    m = re.search(r'^"LogPixels"=dword:([0-9a-f]{8})', m.group(1), re.M | re.I) if m else None
    return int(m.group(1), 16) if m else 96


def state(p) -> tuple[str, int]:
    """(choice, LogPixels in use). Before the first time: automatic, unless the prefix already has
    a size of its own (winecfg) other than the desktop's, which then counts as the person's choice."""
    try:
        choice, dpi = (p.drive_c / STATE).read_text().split()
        if choice == AUTO or 100 <= int(choice) <= 400: return choice, int(dpi)
    except (OSError, ValueError): pass
    dpi = _registry_dpi(p)
    return (AUTO if dpi in (96, desktop_dpi()) else str(round(dpi / 0.96))), dpi


def wanted(choice: str) -> int | None:
    return desktop_dpi() if choice == AUTO else round(int(choice) * 0.96)


def apply(p, reporter=None, choice: str | None = None) -> bool:
    """Bring LogPixels in line with the choice (a new one, or the kept one). True when it changed."""
    r = null_reporter(reporter)
    kept, have = state(p)
    choice = choice or kept
    want = wanted(choice)
    if want is None: want = have                 # the desktop does not say: as it is
    if want != have:
        r.step(f"Size of Windows programs and plugins: {round(want / 0.96)}%")
        cp = p.run(["reg", "add", KEY, "/v", "LogPixels", "/t", "REG_DWORD", "/d", str(want), "/f"], timeout=60)
        if cp.returncode != 0:
            r.fail(f"reg exit {cp.returncode}"); return False      # not recorded: the next start tries again
        r.ok()
    f = p.drive_c / STATE
    if want != have or choice != kept or not f.exists(): paths.write_atomic(f, f"{choice} {want}\n")
    return want != have


# Plugins that multiply the DAW's scale by Windows' own: four times the size at 200%. Their
# yabridge host passes the DAW's on no more (editor_disable_host_scaling), which leaves Wine's.
SCALE_TWICE = ("Squash",)                # Minimal Audio, 1.4.0

def scales_twice(p) -> list[str]:
    """Those installed, as yabridge.toml names them (relative to their plugin folder)."""
    from . import yabridge
    try: dirs = yabridge.plugin_dirs(p)
    except Exception: return []
    return sorted({n + sfx for n in SCALE_TWICE for sfx in (".vst3", ".clap") for d in dirs if (Path(d) / (n + sfx)).exists()})


def words(p) -> str:
    choice, dpi = state(p)
    return f"{round(dpi / 0.96)}%, {'as the desktop' if choice == AUTO else 'your choice'}"


def script_text() -> str:
    return f'''#!/bin/sh
{MARK} (written by VST Environment; rewritten on each update)
# Run by yabridge's host launcher with WINEPREFIX and WINELOADER set, before the plugin's
# host starts. The rules are vstenv/scaling.py's.
f="$WINEPREFIX/drive_c/{STATE}"
[ -r "$f" ] || exit 0
read -r choice have < "$f"
[ "$choice" = {AUTO} ] || exit 0
command -v xrdb >/dev/null 2>&1 || exit 0
dpi=$(xrdb -query 2>/dev/null | sed -n 's/^Xft\\.dpi:[[:space:]]*\\([0-9][0-9]*\\).*/\\1/p' | head -n 1)
case "$dpi" in ''|*[!0-9]*|??????*) exit 0;; esac
if [ "$dpi" -lt 110 ]; then want=96; else want=$(( (dpi + 12) / 24 * 24 )); fi
[ "$want" -le 384 ] || want=384
[ "$want" != "$have" ] || exit 0
t=; command -v timeout >/dev/null 2>&1 && t="timeout 30"
$t "${{WINELOADER:-wine}}" reg add '{KEY}' /v LogPixels /t REG_DWORD /d "$want" /f >/dev/null 2>&1 </dev/null || exit 0
printf '%s %s\\n' "$choice" "$want" > "$f.$$" && mv -f "$f.$$" "$f"
echo "plugin size: $((want * 100 / 96))%, as the desktop"
'''


def write_script(reporter=None) -> bool:
    text = script_text()
    try:
        if SCRIPT.read_text() == text: return False
    except OSError: pass
    SCRIPT.parent.mkdir(parents=True, exist_ok=True)
    paths.write_atomic(SCRIPT, text); SCRIPT.chmod(0o755)
    return True
