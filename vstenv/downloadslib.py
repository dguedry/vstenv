"""Sample libraries kept in the Downloads folder.

Wine maps the Windows Downloads folder to the user's real ~/Downloads, and
some vendor apps download libraries there unless told otherwise: SINE Player
puts every Orchestral Tools collection in it by default. People clear their
Downloads folder, and gigabytes of samples go with it. SINE then says "mic
position file is missing" and nothing points at the cause (seen on the dev
machine: 34 Berlin Free Orchestra instruments gone).

Two findings:
- present: library folders that sit in Downloads now, found by the vendors'
  own sample file types. Still fine, but one clean-up away from gone.
- missing: libraries a vendor app registered under Downloads whose folder no
  longer exists (SINE's library database, Native Instruments ContentDirs).
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from .vendors import Check

# File and folder suffixes that only a vendor's sample library has. Installers
# and archives (.zip, .iso, .exe) are left out on purpose: a downloaded
# installer in Downloads is normal.
SIGNATURES = {
    ".otmeta": "Orchestral Tools", ".otmf": "Orchestral Tools",
    ".nicnt": "Native Instruments", ".nkx": "Native Instruments", ".nkc": "Native Instruments",
    ".ncw": "Native Instruments",
    ".vstsound": "Steinberg",
    ".ufs": "UVI",
}
MAX_DEPTH = 4
MAX_ENTRIES = 50000          # stop walking a huge Downloads folder after this many entries

def downloads_dirs(p) -> list[Path]:
    """The real folders behind Windows' Downloads and ~/Downloads. Left out when
    Downloads is the home folder itself (then everything would look 'in Downloads')."""
    home = Path.home().resolve()
    out = []
    for cand in (p.user_dir / "Downloads", Path.home() / "Downloads"):
        try: r = cand.resolve()
        except OSError: continue
        if r.is_dir() and r != home and r != Path("/") and r not in out: out.append(r)
    return out

def _resolve(path: Path) -> Path:
    """Follow the prefix's user-folder symlinks (drive_c/users/<me>/Downloads -> ~/Downloads);
    the missing tail of a deleted folder stays as it is."""
    try: return path.resolve()
    except OSError: return path

def _top(path: Path, roots: list[Path]) -> tuple[Path, str] | None:
    """(root, first folder under it) when path lies inside one of the roots."""
    for root in roots:
        try: rel = path.relative_to(root)
        except ValueError: continue
        if rel.parts: return root, rel.parts[0]
    return None

def scan(root: Path, max_depth=MAX_DEPTH, max_entries=MAX_ENTRIES) -> dict[str, str]:
    """{folder directly under root: vendor} for every top folder holding a library file."""
    found: dict[str, str] = {}
    seen = 0
    stack = [(root, 0, None)]
    while stack:
        d, depth, top = stack.pop()
        if top is not None and top in found: continue
        try: entries = list(os.scandir(d))
        except OSError: continue
        for e in entries:
            seen += 1
            if seen > max_entries: return found
            t = top if top is not None else e.name
            vendor = SIGNATURES.get(os.path.splitext(e.name)[1].lower())
            if vendor:
                found.setdefault(t, vendor)
                if top is not None: break
                continue
            try: is_dir = e.is_dir(follow_symlinks=False)
            except OSError: is_dir = False
            if is_dir and depth < max_depth: stack.append((Path(e.path), depth + 1, t))
    return found

def sine_db(p) -> Path:
    return p.user_dir / "AppData" / "Local" / "Orchestral Tools" / "SINE Player" / "SINELibrary.db"

def sine_paths(p) -> list[tuple[str, str]]:
    """(instrument title, mic position file as a Windows path) from SINE's library database."""
    db = sine_db(p)
    if not db.exists(): return []
    try:
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)
        try:
            return [(t or "", f or "") for t, f in c.execute(
                "select i.title, m.filePath from t_micPosition m left join t_instrument i "
                "on i.instrument_key = m.micposition_instrument")]
        finally: c.close()
    except sqlite3.Error:
        return []

def status(p) -> dict:
    """{"roots": [...], "present": [(vendor, folder path)], "missing": [(vendor, what, count)]}."""
    roots = downloads_dirs(p)
    out = {"roots": roots, "present": [], "missing": []}
    if not roots: return out
    for root in roots:
        for name, vendor in sorted(scan(root).items()):
            out["present"].append((vendor, root / name))
    # SINE: instruments whose mic files were registered under Downloads and are gone.
    gone: set[str] = set()
    for title, win in sine_paths(p):
        if not win: continue
        host = _resolve(p.to_host(win))
        hit = _top(host, roots)
        if hit and not (hit[0] / hit[1]).exists(): gone.add(title or hit[1])
    if gone: out["missing"].append(("Orchestral Tools", "SINE Player instruments", len(gone)))
    # Native Instruments: ContentDirs registered under Downloads that no longer exist.
    from . import vendors
    for v in vendors.all():
        dirs = getattr(v, "content_dirs", None)
        if dirs is None: continue
        try: wins = dirs(p)
        except Exception: continue
        lost = 0
        for win in wins:
            host = _resolve(p.to_host(win))
            hit = _top(host, roots)
            if hit and not host.exists(): lost += 1
        if lost: out["missing"].append((v.name, f"{v.name} libraries", lost))
    return out

def _names(present, limit=3) -> str:
    names = [f"{path.name} ({vendor})" for vendor, path in present[:limit]]
    more = len(present) - limit
    return ", ".join(names) + (f" and {more} more" if more > 0 else "")

def check(p) -> Check:
    name = "sample libraries are not kept in Downloads"
    try: st = status(p)
    except Exception as e: return Check(name, True, f"not checked: {str(e)[:80]}")
    if st["missing"]:
        what = "; ".join(f"{n} {label}" for _vendor, label, n in st["missing"])
        detail = (f"Missing: {what}. They were downloaded into your Downloads folder, and that folder no "
                  "longer has them (cleared or deleted). Download them again from the vendor's app, and first "
                  "set its library or content folder to a place outside Downloads, such as a Music or "
                  "sample-library folder.")
        if st["present"]: detail += f" Still in Downloads: {_names(st['present'])}."
        return Check(name, False, detail, fix="re-download in the vendor's app to a folder outside Downloads")
    if st["present"]:
        return Check(name, False,
                     f"Your Downloads folder holds sample libraries: {_names(st['present'])}. Clearing "
                     "Downloads would delete them, and the instruments would stop loading. Move them with the "
                     "vendor's app (its settings have a library or content folder) to a place outside Downloads.",
                     fix="move the library in the vendor's app to a folder outside Downloads")
    return Check(name, True, "none found in Downloads" if st["roots"] else "no Downloads folder")
