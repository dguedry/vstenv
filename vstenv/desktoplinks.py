"""Keep Windows shortcuts off the Linux desktop.

A new Wine prefix links the Windows Desktop folder to the user's real
~/Desktop. Every installer that "creates a desktop shortcut" then drops a
Windows .lnk file there. A Linux desktop cannot start those: double-clicking
one opens it as an unknown file. vstenv already gives every program a working
entry in the desktop's app menu (menu.py), so the .lnk files are only clutter.

Instead, the Windows Desktop becomes a real folder inside the prefix: Windows
programs still find a Desktop and still write their shortcuts, and
programs.shortcut_programs still reads them to find what was installed.
Shortcuts that already sit on ~/Desktop are moved into it (only .lnk files;
anything else on the desktop is left alone).

Wine re-creates the link only over an empty folder (shell32 rmdir()s it
first), so a small desktop.ini keeps the folder from ever being empty.
"""
from __future__ import annotations

import os
from pathlib import Path

from .progress import null_reporter

KEEP = "desktop.ini"
KEEP_TEXT = "[.ShellClassInfo]\r\n; vstenv: Windows shortcuts stay in the prefix, not on the Linux desktop.\r\n"

def status(p) -> dict:
    """{"linked": the Windows Desktop is a link out of the prefix, "target": where it points, "shortcuts": .lnk files there}."""
    d = p.user_dir / "Desktop"
    if not d.is_symlink(): return {"linked": False, "target": None, "shortcuts": []}
    t = Path(os.path.realpath(d))
    lnks = sorted(x for x in t.glob("*.lnk") if x.is_file()) if t.is_dir() else []
    return {"linked": True, "target": t, "shortcuts": lnks}

def _ours(p, lnk: Path) -> bool:
    """A shortcut to a program in this prefix. The real desktop also holds the .lnk files
    of the person's other Wine setups (Lutris, ~/.wine): those are not ours to move."""
    try:
        from .programs import parse_lnk
        target = parse_lnk(lnk.read_bytes())["target"]
        return bool(target) and p.to_host(target).exists()
    except Exception: return False

def apply(p, reporter=None) -> int:
    """Make the Windows Desktop a folder in the prefix and move the .lnk files
    already on the linked desktop into it. Returns how many were moved."""
    r = null_reporter(reporter)
    r.step("Windows shortcuts stay off the Linux desktop")
    d = p.user_dir / "Desktop"
    if not p.user_dir.is_dir(): r.skip("no Windows user folder yet"); return 0
    st = status(p)
    moved = 0
    if st["linked"]:
        d.unlink()
        d.mkdir()
        for lnk in st["shortcuts"]:
            dest = d / lnk.name
            if dest.exists() or not _ours(p, lnk): continue
            try: os.replace(lnk, dest); moved += 1
            except OSError: pass
    elif not d.exists():
        d.mkdir(parents=True)
    keep = d / KEEP
    if not keep.exists():
        try: keep.write_text(KEEP_TEXT)
        except OSError: pass
    if st["linked"]:
        r.ok(f"moved {moved} shortcut{'s' if moved != 1 else ''} from {st['target']} into the prefix" if moved
             else "the Windows Desktop is now a folder in the prefix")
    else:
        r.skip("already a folder in the prefix")
    return moved
