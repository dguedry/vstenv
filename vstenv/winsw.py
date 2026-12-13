"""Windows services that WinSW wraps, run under Wine.

WinSW is the .NET service wrapper that node-windows and many installers use: a
copy of winsw.exe renamed after the service, beside an XML file naming the
program to keep running. `winsw install` registers the service through WMI
(System.Management), which Wine Mono does not have, so it fails and the
service never exists. The UJAM App's "UJAM Install Service" is one (#50: the
app said "Could not connect to Installation Service" and could not install
plugins).

vstenv-winsw.exe (tools/winswhost, shipped in the wine-fixes package and copied
into the prefix) does what WinSW's service does from the same XML. This module
finds WinSW XML files that have no service, registers vstenv-winsw.exe for
them under the XML's own service id (so the vendor's `net start <id>` works),
and starts them; it removes the ones whose XML has since been deleted (the
vendor uninstalled its service). It runs after every install and, while a
program is open, every few seconds, because the vendor app sets its service up
while it runs and then waits for it.
"""
from __future__ import annotations

import os, re, shutil, tempfile
from pathlib import Path

from .progress import null_reporter
from . import winefixes

EXE = "vstenv-winsw.exe"
TOPS = ("Program Files", "Program Files (x86)", "ProgramData")
DEPTH = 4                 # node-windows puts it in <script folder>\daemon: Program Files\UJAM\UJAM-Service\daemon
SERVICES_RE = re.compile(r"^\[System\\\\(?:ControlSet001|CurrentControlSet)\\\\Services\\\\([^\\\]]+)\]", re.I | re.M)
IMAGE_RE = re.compile(r'^"ImagePath"=(?:str\(2\):)?"((?:[^"\\]|\\.)*)"', re.M)


def source(p) -> Path | None:
    """The packaged vstenv-winsw.exe in the Wine build, None until wine-fixes has it."""
    if getattr(p, "build", None) is None or not winefixes.has(p.build, EXE): return None
    f = winefixes.dest(p.build, EXE)
    return f if f.is_file() else None


def target(p) -> Path: return p.drive_c / "windows/system32" / EXE


def _text(xml: Path) -> str:
    try:
        if xml.stat().st_size > 256 * 1024: return ""
        return xml.read_text(encoding="utf-8-sig", errors="replace")
    except OSError: return ""


def _element(text: str, tag: str) -> str:
    m = re.search(rf"<{tag}(?:\s[^>]*)?>(.*?)</{tag}>", text, re.S | re.I)
    if not m: return ""
    v = m.group(1).strip()
    for a, b in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'"), ("&amp;", "&")): v = v.replace(a, b)
    return v


def find(p) -> list[dict]:
    """WinSW services set up in the prefix: an <id>.xml whose <service> names an
    <executable>, beside the renamed winsw.exe. Each is {id, name, description, xml}."""
    out = []
    for top in TOPS:
        root = p.drive_c / top
        if not root.is_dir(): continue
        base = str(root).count(os.sep)
        for d, dirs, files in os.walk(root):
            if d.count(os.sep) - base >= DEPTH: dirs[:] = []
            exes = {f.lower() for f in files if f.lower().endswith(".exe")}
            for f in files:
                if not f.lower().endswith(".xml") or f[:-4].lower() + ".exe" not in exes: continue
                xml = Path(d) / f
                text = _text(xml)
                if "<service" not in text or "<executable" not in text: continue
                sid = _element(text, "id")
                if not sid or not re.fullmatch(r"[\w .\-]{1,200}", sid): continue
                out.append({"id": sid, "name": _element(text, "name") or sid,
                            "description": _element(text, "description"), "xml": xml})
    return out


_reg_cache: dict[str, tuple[tuple, dict]] = {}

def registered(p) -> dict[str, str]:
    """Services in the prefix, lower-cased name -> ImagePath, read from system.reg
    (no Wine process: this is asked every few seconds while a program is open;
    the file is read again only when it has changed)."""
    f = p.path / "system.reg"
    try: st = f.stat(); key = (st.st_mtime_ns, st.st_size)
    except OSError: return {}
    hit = _reg_cache.get(str(f))
    if hit and hit[0] == key: return dict(hit[1])
    try: text = f.read_text(errors="replace")
    except OSError: return {}
    out, starts = {}, list(SERVICES_RE.finditer(text))
    for i, m in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        img = IMAGE_RE.search(text, m.end(), end)
        out[m.group(1).lower()] = img.group(1).replace('\\"', '"').replace("\\\\", "\\") if img else ""
    _reg_cache[str(f)] = (key, out)
    return dict(out)


def _xml_of(image: str) -> str | None:
    """The XML path in one of our ImagePaths, None for anyone else's service."""
    m = re.match(rf'\s*"?[^"]*\\{re.escape(EXE)}"?\s+"([^"]+)"', image, re.I)
    return m.group(1) if m else None


def pending(p, clean=True) -> tuple[list[dict], list[str]]:
    """(WinSW services with no service registered, our services whose XML is gone;
    the second is not looked for when clean is False)."""
    found = find(p)
    if not found and not clean: return [], []
    regs = registered(p)
    todo = [s for s in found if s["id"].lower() not in regs]
    if not clean: return todo, []
    stale = [name for name, image in regs.items()
             if (x := _xml_of(image)) is not None and not p.to_host(x).is_file()]
    return todo, stale


def _install_exe(p, src: Path) -> None:
    dst = target(p)
    try:
        if dst.is_file() and dst.read_bytes() == src.read_bytes(): return
    except OSError: pass
    dst.parent.mkdir(parents=True, exist_ok=True)
    # a new file, not a rewrite: a running service keeps the copy it started from
    fd, tmp = tempfile.mkstemp(dir=dst.parent, prefix=".vstenv-winsw.")
    os.close(fd)
    shutil.copyfile(src, tmp); os.replace(tmp, dst)


def ensure(p, reporter=None, clean=True) -> list[str]:
    """Register and start the WinSW services that have none; remove ours whose XML
    is gone (not while a program is open: clean=False). Returns the ids registered."""
    todo, stale = pending(p, clean)
    if not todo and not stale: return []
    r = null_reporter(reporter)
    for name in stale:
        p.sc("stop", name); p.sc("delete", name)
    if not todo: return []
    r.step("Windows services set up with WinSW")
    src = source(p)
    if src is None:
        r.skip("waiting for the next Wine fixes: " + ", ".join(s["name"] for s in todo)); return []
    _install_exe(p, src)
    done = []
    for s in todo:
        bin_path = f'C:\\windows\\system32\\{EXE} "{p.to_win(s["xml"])}"'
        # sc wants "binPath=" and its value as separate tokens (see vendors/ni/rescan.py)
        p.sc("create", s["id"], "binPath=", bin_path, "start=", "auto", "DisplayName=", s["name"])
        if s["description"]: p.sc("description", s["id"], s["description"])
        p.sc("start", s["id"])
        if s["id"].lower() in registered(p): done.append(s["id"])
    left = [s["name"] for s in todo if s["id"] not in done]
    if left: r.fail("could not register: " + ", ".join(left))
    else: r.ok(", ".join(s["name"] for s in todo))
    return done
