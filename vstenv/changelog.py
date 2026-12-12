"""The change log: every release's notes, from the app's own metainfo file.

CI writes one <release> into data/io.github.dguedry.vstenv.metainfo.xml for
each version (from the subject of the commit it releases), and the Flatpak
installs that file into /app/share/metainfo, which is what GNOME Software and
other stores show. The app reads the same file, so its change log and the
stores always agree. Running from source, the repository's copy is read.
"""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from . import APP_ID

NAME = f"{APP_ID}.metainfo.xml"


@dataclass
class Release:
    version: str
    date: str = ""
    notes: list[str] = field(default_factory=list)


def metainfo_path() -> Path | None:
    """The installed metainfo file (Flatpak, then XDG data dirs), else the repository's."""
    dirs = ["/app/share"] + [d for d in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":") if d]
    for d in dirs:
        p = Path(d) / "metainfo" / NAME
        if p.is_file(): return p
    p = Path(__file__).resolve().parent.parent / "data" / NAME
    return p if p.is_file() else None


def _text(el) -> str:
    return " ".join("".join(el.itertext()).split())


def releases(path: Path | None = None) -> list[Release]:
    """Newest first, as the file lists them. Paragraphs and list items each become a note."""
    path = path or metainfo_path()
    if path is None: return []
    try: root = ET.parse(path).getroot()
    except (OSError, ET.ParseError): return []
    out = []
    for r in root.iter("release"):
        version = r.get("version", "").strip()
        if not version: continue
        notes = []
        desc = r.find("description")
        if desc is not None:
            for el in desc.iter():
                if el.tag in ("p", "li"):
                    t = _text(el)
                    if t: notes.append(t)
        out.append(Release(version, r.get("date", "").strip(), notes))
    return out


def as_text(rels: list[Release]) -> str:
    lines = []
    for r in rels:
        lines.append(f"{r.version}" + (f"  ({r.date})" if r.date else ""))
        lines += [f"  - {n}" for n in r.notes] or ["  -"]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n" if lines else "No change log found.\n"
