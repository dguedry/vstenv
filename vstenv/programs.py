"""Any Windows program in the prefix: list, run, install, uninstall.

Wine's menu builder is disabled in this prefix (no .desktop spam), so an
installed program is invisible once its installer closes. Two sources say what
is installed, both readable without starting Wine:

- the Uninstall keys installers write (HKLM, its Wow6432Node view, HKCU), parsed
  straight from the prefix's system.reg / user.reg: name, version, publisher,
  install location, icon exe, uninstall command;
- Start Menu shortcuts (.lnk, Shell Link binary format): target exe, arguments,
  working directory. Wine writes them with a LinkInfo block, which is where the
  target path lives.

Registry entries give the uninstaller; shortcuts give the launcher; the two are
merged by name. The prefix is tuned for audio software: Windows 10, a real C
runtime, Direct3D through DXVK, and .NET through Wine Mono when something
needs it (a vendor module asks for it, or the user installs it from the
Install tab). No embedded browser (Gecko) is installed: nothing supported
needs one. Vendor modules contribute extra program sources (Vendor.programs).
"""
import json, os, re, shlex, struct, threading, time
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from .progress import null_reporter
from .wine import Prefix
from . import quirks, launchwait, fmx

UNINSTALL_KEYS = (r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
                  r"Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall")
SKIP_NAMES = re.compile(r"^(Wine (Mono|Gecko)|Microsoft Visual C\+\+|Windows .*Runtime)", re.I)
NOT_A_LAUNCHER = re.compile(r"(unins|uninstall|setup|update|crash|helper)", re.I)
LIMITS = ("Windows installers and programs run with the environment's own Wine. Direct3D goes through DXVK; "
          ".NET is available once Wine Mono is installed (below); programs that need an embedded browser (Gecko) will not run.")

@dataclass
class Program:
    name: str
    version: str = ""
    publisher: str = ""
    exe: str = ""                 # Windows path of the launcher, "" if none known
    args: str = ""
    workdir: str = ""             # Windows path
    install_dir: str = ""         # Windows path
    uninstall: str = ""           # UninstallString as written by the installer
    sources: list = field(default_factory=list)   # "registry", "shortcut", "vendor", a vendor id
    @property
    def runnable(self) -> bool: return bool(self.exe)
    @property
    def vendor(self) -> str:
        """The vendor module this program belongs to ("" for none)."""
        from . import vendors
        v = vendors.for_program(self); return v.id if v else ""
    @property
    def background(self) -> bool:
        """Plumbing rather than something to open: a driver, a licence service, a
        runtime, an installer helper.

        An installer that expects a person to start the program leaves a Start
        Menu shortcut, and a vendor module names the programs it knows; what is
        left is known only to the uninstall registry. That alone would also catch
        a few real apps whose installers write no shortcut, so the vendors say
        which of theirs are openable (Vendor.programs) and the list below names
        the rest. Everything here still installs, runs and uninstalls as before:
        the flag only decides where the Programs page puts it."""
        if "shortcut" in self.sources: return False
        # A source that is neither of the two generic scans is a vendor module
        # saying "this is one of mine" -- it knows better than the heuristic.
        if any(s not in ("registry", "shortcut") for s in self.sources): return False
        return not any(k in self.name.lower() for k in _FOREGROUND_ANYWAY)

# Registry-only entries that are still programs a person opens: an installer
# that writes no Start Menu shortcut is not evidence of a background component.
_FOREGROUND_ANYWAY = ("software center", "install assistant", "mediabay", "license manager")

# --- Wine .reg files --------------------------------------------------------------------------
_ESCAPE = re.compile(r"\\(.)", re.S)

def _unescape(s: str) -> str:
    return _ESCAPE.sub(r"\1", s) if "\\" in s else s

# A hive is parsed once per change: the two files are several MB, every page
# of the GUI wanted them, and parsing both took seconds per refresh.
_hives: dict[str, tuple[tuple[int, int], dict]] = {}

def hive_sections(path: Path) -> dict[str, dict[str, str]]:
    """reg_sections() of a hive file, cached by its size and mtime. {} when the
    file is missing. The on-disk hive may lag a running wineserver by up to a
    minute; read the live registry (Prefix.reg_query) where that matters."""
    try: st = path.stat()
    except OSError: return {}
    stamp = (st.st_size, st.st_mtime_ns)
    hit = _hives.get(str(path))
    if hit and hit[0] == stamp: return hit[1]
    try: sections = reg_sections(path.read_text(encoding="utf-8", errors="replace"))
    except OSError: return {}
    _hives[str(path)] = (stamp, sections)
    return sections

def reg_sections(text: str) -> dict[str, dict[str, str]]:
    """{'Key\\Path': {'Name': 'string value'}} for a Wine .reg file. Only string
    values (plain, str(2): and the hex(1):/hex(2): form Wine saves a string in when it
    is empty or lacks its final NUL) and dwords (as decimal strings) are kept."""
    out: dict[str, dict[str, str]] = {}; cur = None
    lines = iter(text.splitlines())
    for line in lines:
        if line.startswith("["):
            key = line[1:line.rindex("]")] if "]" in line else line[1:]
            cur = out.setdefault(_unescape(key), {}); continue
        if cur is None or not line.startswith('"'): continue
        m = re.match(r'^"((?:[^"\\]|\\.)*)"=(.*)$', line)
        if not m: continue
        name, val = _unescape(m.group(1)), m.group(2)
        if val.startswith('"') and val.endswith('"'): cur[name] = _unescape(val[1:-1])
        elif val.startswith('str(2):"') and val.endswith('"'): cur[name] = _unescape(val[8:-1])
        elif val.startswith("dword:"): cur[name] = str(int(val[6:], 16))
        elif val.startswith(("hex(1):", "hex(2):")):
            # Cradle Hub registers its sign-in scheme with "URL Protocol"=hex(1): (empty)
            text_ = hex_string(val, lines)
            if text_ is not None: cur[name] = text_
    return out

def hex_string(val: str, lines) -> str | None:
    """The text of a .reg value written as hex(1):/hex(2): (UTF-16LE bytes, continued
    over lines ending in a backslash, which are taken from `lines`); None if malformed."""
    data = val.split(":", 1)[1]
    while data.endswith("\\"): data = data[:-1] + next(lines, "").strip()
    try: raw = bytes(int(b, 16) for b in data.split(",") if b.strip())
    except ValueError: return None
    return raw.decode("utf-16-le", errors="replace").split("\0", 1)[0]

def registry_programs(p: Prefix) -> list[Program]:
    out = []
    for regfile in (p.path / "system.reg", p.path / "user.reg"):
        sections = hive_sections(regfile)
        for key, vals in sections.items():
            if not any(key.lower().startswith(u.lower() + "\\") for u in UNINSTALL_KEYS): continue
            name = vals.get("DisplayName", "").strip()
            if not name or SKIP_NAMES.match(name) or vals.get("SystemComponent") == "1": continue
            icon = vals.get("DisplayIcon", "").split(",")[0].strip().strip('"')
            launcher = icon if icon.lower().endswith(".exe") and not NOT_A_LAUNCHER.search(Path(icon).name) else ""
            out.append(Program(name=name, version=vals.get("DisplayVersion", ""), publisher=vals.get("Publisher", ""),
                               exe=launcher, install_dir=vals.get("InstallLocation", ""),
                               uninstall=vals.get("UninstallString", ""), sources=["registry"]))
    return out

# --- Shell Link (.lnk) -------------------------------------------------------------------------
def parse_lnk(data: bytes) -> dict:
    """{'target', 'args', 'workdir', 'name'} from a Shell Link. Target comes from the
    LinkInfo block (LocalBasePath + CommonPathSuffix); missing pieces are ''."""
    res = {"target": "", "args": "", "workdir": "", "name": ""}
    if len(data) < 0x4C or data[:4] != b"L\0\0\0": return res
    flags = struct.unpack_from("<I", data, 0x14)[0]
    pos = 0x4C
    if flags & 0x01:                                            # HasLinkTargetIDList
        pos += 2 + struct.unpack_from("<H", data, pos)[0]
    if flags & 0x02:                                            # HasLinkInfo
        base = pos
        size, hsize, iflags, _vol, lbp_off, _cnrl, cps_off = struct.unpack_from("<7I", data, base)
        def cstr(off):
            if not off: return ""
            end = data.index(b"\0", base + off); return data[base + off:end].decode("cp1252", errors="replace")
        if iflags & 0x01:                                       # VolumeIDAndLocalBasePath
            res["target"] = cstr(lbp_off) + cstr(cps_off)
        pos = base + size
    unicode = bool(flags & 0x80)
    def sdata():
        nonlocal pos
        n = struct.unpack_from("<H", data, pos)[0]; pos += 2
        if unicode: s = data[pos:pos + 2 * n].decode("utf-16-le", errors="replace"); pos += 2 * n
        else: s = data[pos:pos + n].decode("cp1252", errors="replace"); pos += n
        return s.strip("\0")        # Wine counts the terminating NUL in the length
    try:
        if flags & 0x04: res["name"] = sdata()                  # HasName
        if flags & 0x08: rel = sdata(); res["target"] = res["target"] or rel   # HasRelativePath
        if flags & 0x10: res["workdir"] = sdata()               # HasWorkingDir
        if flags & 0x20: res["args"] = sdata()                  # HasArguments
    except (struct.error, IndexError): pass
    return res

NOT_A_LAUNCHER_NAME = re.compile(r"(unins|uninstall|setup|update)", re.I)   # shortcut names ("Uninstall", "… Setup (x64)")
UNINSTALL_ARGS = re.compile(r"(^|\s)(/x|/uninstall|--uninstall)(\s|$)", re.I)  # msiexec /x {guid}, and friends

def long_paths(p: Prefix, paths_: list[str]) -> dict[str, str]:
    """Wine's 8.3 short names (C:\\PROG~FBU\\…) resolved to long paths, in one
    winepath call; a path that cannot be resolved maps to itself. MSI-installed
    shortcuts carry such targets, which nothing outside Wine can open."""
    short = [x for x in dict.fromkeys(paths_) if "~" in x]
    if not short: return {}
    key = (str(p.path), tuple(short))
    if key in _long_paths_cache: return _long_paths_cache[key]      # the GUI lists programs often; 8.3 names do not move
    try:
        cp = p.run(["winepath", "-l", *short], timeout=120)
        out = cp.stdout.splitlines()
    except Exception: return {}
    res = {s: (l.strip() or s) for s, l in zip(short, out)} if len(out) >= len(short) else {}
    if res: _long_paths_cache[key] = res
    return res
_long_paths_cache: dict[tuple, dict[str, str]] = {}

def shortcut_programs(p: Prefix) -> list[Program]:
    roots = [p.drive_c / "ProgramData/Microsoft/Windows/Start Menu/Programs",
             p.user_dir / "AppData/Roaming/Microsoft/Windows/Start Menu/Programs",
             p.drive_c / "users/Public/Desktop", p.user_dir / "Desktop"]
    found = []
    for root in roots:
        if not root.is_dir(): continue
        for lnk in sorted(root.rglob("*.lnk")):
            # A StartUp folder (the live one, or the one setup moved aside) holds what starts
            # at login: background services, not what a person opens. Roland's RCMService.lnk
            # there replaced the Manager's own launcher, and Open started the service.
            if any(part.lower().startswith("startup") for part in lnk.relative_to(root).parts[:-1]): continue
            try: info = parse_lnk(lnk.read_bytes())
            except (OSError, ValueError, struct.error, IndexError): continue    # a shortcut cut short by a killed installer
            target = info["target"]
            if not target.lower().endswith(".exe"): continue
            if NOT_A_LAUNCHER_NAME.search(lnk.stem) or NOT_A_LAUNCHER.search(Path(target).name) or UNINSTALL_ARGS.search(info["args"] or ""): continue
            found.append((lnk, info))
    resolved = long_paths(p, [info["target"] for _, info in found] + [info["workdir"] for _, info in found if info["workdir"]])
    out, seen = [], set()
    for lnk, info in found:
        target = resolved.get(info["target"], info["target"]); workdir = resolved.get(info["workdir"], info["workdir"])
        low = target.lower()
        if low in seen: continue
        seen.add(low)
        parent = _win_parent(target)
        out.append(Program(name=lnk.stem, exe=target, args=info["args"], workdir=workdir or parent, install_dir=parent, sources=["shortcut"]))
    return out

def _win_parent(win_path: str) -> str:
    """Directory of a Windows path (pathlib on Linux would treat backslashes as part of the name)."""
    return str(PureWindowsPath(win_path).parent)

# --- merge -----------------------------------------------------------------------------------
def _norm(s: str) -> str: return re.sub(r"[^a-z0-9]", "", s.lower())

def _unversioned(s: str) -> str:
    """A name without a trailing version: "Native Access 3.27.1" -> "Native Access"."""
    return re.sub(r"\s+(?:version\s+)?v?\d+(\.\d+)+\s*$", "", s, flags=re.I) or s

def _bare(s: str) -> str:
    """Name without a leading vendor name ("Native Instruments Dirt" -> "dirt"), normalised."""
    from . import vendors
    n = _norm(s)
    for v in vendors.all():
        vn = _norm(v.name)
        if vn and n.startswith(vn) and len(n) > len(vn): return n[len(vn):]
    return n

def find_exe(p: Prefix, install_dir: str) -> str:
    """The most plausible launcher in an install directory: the largest .exe that
    is not an uninstaller or setup helper."""
    if not install_dir: return ""
    d = p.to_host(install_dir)
    if not d.is_dir(): return ""
    cands = [e for e in d.glob("*.exe") if not NOT_A_LAUNCHER.search(e.name)]
    if not cands: return ""
    best = max(cands, key=lambda e: e.stat().st_size)
    return install_dir.rstrip("\\") + "\\" + best.name

def _host_file(p: Prefix, winpath: str) -> Path | None:
    """The file a Windows path names, found the way Windows would, ignoring case
    (a shortcut may say "Program Files (x86)\\Arturia" for a folder Linux has as
    "ARTURIA"). None when it is not there."""
    f = p.to_host(winpath)
    if f.is_file(): return f
    parts = winpath.replace("/", "\\").split("\\")
    if len(parts) < 2 or not re.match(r"^[A-Za-z]:$", parts[0]): return None
    cur = p.to_host(parts[0] + "\\")
    for part in [x for x in parts[1:] if x]:
        try: hit = next((c for c in cur.iterdir() if c.name.lower() == part.lower()), None)
        except OSError: return None
        if hit is None: return None
        cur = hit
    return cur if cur.is_file() else None

def launcher_present(p: Prefix, prog: Program) -> bool:
    """Is the program's launcher on disk? If its shortcut or record points at a
    file that is gone, look where it may have moved -- the other Program Files
    folder, or its install folder -- and take that (prog.exe and workdir change).
    False when it is nowhere: the program was moved or removed, and starting it
    would only end in Wine's "failed to open" (exit 53, which read as "a DLL it
    needs is missing": Arturia MIDI Control Center, 2026-12-26)."""
    exe = prog.exe or ""
    # Only C: is looked at: a bare name or Wine's own is found by Wine, and another
    # drive (Z: is the host's /) may be out of this sandbox's sight or unplugged
    if not re.match(r"^c:\\", exe, re.I) or re.match(r"^c:\\windows\\", exe, re.I): return True
    if _host_file(p, exe) is not None: return True
    alts = []
    for a, b in (("\\program files (x86)\\", "\\Program Files\\"), ("\\program files\\", "\\Program Files (x86)\\")):
        i = exe.lower().find(a)
        if i >= 0: alts.append(exe[:i] + b + exe[i + len(a):]); break
    if prog.install_dir:
        found = find_exe(p, prog.install_dir)
        if found and found.rsplit("\\", 1)[-1].lower() == exe.rsplit("\\", 1)[-1].lower(): alts.append(found)
    for alt in alts:
        if _host_file(p, alt) is not None:
            old_dir = _win_parent(exe)
            prog.exe = alt
            if not prog.workdir or prog.workdir.rstrip("\\").lower() == old_dir.rstrip("\\").lower(): prog.workdir = _win_parent(alt)
            return True
    return False

def gone_words(prog: Program) -> str:
    return (f"{prog.name} is no longer where its menu entry points ({prog.exe}): it was moved or removed. "
            f"Install it again, then open it from VST Environment's Programs page.")

# One refresh of the GUI asks for this list several times: the Plugins page, the
# Programs page, and dcomp.program_exes() which walks it to read import tables.
# Each build reads the registry and the Start Menu (about two seconds), so the
# result is held for a few seconds -- long enough for one pass to reuse it,
# short enough that an install finishing is still picked up by the refresh that
# follows it. invalidate() drops it after anything that changes the prefix.
_CACHE: dict = {}
_CACHE_TTL = 8.0

def invalidate():
    """Forget the cached program list (after an install, uninstall or repair)."""
    _CACHE.clear()

def program_files_stamp(p: Prefix) -> tuple:
    """Modification times of Program Files, Program Files (x86) and the folders
    two levels inside them: an install or uninstall changes one of these. The
    page refreshes key their slower scans of those trees on it (webview2.host_exes,
    dcomp's bundled-runtime scan), about 200 stats instead of a full walk."""
    out = []
    for base in ("Program Files", "Program Files (x86)"):
        root = p.drive_c / base
        try: out.append((base, root.stat().st_mtime_ns))
        except OSError: continue
        try:
            for d in root.iterdir():
                if not d.is_dir(): continue
                out.append((d.name, d.stat().st_mtime_ns))
                try: out.extend((f"{d.name}/{x.name}", x.stat().st_mtime_ns) for x in d.iterdir() if x.is_dir())
                except OSError: pass
        except OSError: pass
    return tuple(sorted(out))

def installed(p: Prefix, fresh: bool = False) -> list[Program]:
    """Programs in the prefix, merged from the registry and Start Menu shortcuts.

    Cached briefly; pass fresh=True to force a re-read."""
    import time
    key = str(p.path)
    hit = _CACHE.get(key)
    if not fresh and hit is not None and time.monotonic() - hit[0] < _CACHE_TTL:
        return hit[1]
    out = _installed_uncached(p)
    _CACHE[key] = (time.monotonic(), out)
    return out

def _installed_uncached(p: Prefix) -> list[Program]:
    from . import vendors
    regs = registry_programs(p)
    for v in vendors.all():
        try: regs += v.programs(p)       # one vendor's trouble must not empty the whole program list
        except Exception: pass
    links = shortcut_programs(p)
    by_name: dict[str, Program] = {}
    def _same(a, b):                 # "Komplete Kontrol" (vendor) is "Native Instruments Komplete Kontrol" (registry)
        if _norm(a.name) == _norm(b.name) or _bare(a.name) == _bare(b.name): return True
        # "Native Access 3.27.1" (an electron-builder uninstall entry names its version) is
        # "Native Access": the list showed both after an update (2026-12-14)
        if _norm(_unversioned(a.name)) == _norm(_unversioned(b.name)): return True
        # A vendor's program and a registry record that start the same exe are one program
        if ("registry" in a.sources) != ("registry" in b.sources) and a.exe and b.exe and \
           a.exe.replace("/", "\\").lower() == b.exe.replace("/", "\\").lower(): return True
        return False
    for r in regs:
        k = _norm(r.name)
        if k not in by_name: k = next((n for n, c in by_name.items() if _same(c, r)), k)
        if k in by_name:                                         # HKLM + Wow6432Node duplicates: keep the fuller one
            cur = by_name[k]
            if "registry" in cur.sources and "registry" not in r.sources: cur.name = r.name   # the vendor's own name reads better
            for f in ("version", "publisher", "exe", "install_dir", "uninstall"):
                if not getattr(cur, f): setattr(cur, f, getattr(r, f))
            for s in r.sources:
                if s not in cur.sources: cur.sources.append(s)
        else: by_name[k] = r
    def _p(x):                       # BitRock and friends write registry paths with
        return (x or "").lower().replace("/", "\\")   # forward slashes; compare normalized
    launcher_by_name = set()         # programs whose launcher came from a shortcut carrying their own name
    for l in links:
        # The best owner: its name, then its exe, then the deepest folder holding the exe. The
        # first folder match used to win, so "C:\\Program Files\\KORG" (Software Pass) took the
        # TRITON shortcut from "C:\\Program Files\\KORG\\TRITON" and started TRITON (2026-12-14).
        match, best = None, -1
        for r in by_name.values():
            if _norm(l.name) == _norm(r.name) or _bare(l.name) == _bare(r.name) \
               or _norm(_unversioned(l.name)) == _norm(_unversioned(r.name)): score = 10**6
            elif r.exe and _p(l.exe) == _p(r.exe): score = 10**5
            elif r.install_dir and _p(l.exe).startswith(_p(r.install_dir).rstrip("\\") + "\\"): score = len(_p(r.install_dir).rstrip("\\"))
            else: continue
            if score > best: match, best = r, score
        if match:
            named = _norm(l.name) == _norm(match.name) or _bare(l.name) == _bare(match.name)
            # A shortcut that is merely in the program's folder (a helper, a second tool) does
            # not replace the launcher its own shortcut named.
            if named or id(match) not in launcher_by_name:
                match.exe, match.args, match.workdir = l.exe, l.args, l.workdir
                if named: launcher_by_name.add(id(match))
            if "shortcut" not in match.sources: match.sources.append("shortcut")
        else: by_name[_norm(l.name)] = l
    for prog in by_name.values():
        if not prog.exe: prog.exe = find_exe(p, prog.install_dir)
        if prog.exe and not prog.workdir: prog.workdir = _win_parent(prog.exe)
        if prog.exe and not prog.install_dir: prog.install_dir = prog.exe.rsplit("\\", 1)[0]   # registry records without InstallLocation
    return sorted(by_name.values(), key=lambda x: x.name.lower())

def find(p: Prefix, name: str) -> Program:
    progs = installed(p)
    exact = [x for x in progs if x.name.lower() == name.lower()]
    if exact: return exact[0]
    part = [x for x in progs if name.lower() in x.name.lower()]
    if len(part) == 1: return part[0]
    if not part: raise LookupError(f"no installed program matches '{name}' (vstenv programs lists them)")
    raise LookupError(f"'{name}' is ambiguous: " + ", ".join(x.name for x in part))

# --- actions ---------------------------------------------------------------------------------
def watch_plugins(p: Prefix, proc, on_new, interval: float = 15.0, sleep=time.sleep) -> None:
    """While `proc` runs, call `on_new()` each time new plugin files have
    appeared and stopped changing (one interval with no further change, so a
    half-copied bundle is not bridged). Returns when the program exits.

    A program can install plugins through a service of its own while it stays
    open -- Softube Central installs through its Installer Helper daemon -- so
    waiting for it to exit left a just-installed plugin invisible to the DAW
    (Softube Heartbeat, 2026-10-30)."""
    from . import yabridge
    try: seen = yabridge.plugin_signature(p)
    except Exception: return
    pending = None
    while proc.poll() is None:
        sleep(interval)
        try: now = yabridge.plugin_signature(p)
        except Exception: continue
        if now == seen: pending = None; continue
        if now == pending:                   # changed, then held still for an interval
            seen = now; pending = None
            if now: on_new()
        else: pending = now

def program_log_name(exe: str | None) -> str:
    """logs/<this> for a program started from exe (a Windows path or a bare file name)."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", (exe or "program").rsplit("\\", 1)[-1])
    name = re.sub(r"\.exe$", "", name, flags=re.I)[:60] or "program"
    return f"program-{name}.log"

def program_log(prog: Program) -> Path | None:
    """Where this launch's Wine output goes: logs/program-<exe>.log, the launch
    before kept as .log.1 (reopening after a crash must not wipe what the crash
    said). It holds Wine's errors, the crash report and how the program ended (crashlog.py).
    Until 2026-12-13 a program's output was dropped, and the UJAM App closing
    itself mid-install left nothing to read. None when it cannot be written."""
    from . import paths
    log = paths.LOGS / program_log_name(prog.exe or prog.name)
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        if log.exists(): log.replace(log.with_name(log.name + ".1"))
        return log
    except OSError: return None

def run(p: Prefix, prog: Program, reporter=None):
    """Start the program detached; returns the Popen (ends when the program exits)."""
    r = null_reporter(reporter)
    try:                                        # another computer, or a laptop docked since: as large as the desktop is now
        from . import scaling
        scaling.apply(p, r)
    except Exception: pass
    from . import vendors
    v = vendors.for_program(prog)
    if v is not None and "vendor" in prog.sources and v.is_manager_program(prog):
        before = launchwait.running_pids(p, v.manager_exe_names())
        proc = v.launch_manager(p, r)          # the vendor's manager has its own launch fixes
        proc.vstenv_window_watch = launchwait.watch_and_resync(p, v.manager_exe_names(), before=before)
        if v.helper_exe_names():   # its updates stop on "files in use": say so when one starts (inuse.py)
            from . import inuse
            proc.vstenv_inuse_watch = inuse.notify_while_running(p, v, proc)
        return proc
    why = v.cannot_run(p, prog) if v is not None else None
    if why: raise RuntimeError(f"{prog.name} cannot run here: {why}")
    if not prog.exe: raise RuntimeError(f"{prog.name} has no known launcher (only an uninstaller)")
    if not launcher_present(p, prog): raise RuntimeError(gone_words(prog))
    if prog.install_dir: quirks.apply(p, prog.name, prog.install_dir, r)
    try: fmx.apply_if_fmx(p, p.to_host(prog.exe), r)      # a FireMonkey GUI draws right only with GDI+
    except Exception: pass
    try:                                        # "No Direct3D 11" stops a program that imports it (exit 53)
        from . import recipes
        recipes.drop_impossible_gdi(p, prog.exe.rsplit("\\", 1)[-1], p.to_host(prog.exe), r)
    except Exception: pass
    try:
        from . import recipes, menu_colors
        if recipes.effective(p, "programs", prog.exe.rsplit("\\", 1)[-1])["desktop_menu_colors"][0] == "on": menu_colors.apply(p)
    except Exception: pass                      # colours are cosmetic: never block a launch
    try:                                        # the runtime updates itself into a new folder between passes
        from . import webview2
        webview2.write_dxvk_conf(p, r)
    except Exception: pass
    r.step(f"Starting {prog.name}")
    cwd = p.to_host(prog.workdir) if prog.workdir else None
    extra = quirks.launch_args(p, prog.name, prog.install_dir) if prog.install_dir else []
    if extra: r.log(f"launch arguments: {' '.join(extra)}")
    argv = [prog.exe, *(shlex.split(prog.args, posix=False) if prog.args else []), *extra]
    env = None
    if v is not None:
        venv = {k: val for k, val in (v.launch_env(p, prog) or {}).items() if k not in os.environ}
        if venv: env = venv; r.log("launch environment: " + ", ".join(f"{k}={val}" for k, val in venv.items()))
    try:
        from . import recipes
        renv = recipes.program_env(p, prog.exe.rsplit("\\", 1)[-1])
        if renv: env = {**(env or {}), **renv}; r.log("this program's settings: " + ", ".join(f"{k}={val}" for k, val in renv.items()))
    except Exception: pass                      # a setting that cannot be read never blocks a launch
    before = launchwait.running_pids(p, (prog.exe.rsplit("\\", 1)[-1],))   # already open: raised below if no new window
    log = program_log(prog)
    try:                                        # its last start did not open: this one shows what it loads and throws (diag.py)
        from . import diag
        if log is not None and "WINEDEBUG" not in os.environ and not (env or {}).get("WINEDEBUG") and diag.take_trace(prog.exe.rsplit("\\", 1)[-1]):
            env = {**(env or {}), "WINEDEBUG": diag.TRACE_DEBUG}
            with open(log, "a") as fh: fh.write(diag.TRACE_NOTE + "\n")
            r.log("this start is traced: the last one did not open")
    except Exception: pass
    proc = p.spawn(argv, cwd=str(cwd) if cwd and cwd.is_dir() else None, env=env, log=log)
    if v is not None and type(v).watch_program is not vendors.Vendor.watch_program:
        # this vendor observes the live program (Vendor.watch_program). Daemon
        # thread so the GUI can quit mid-run; proc.vstenv_watch lets the CLI
        # join it instead of exiting right after the spawn and killing it.
        def _watch(v=v):
            try: v.watch_program(p, prog, proc)
            except Exception: pass
        t = threading.Thread(target=_watch, daemon=True, name=f"watch:{prog.name}")
        t.start(); proc.vstenv_watch = t
    # The WM may maximize the window on sight, leaving Wine's idea of its position
    # stale and the pointer off (see launchwait.resync_if_maximized).
    proc.vstenv_window_watch = launchwait.watch_and_resync(p, (prog.exe.rsplit("\\", 1)[-1],), before=before)
    r.ok(prog.exe); return proc

_MSI_BY_CODE = re.compile(r"msiexec(?:\.exe)?\s+/[ix]\s*(\{[0-9a-f-]{36}\})", re.I)

_UNQUOTED_EXE = re.compile(r"([a-z]:\\.+?\.exe)(?:\s+(.*))?", re.I)

def uninstall_argv(uninstall: str) -> list[str]:
    """UninstallString -> argv for the prefix. Quoted exe + options, msiexec
    lines, or anything else through cmd /c (installers write shell-ish strings)."""
    s = uninstall.strip()
    if not s: return []
    if s.startswith('"'):
        end = s.find('"', 1)
        if end > 0: return [s[1:end], *shlex.split(s[end + 1:], posix=False)]
    if s.lower().startswith("msiexec"):
        # `MsiExec.exe /I{code}` (Steinberg, most WiX packages) opens the
        # maintenance wizard, whose Remove reports success and removes nothing
        # under Wine (see _remove_installed_msi). Removing by product code
        # works; it is silent, and the person has already confirmed.
        m = _MSI_BY_CODE.fullmatch(s)
        if m: return ["msiexec", "/x", m.group(1), "/qn"]
        return shlex.split(s, posix=False)
    if s.lower().startswith("cmd") or "&&" in s or ">" in s: return ["cmd", "/c", s]
    # An unquoted path with spaces (Softube Heartbeat: C:\Program Files\Softube\
    # Plug-Ins 64-bit\Uninstall Softube Heartbeat (x64).exe). Windows tries each
    # space as the end of the program; cmd stops at "C:\Program" and runs nothing.
    m = _UNQUOTED_EXE.fullmatch(s)
    if m: return [m.group(1), *shlex.split(m.group(2) or "", posix=False)]
    parts = shlex.split(s, posix=False)
    return parts if parts and parts[0].lower().endswith(".exe") else ["cmd", "/c", s]

def cmd_argv(p: Prefix, argv: list[str]) -> list[str]:
    """A `cmd /c <line>` argv that survives Wine. Wine rebuilds the Windows
    command line from argv and quotes an argument holding spaces as "...", with
    inner quotes as \\" -- which cmd does not unescape, so a quoted path in the
    line arrives mangled ("File not found") and nothing after && runs (Native
    Access's `cmd.exe /C del "<json>" && start "" "<setup>" REMOVE=TRUE`). The
    line goes into a batch file instead, which cmd reads exactly as written."""
    if len(argv) != 3 or argv[0].lower() != "cmd" or argv[1].lower() != "/c": return argv
    bat = p.drive_c / "windows/temp/vstenv-uninstall.bat"
    bat.parent.mkdir(parents=True, exist_ok=True)
    bat.write_bytes(("@echo off\r\n" + argv[2] + "\r\n").encode("utf-8"))
    return ["cmd", "/c", r"C:\windows\temp\vstenv-uninstall.bat"]

def uninstall(p: Prefix, prog: Program, reporter=None) -> int:
    """Run the program's own uninstaller interactively and wait."""
    r = null_reporter(reporter)
    argv = uninstall_argv(prog.uninstall)
    if not argv: raise RuntimeError(f"{prog.name} did not register an uninstaller; delete its folder from the prefix by hand")
    r.step(f"Uninstalling {prog.name}")
    cp = p.run(cmd_argv(p, argv), timeout=7200, capture=False)
    # NSIS (and InnoSetup) uninstallers copy themselves to a temp folder, start that
    # copy and return at once; the real work happens after our call comes back.
    wait_for_uninstaller(p, prog)
    (r.ok if cp.returncode == 0 else r.fail)(f"exit {cp.returncode}")
    return cp.returncode

# InstallAware setups (NI) uninstall by re-running the setup with REMOVE=TRUE.
UNINSTALLER_PROC = re.compile(r"(Au_\.exe|_iu[0-9a-z]*\.tmp|unins[0-9]*\.exe|uninstall|\bREMOVE=TRUE\b)", re.I)

def wait_for_uninstaller(p: Prefix, prog: Program, timeout=1800):
    """Block while an uninstaller (or its temp copy) still runs in the prefix."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        procs = [c for _, c in p.processes() if UNINSTALLER_PROC.search(c)]
        if not procs: return
        time.sleep(2)

# An installer's helper: something it started that is still installing after the
# process we ran returned. Wrappers unpack into Temp and run the real setup from
# there (iZotope, InnoSetup's is-*.tmp, NSIS), or hand off to msiexec. A product
# the installer offered to "run now" lives under Program Files and matches none
# of this, so it is not waited for.
INSTALLER_PROC = re.compile(r"(\\temp\\|\\tmp\\|msiexec|\bis-[0-9a-z]+\.tmp|_MEI\d+|setup|instal)", re.I)

# Crash-looping vendor manager/installer chains left behind after an install:
# `start.exe /exec` (Wine's launcher for a program the installer started), a
# still-running installer exe under Downloads, and the Electron helpers it keeps
# respawning (renderer/gpu/utility children with no main). See kill_respawning.
RESPAWNING_MANAGER = re.compile(
    r"(start\.exe /exec|\\Downloads\\.*\.exe|--type=(renderer|gpu-process|utility)|Product Portal|Product Manager)", re.I)

def wait_for_installer(p: Prefix, before: set[int], reporter=None, timeout=7200):
    """Block while a helper the installer started (a pid that was not there before
    it ran) is still installing. Returns the helpers seen."""
    r = null_reporter(reporter); seen = []; t0 = time.time()
    while time.time() - t0 < timeout:
        procs = [c for pid, c in p.processes() if pid not in before and INSTALLER_PROC.search(c)]
        if not procs:
            if seen: r.ok(", ".join(seen))
            return seen
        if not seen: r.step("Waiting for the setup the installer started")
        seen = list(dict.fromkeys(seen + [_exe_name(c) for c in procs]))
        time.sleep(2)
    r.fail(f"{', '.join(seen)} still running after {timeout // 60} min; not waiting any longer")
    return seen

def _exe_name(cmdline: str) -> str:
    """The program in a Windows command line: its first .exe, else its last .tmp/.msi."""
    exe = re.search(r"[^\\/]+?\.exe", cmdline, re.I)
    if exe: return exe.group(0)
    other = re.findall(r"[^\\/ ]+\.(?:tmp|msi)", cmdline, re.I)
    return other[-1] if other else cmdline[:60]

class InstallFailed(RuntimeError):
    """An installer exited non-zero: the environment is left alone. Carries
    what a person needs to try something else: the file, its technology, the
    exit code, the captured output, and what the output says (remedies.diagnose)."""
    def __init__(self, msg, installer: Path | None = None, tech: str = "unknown", exit_code: int | None = None,
                 log: Path | None = None, diagnosis: list | None = None, remedy: dict | None = None):
        super().__init__(msg)
        self.installer, self.tech, self.exit_code, self.log = installer, tech, exit_code, log
        self.diagnosis, self.remedy = diagnosis or [], remedy or {}

    def log_tail(self, chars=6000) -> str:
        try: return self.log.read_text(errors="replace")[-chars:] if self.log else ""
        except OSError: return ""

class InstallCancelled(InstallFailed):
    """The person cancelled the installer; not an error worth a red failure."""

# Windows installer exit codes that are not failures of ours.
_CANCELLED = {1602}        # ERROR_INSTALL_USEREXIT
_SUCCESS_REBOOT = {3010}   # ERROR_SUCCESS_REBOOT_REQUIRED -- done, as far as Wine cares

JOURNAL = "installs.jsonl"          # in logs/: one line per install attempt

def _journal(entry: dict):
    try:
        from . import paths
        paths.LOGS.mkdir(parents=True, exist_ok=True)
        with open(paths.LOGS / JOURNAL, "a", encoding="utf-8") as f: f.write(json.dumps(entry) + "\n")
    except OSError: pass

def journal(last: int = 20) -> list[dict]:
    """The most recent install attempts, newest first."""
    from . import paths
    try: lines = (paths.LOGS / JOURNAL).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError: return []
    out = []
    for line in reversed(lines[-last:]):
        try: out.append(json.loads(line))
        except ValueError: pass
    return out

def msi_product_code(installer: Path) -> str:
    """The .msi's ProductCode ("{GUID}"), "" when it cannot be read."""
    try:
        from .msi import Msi
        for row in Msi(installer).rows("Property"):
            if row.get("Property") == "ProductCode": return (row.get("Value") or "").strip()
    except Exception: pass
    return ""

def msi_installed(p: Prefix, code: str) -> bool:
    """Is this product registered in the prefix? The live registry, since the
    hive on disk can lag an install that just finished."""
    if not re.fullmatch(r"\{[0-9A-Fa-f-]{36}\}", code or ""): return False
    return any(p.reg_query(f"HKLM\\{u}\\{code}") or p.reg_query(f"HKCU\\{u}\\{code}") for u in UNINSTALL_KEYS)

def log_path(installer: Path) -> Path:
    """Where the output of the last run of this installer file is kept."""
    from . import paths
    return paths.LOGS / f"install-{re.sub(r'[^A-Za-z0-9._-]+', '_', Path(installer).stem)}.log"

def history(name: str, limit: int = 6) -> list[str]:
    """The last attempts at installing a file of this name, oldest first, one
    line each: when, with which remedy, how it ended and what the app made of
    it. For a shared report."""
    from . import paths
    out = []
    try: lines = (paths.LOGS / JOURNAL).read_text(errors="replace").splitlines()
    except OSError: return out
    for line in lines:
        try: e = json.loads(line)
        except ValueError: continue
        if e.get("file") != name: continue
        how = ", ".join(f"{k}={v}" for k, v in (e.get("remedy") or {}).items()) or "as is"
        end = "copied in as a program (not run)" if e.get("as_program") else f"exit {e.get('exit')} after {e.get('seconds')} s"
        out.append(f"{e.get('time', '?')} — {how}: {end}" + (" — " + " ".join(e["diagnosis"]) if e.get("diagnosis") else ""))
    return out[-limit:]

def _remove_installed_msi(p: Prefix, installer: Path, r) -> bool:
    """An .msi whose product is already installed opens its maintenance wizard
    (Change / Repair / Remove) instead of installing. Under Wine that wizard's
    Remove reports success and removes nothing, and packages that switch off
    Change and Repair (every Tauri app: the Mercurial Tones Hub) leave no other
    button, so the person can neither reinstall nor uninstall. Picking the
    installer again means "install it again": take the old copy out silently,
    which does work, so the ordinary install wizard runs."""
    try:
        code = msi_product_code(installer)
        if not msi_installed(p, code): return False
        r.step("Already installed: removing the old copy first")
        cp = p.run(["msiexec", "/x", code, "/qn"], timeout=1800)
        if cp.returncode == 0 or cp.returncode in _SUCCESS_REBOOT: r.ok("removed"); invalidate(); return True
        r.log(f"could not remove it (exit {cp.returncode}); the installer will show its own options")
    except Exception as e:
        r.log(f"could not check for an installed copy: {e}")
    return False

# Programs install() stopped because their installer had started them too early.
# They open again at the end of setup.after_change: settings a program reads as
# it starts (Direct3D overrides, browser flags) are written by that pass.
_REOPEN: dict[str, list[Program]] = {}
# The app sets this to look after such a program as after a click on Open
# (called with the program and its process): what it installs must be bridged.
on_reopened = None

def reopen_stopped(p: Prefix, reporter=None) -> int:
    """Start what install() stopped. Returns how many were started."""
    r = null_reporter(reporter); n = 0
    for prog in _REOPEN.pop(str(p.path), []):
        try: proc = run(p, prog, r)
        except Exception as e: r.log(f"{prog.name} did not open again: {e}"); continue
        n += 1
        if on_reopened is not None: on_reopened(prog, proc)
    return n

def _written_since(p: Prefix, exe: str, t0: float) -> bool:
    """Whether a program's file (C:\\...) was written after t0."""
    from .prefixes import _unix_path
    f = _unix_path(p, exe or "")
    try: return f is not None and f.stat().st_ctime >= t0
    except OSError: return False

def install(p: Prefix, installer: Path, reporter=None, remedy: dict | None = None) -> int:
    """Run any Windows installer interactively: .msi through msiexec, anything else
    as a program. Plugins it drops are bridged by the caller (yabridge.sync).

    `remedy` is a remedies.py settings dict for this run (unattended, an older
    Windows, another Direct3D, ...); with none given, one recorded for this
    file -- the person's own, or a shared recipe -- is used. The installer's
    output goes to logs/install-<file>.log and every attempt to logs/installs.jsonl,
    so a failure can be read afterwards and shared."""
    from . import remedies, recipes, paths
    r = null_reporter(reporter)
    installer = Path(installer)
    if not installer.is_file(): raise FileNotFoundError(f"installer not found: {installer}")
    tech = remedies.technology(installer)
    who = ""
    if remedy is None:
        try: remedy, who = recipes.install_settings(p, installer.name)
        except Exception: remedy = None
    fit = remedies.fitting(installer.name, remedy or {})
    if fit != dict(remedy or {}): r.log("an .msi is a setup, never the program itself: it runs as a setup")
    remedy = fit
    if tech == "burn" and (remedy or {}).get("as_program") != "on":
        # A WiX bundle's packages run .NET steps (inside rundll32) that the
        # prefix cannot run without a .NET runtime, and that ask it which
        # Windows this is: iLok License Support 6 refused both ways (#38).
        try:
            from . import mono, runtime
            runtime.rundll32_manifest(p); mono.install(p, r)
        except Exception as e: r.log(f"could not prepare .NET for this setup: {e}")
    r.step(f"Running installer: {installer.name}")
    r.log(f"installer technology: {remedies.TECH_LABEL.get(tech, tech)}")
    if remedy: r.log(f"with: {remedies.label(remedy)}" + (f" ({'your remedy' if who == 'you' else 'a shared recipe'})" if who else ""))
    if remedy.get("as_program") == "on":
        exe = remedies.install_as_program(p, installer, r)
        r.ok(f"installed as a program: {exe}")
        _journal({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "file": installer.name, "size": installer.stat().st_size,
                  "tech": tech, "remedy": remedy, "exit": 0, "seconds": 0, "as_program": exe})
        invalidate()
        return 0
    # If the desktop shell has stopped mapping Wine windows, the installer will
    # run with no window at all and look hung. Say so before it starts, rather
    # than leaving someone to wonder whether the installer is broken.
    try:
        from . import shellwedge
        sw = shellwedge.detect()
        if sw["wedged"]:
            r.log("The desktop is not mapping Wine windows: " + sw["why"])
    except Exception:
        pass
    had = installed(p)
    before = {(x.name, x.install_dir) for x in had}
    versions_before = {(x.name, x.install_dir, x.version) for x in had}
    pids_before = {pid for pid, _ in p.processes()}
    if installer.suffix.lower() == ".msi":
        _remove_installed_msi(p, installer, r)
        argv = ["msiexec", "/i", str(installer)]
    else:
        argv = [str(installer)]
        # Some "installers" are the vendor's own downloader (Jamstix 4 Manager),
        # run from here every time: a FireMonkey one needs its override now.
        try: fmx.apply_if_fmx(p, installer, r)
        except Exception: pass
    extra, env, cleanup = remedies.prepare(p, installer, remedy, tech)
    argv += extra
    # The installer's own output is the one thing that explains a failure
    # ("Library d3d9.dll ... not found"); keep it, per file.
    paths.LOGS.mkdir(parents=True, exist_ok=True)
    log = log_path(installer)
    t0 = time.time()
    try: cp = p.run(argv, timeout=7200, env=env or None, stderr_to=log)
    finally: cleanup()
    seconds = round(time.time() - t0, 1)
    entry = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "file": installer.name, "size": installer.stat().st_size,
             "tech": tech, "remedy": remedy, "exit": cp.returncode, "seconds": seconds, "log": log.name}
    # Some installers finish a complete install and still exit with a code of
    # their own (FL Studio 2026: 199, every time). What they left behind says
    # more than the code: a program that is new or has a new version, or one
    # whose program file was written during the run (a repair or reinstall of
    # the same version; installers keep the files' dates, so the change time).
    registered = []
    if cp.returncode not in (0, *_SUCCESS_REBOOT, *_CANCELLED):
        try: registered = [x.name for x in installed(p, fresh=True)
                           if (x.name, x.install_dir, x.version) not in versions_before or _written_since(p, x.exe, t0)]
        except Exception: registered = []
    if registered:
        r.ok(f"exit {cp.returncode}, but it installed {', '.join(registered)}")
        entry["registered"] = registered
    elif cp.returncode in _SUCCESS_REBOOT:
        # The installer finished and asked for a reboot, which a Wine prefix
        # does not need; treat it as the success it is.
        r.ok(f"exit {cp.returncode} (installed; the reboot it asks for is not needed here)")
    elif cp.returncode != 0:
        # An installer that failed wrote nothing worth reacting to, and the
        # steps below -- quirks, bridging, menu entries -- would spend a minute
        # adjusting the environment for an install that did not happen, which
        # reads as if it had. Stop here and say so. Codes vendors use for an
        # ordinary cancel are not failures: 1602 is "user cancelled" and 3010
        # is "needs a reboot", which under Wine means it finished.
        r.fail(f"exit {cp.returncode}")
        if cp.returncode in _CANCELLED:
            _journal(entry)
            raise InstallCancelled(f"{installer.name} was cancelled (exit {cp.returncode})", installer, tech, cp.returncode, log)
        try: text = log.read_text(errors="replace")[-20000:]
        except OSError: text = ""
        diagnosis = remedies.diagnose(tech, cp.returncode, text)
        # The next run overwrites the log; what it said has to survive in the
        # journal for a later "this fixed it" report to say what it fixed.
        _journal(dict(entry, diagnosis=diagnosis))
        for line in diagnosis: r.log(line)
        raise InstallFailed(f"{installer.name} failed (exit {cp.returncode}); nothing was changed",
                            installer, tech, cp.returncode, log, diagnosis, remedy)
    else:
        r.ok(f"exit {cp.returncode}")
    _journal(entry)
    # The process we ran may be only a wrapper: the real setup it unpacked and
    # started keeps installing after it returns (iZotope's does), and bridging
    # before that finishes misses every plugin it is about to drop.
    wait_for_installer(p, pids_before, r)
    # Some vendor installers leave their Electron manager running (iZotope's
    # Product Portal, launched via `start.exe /exec`), and it crash-loops under
    # Wine: a supervisor relaunches it every few seconds, thrashing the shared
    # wineserver until unrelated plugins deadlock. Stop anything the installer
    # started that is still respawning, but never a program that was already
    # running before this install (a plugin host in a DAW).
    orphans = [c for pid, c in p.processes() if pid not in pids_before and RESPAWNING_MANAGER.search(c)]
    if orphans:
        r.step("Stopping the installer's crash-looping manager")
        n = p.kill_respawning(lambda c: RESPAWNING_MANAGER.search(c) is not None, r, spare=frozenset(pids_before))
        r.ok(f"{n} process(es): {', '.join(sorted({_exe_name(c) for c in orphans}))}")
    for prog in installed(p):                      # quirks for what this installer added or replaced, not for
        if not prog.install_dir: continue          # every program already in the prefix (a FabFilter install
        if (prog.name, prog.install_dir) in before: continue   # is not the moment to talk about IK's bundle)
        done = quirks.apply(p, prog.name, prog.install_dir, r)
        # Installers offer "run it now" and start the program before this point:
        # that instance has neither the bundle edits nor the launch arguments
        # (IK Product Manager's first run then fails every request). Replace it.
        if prog.exe and (done or quirks.launch_args(p, prog.name, prog.install_dir)):
            exe = prog.exe.rsplit("\\", 1)[-1]
            if p.is_running(exe):
                r.log(f"{prog.name}: the installer started it without its fixes; it opens again once they are in place")
                p.kill_exe(exe); _REOPEN.setdefault(str(p.path), []).append(prog)
    return cp.returncode
