"""Copy the environment to another computer.

A copy is the whole prefix (every program, plugin, library, sign-in and
activation in it), the app's settings, and any sample libraries outside the
prefix that the person chooses to take along. It travels as a file (a USB disk,
another drive) or straight to the other computer over SSH. The app's Wine, its
logs and its downloads stay behind: setup on the new computer provisions its
own for that machine.

The copy keeps the prefix's Windows identity (MachineGuid and the rest of the
registry), so activations held in it carry over. The price is that both
computers now look like the same machine to the vendors' licence systems; the
old copy must not be used any more, and the app says so: before the copy, and
afterwards with a banner (MARKER) until the environment there is removed.

What changes on the way in (relocate): the new computer may have another user
name, another home and other disks, so every place the prefix names a host
path is rewritten:
  * the Windows profile folder drive_c/users/<user> and C:\\users\\<user> in
    the registry and in settings files;
  * Z:\\home\\<old> and /home/<old> (and the app's data folder);
  * sample libraries moved to a new place, or found at a new place;
  * drive letters (dosdevices) that pointed at a library folder, and the
    links in drive_c that pointed outside it; device letters (d:: -> /dev/sdf)
    belong to the old machine's disks and are dropped (Wine makes its own).
Binary registry values (hex:) are left alone: vendors keep library paths as
strings.

Archive layout (an uncompressed tar: sample libraries are compressed already):
  vstenv-copy.json      the manifest, first, so an import can ask its questions
                        before reading 50 GB
  data/...              paths.DATA without the rebuildable parts (SKIP_DATA)
  config/...            paths.CONFIG
  libraries/libN/...    each library taken along
  vstenv-copy.end       last: an archive without it was cut short
A drive that refuses files over 4 GB (FAT32) gets the archive in parts
(name.vstenv, name.vstenv.2, ...), started when the drive says "too big".

Over SSH the same layout lands in ~/.cache/vstenv/incoming on the other
computer (rsync: an interrupted copy resumes), the manifest last; the app there
finds it on start and offers to finish the import.
"""
from __future__ import annotations

import shlex
import errno, getpass, json, os, re, shutil, socket, subprocess, tarfile, tempfile, time
from dataclasses import dataclass, field, asdict
from pathlib import Path

from . import paths, host
from .progress import null_reporter

FORMAT = 1
SUFFIX = ".vstenv"
MANIFEST = "vstenv-copy.json"
END = "vstenv-copy.end"
MARKER = paths.DATA / "copied-away.json"
INCOMING = paths.CACHE / "incoming"

# Under paths.DATA: rebuilt by setup on the new computer, or meaningless there.
SKIP_DATA = {"wine", "logs", "tools", "copied-away.json", "flatpak-daws.json", "last-run-version", "after-change.sig",
             "install-count.json", "scripts-sent.json", "questions.json", "compat-sent.json", "compat-cache.json", "launches.json"}   # checkin.py: a copy is another computer, with a number of its own
# Under the prefix: scratch space nobody misses.
SKIP_PREFIX = (re.compile(r"^drive_c/windows/temp/"), re.compile(r"^drive_c/users/[^/]+/AppData/Local/Temp/", re.I),
               re.compile(r"^drive_c/users/[^/]+/Temp/", re.I))
# Settings files worth reading and rewriting (by extension; never binary formats,
# whose lengths and checksums a rewrite would break).
TEXT_EXT = {".xml", ".json", ".ini", ".cfg", ".conf", ".config", ".settings", ".prefs", ".preferences",
            ".plist", ".yaml", ".yml", ".toml", ".properties"}
TEXT_MAX = 4 << 20
USER_FOLDERS = ("Desktop", "Documents", "Downloads", "Music", "Pictures", "Videos", "Templates")
SYSTEM_ROOTS = ("/usr", "/etc", "/opt", "/proc", "/sys", "/dev", "/run", "/var", "/tmp", "/boot",
                "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/snap", "/nix", "/srv", "/root")

# ---- small helpers ---------------------------------------------------------------

def _under(p: str, root: str) -> bool:
    p, root = p.rstrip("/") or "/", root.rstrip("/") or "/"
    return p == root or p.startswith(root + "/") or root == "/"

def human(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB": return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1000
    return str(n)

def unix_user() -> str:
    """The name Wine gives the profile folder (drive_c/users/<name>): $USER first."""
    return os.environ.get("USER") or getpass.getuser()

def _vtuple(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.+-]", v)[:4])

def tree_size(root: Path, skip=None) -> int:
    """Bytes under root (files and links, not following links)."""
    total = 0
    root = Path(root)
    if root.is_symlink() or root.is_file():
        try: return root.lstat().st_size
        except OSError: return 0
    for dirpath, dirs, files in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        if skip: dirs[:] = [d for d in dirs if not skip(os.path.join(rel, d) if rel != "." else d)]
        for f in files:
            try: total += os.lstat(os.path.join(dirpath, f)).st_size
            except OSError: pass
    return total

def dosdevices(prefix: Path) -> dict[str, str]:
    """Drive letter ('d') -> host directory, for the letters that name a folder
    (not the '::' device entries)."""
    out = {}
    dd = Path(prefix) / "dosdevices"
    try: entries = list(dd.iterdir())
    except OSError: return out
    for e in entries:
        if len(e.name) == 2 and e.name[1] == ":" and e.is_symlink():
            t = os.readlink(e)
            out[e.name[0].lower()] = t if t.startswith("/") else os.path.normpath(os.path.join(dd, t))
    return out

# ---- finding the libraries outside the prefix -------------------------------------

_WIN_PATH = re.compile(r"""(?<![A-Za-z])([A-Za-z]):((?:[\\/]{1,2}[^\\/"'<>|\r\n\t*?\x00]+)+)""")

def _text_files(drive_c: Path):
    """Settings files in the prefix worth reading (not windows/, not huge)."""
    for dirpath, dirs, files in os.walk(drive_c):
        if dirpath == str(drive_c): dirs[:] = [d for d in dirs if d.lower() != "windows"]
        for f in files:
            low = f.lower()
            ext = os.path.splitext(low)[1]
            if ext not in TEXT_EXT: continue
            fp = os.path.join(dirpath, f)
            try:
                st = os.lstat(fp)
                if not (0 < st.st_size <= TEXT_MAX) or os.path.islink(fp): continue
            except OSError: continue
            yield Path(fp)

def _decode(raw: bytes) -> tuple[str, str]:
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"): return raw.decode("utf-16", errors="surrogatepass"), "utf-16"
    return raw.decode("utf-8", errors="surrogateescape"), "utf-8"

def _encode(text: str, enc: str) -> bytes:
    if enc == "utf-16": return text.encode("utf-16", errors="surrogatepass")   # writes the BOM back
    return text.encode("utf-8", errors="surrogateescape")

def _win_refs(text: str):
    for m in _WIN_PATH.finditer(text):
        comps = [c for c in re.split(r"[\\/]+", m.group(2)) if c]
        if comps: yield m.group(1).lower(), comps

def referenced_dirs(prefix: Path) -> set[str]:
    """Host directories the prefix's registry and settings files name through a
    drive letter other than C:."""
    drives = dosdevices(prefix)
    out = set()
    def add(letter, comps):
        if letter == "c": return
        root = drives.get(letter)
        if root is None: return
        p = os.path.normpath(os.path.join(root, *comps))
        if os.path.isdir(p): out.add(p)
    for reg in ("system.reg", "user.reg", "userdef.reg"):
        try: text = (Path(prefix) / reg).read_text(errors="replace")
        except OSError: continue
        text = text.replace("\\\\", "\\")
        for letter, comps in _win_refs(text): add(letter, comps)
    for f in _text_files(Path(prefix) / "drive_c"):
        try: text, _ = _decode(f.read_bytes())
        except OSError: continue
        if ":" not in text: continue
        for letter, comps in _win_refs(text): add(letter, comps)
    return out

def _excluded(p: str, prefix: Path, home: Path) -> bool:
    p = p.rstrip("/") or "/"
    h = str(home)
    if p == "/" or p == h: return True
    if any(_under(p, r) for r in SYSTEM_ROOTS): return True
    for own in (str(prefix), str(paths.DATA), str(paths.CACHE), str(paths.CONFIG)):
        if _under(p, own) or _under(own, p): return True      # inside it, or one of its parents
    if _under(p, h):
        first = os.path.relpath(p, h).split("/")[0]
        if first.startswith("."): return True                  # dot-folders: app data, fonts, caches
        if p == os.path.join(h, first) and first in USER_FOLDERS: return True
    return False

@dataclass
class Library:
    id: str
    path: str
    size: int = 0
    via: str = ""          # "drive D:", "settings", "link"
    letter: str = ""       # set when a drive letter points straight at it

def find_libraries(prefix: Path, home: Path | None = None, sizes=True) -> list[Library]:
    """Folders outside the prefix that it uses: drive letters that point at a
    folder, links in drive_c that leave it, and folders its registry or settings
    name (a sample library's location). Nested ones collapse to the outermost."""
    prefix = Path(prefix); home = Path(home or Path.home())
    found: dict[str, tuple[str, str]] = {}
    for letter, target in dosdevices(prefix).items():
        if letter in ("c", "z"): continue
        if os.path.isdir(target) and not _excluded(target, prefix, home):
            found[os.path.normpath(target)] = (f"drive {letter.upper()}:", letter)
    users = prefix / "drive_c" / "users"
    for dirpath, dirs, files in os.walk(prefix / "drive_c"):
        if dirpath == str(prefix / "drive_c"): dirs[:] = [d for d in dirs if d.lower() != "windows"]
        for n in dirs + files:
            fp = os.path.join(dirpath, n)
            if not os.path.islink(fp): continue
            t = os.readlink(fp)
            if not t.startswith("/"): continue
            if os.path.dirname(fp).startswith(str(users)) and n in USER_FOLDERS: continue
            if os.path.isdir(t) and not _excluded(t, prefix, home): found.setdefault(os.path.normpath(t), ("link", ""))
    for d in referenced_dirs(prefix):
        if not _excluded(d, prefix, home): found.setdefault(d, ("settings", ""))
    keep: list[str] = []
    for p in sorted(found, key=lambda s: (len(s), s)):
        if not any(_under(p, k) for k in keep): keep.append(p)
    libs = []
    for i, p in enumerate(sorted(keep)):
        via, letter = found[p]
        libs.append(Library(id=f"lib{i}", path=p, via=via, letter=letter, size=tree_size(Path(p)) if sizes else 0))
    return libs

# ---- the manifest ------------------------------------------------------------------

@dataclass
class Manifest:
    format: int
    app_version: str
    created: str
    source_host: str
    user: str
    home: str
    data: str
    config: str
    prefix: str
    libraries: list[dict] = field(default_factory=list)     # Library dicts; "copied": bool
    size: int = 0

    @classmethod
    def load(cls, d: dict) -> "Manifest":
        if d.get("format") != FORMAT: raise RuntimeError("This copy was made by a different version of the app's copy format.")
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**known)

    def copied(self) -> list[dict]: return [l for l in self.libraries if l.get("copied")]

def _manifest(p, libs: list[Library], chosen: set[str], size: int) -> Manifest:
    from . import __version__
    return Manifest(format=FORMAT, app_version=__version__, created=time.strftime("%Y-%m-%d %H:%M"),
                    source_host=socket.gethostname(), user=unix_user(), home=str(Path.home()),
                    data=str(paths.DATA), config=str(paths.CONFIG), prefix=str(p.path),
                    libraries=[{**asdict(l), "copied": l.id in chosen} for l in libs], size=size)

# ---- what goes in ------------------------------------------------------------------

def _skip_data(rel: str) -> bool:
    rel = rel.replace(os.sep, "/")
    top = rel.split("/")[0]
    if top in SKIP_DATA: return True
    if top == "prefix":
        sub = rel[len("prefix/"):] + "/"
        return any(r.match(sub) for r in SKIP_PREFIX)
    return False

def _sources(libs: list[Library], chosen: set[str]) -> list[tuple[Path, str, object]]:
    """(local root, archive root, skip function)."""
    out = [(paths.DATA, "data", _skip_data)]
    if paths.CONFIG.is_dir(): out.append((paths.CONFIG, "config", None))
    out += [(Path(l.path), f"libraries/{l.id}", None) for l in libs if l.id in chosen]
    return out

def estimate(libs: list[Library], chosen: set[str]) -> int:
    return sum(tree_size(root, skip) for root, _a, skip in _sources(libs, chosen))

# Wine's own processes: the session, not anything a person opened
WINE_OWN = {"services.exe", "winedevice.exe", "plugplay.exe", "svchost.exe", "rpcss.exe", "lsass.exe", "explorer.exe",
            "conhost.exe", "start.exe", "wineboot.exe", "winemenubuilder.exe", "spoolsv.exe", "winmgmt.exe", "wuauserv.exe", "termsv.exe"}

def _exe_of(cmd: str, keep_case: bool = False) -> str:
    """The program's file name (lower case) of a Windows command line, '' for a Linux one."""
    m = re.search(r'(?i)([^\\/"]+\.exe)\b', cmd)
    return (m.group(1) if keep_case else m.group(1).lower()) if m else ""

def background_exes(p) -> set[str]:
    """Programs that run on their own while Wine is up: Wine's own, every registered
    Windows service (NI's, PACE's, Bonjour, Edge Update) and the vendors' helpers. They
    never exit by themselves, so a check for "nothing running" never passed while they
    ran, and Restart Wine starts them again (its wineboot)."""
    from . import programs, vendors
    out = set(WINE_OWN)
    try: secs = programs.reg_sections((p.path / "system.reg").read_text(errors="replace"))
    except OSError: secs = {}
    for k, v in secs.items():
        parts = k.lower().split("\\")
        if len(parts) == 4 and parts[0] == "system" and parts[2] == "services" and v.get("ImagePath"):
            out.add(_exe_of(v["ImagePath"]))
    for vd in vendors.all():
        try: out |= {x.lower() for x in vd.helper_exe_names()}
        except Exception: pass
    out.discard("msiexec.exe")        # the Windows Installer service: a running one is an install
    out.discard("")
    return out

def open_programs(p) -> list[str]:
    """Windows programs and plugins (in a DAW: yabridge-host.exe) running in the environment,
    the background services left out; their names, each once."""
    bg = background_exes(p); seen = []
    for _pid, cmd in p.processes():
        exe = _exe_of(cmd, keep_case=True)
        if exe and exe.lower() not in bg and exe not in seen: seen.append(exe)
    return seen

PLUGIN_HOSTS = ("yabridge-host.exe", "yabridge-host-32.exe")

def _check_idle(p, reporter=None):
    """Nothing a person opened may run while the environment is copied; the background
    services are stopped here (they start again with the next Windows program)."""
    r = null_reporter(reporter)
    if p is None or not p.exists: raise RuntimeError("There is no environment to copy.")
    busy = open_programs(p)
    if busy:
        words = ["plugins in your DAW" if b.lower() in PLUGIN_HOSTS else b[:-4] for b in busy]
        words = list(dict.fromkeys(words))
        raise RuntimeError("Still open: " + ", ".join(words[:6]) + (" and more" if len(words) > 6 else "")
                           + ". Close them (and your DAW), then copy again: a copy taken while they run can miss "
                           "their latest settings.")
    if not p.processes() and not p.wineserver_running(): return
    r.step("Stopping Wine's background services (they start again when you next open a program)")
    left = p.kill()
    for _ in range(0 if left else 30):
        if not p.wineserver_running() and not [c for _x, c in p.processes() if _exe_of(c)]: r.ok(); return
        time.sleep(0.5)
    r.fail("Wine did not stop")
    if left:
        r.log(left)
        raise RuntimeError("Wine's background services did not stop. Restart your computer, then copy again before "
                           "you open your DAW.")
    r.log("Still running: " + ", ".join(f"{_exe_of(c)} ({x})" for x, c in p.processes() if _exe_of(c))[:400])
    raise RuntimeError("Wine's background services did not stop. Use Health → Restart Wine, then copy again.")

def mark_copied_away(where: str):
    MARKER.parent.mkdir(parents=True, exist_ok=True)
    MARKER.write_text(json.dumps({"when": time.strftime("%Y-%m-%d %H:%M"), "to": where}))

def copied_away() -> dict | None:
    try: return json.loads(MARKER.read_text())
    except (OSError, ValueError): return None

def dismiss_copied_away():
    """The person has read that the environment was copied: the window stops saying it. The
    marker stays, for Health; another copy writes a new one, and the message is back."""
    c = copied_away()
    if c: paths.write_atomic(MARKER, json.dumps({**c, "dismissed": time.strftime("%Y-%m-%d %H:%M")}))

LICENCE_WARNING = ("After copying, you can no longer use the environment on this computer. The copy keeps "
                   "this computer's Windows identity and your activations, so the licence systems (iLok, Native Access, "
                   "Steinberg, Arturia and others) see the new computer as this one, and running both copies can get "
                   "licences deactivated or flagged. When the new computer works, remove the environment here. "
                   "A vendor that also checks the hardware may ask you to sign in once on the new computer.")

# ---- archive: writing ---------------------------------------------------------------

class SplitWriter:
    """A write-only file that starts a new part when the drive refuses a larger
    file (EFBIG: FAT32's 4 GB limit). Parts: name, name.2, name.3, ..."""
    def __init__(self, path: Path, on_bytes=None, part_limit: int | None = None):
        self.base = Path(path); self.parts = [self.base]; self.on_bytes = on_bytes
        self.limit = part_limit; self._in_part = 0; self.total = 0
        self.fd = os.open(self.base, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    def _next(self):
        os.close(self.fd)
        nxt = self.base.with_name(f"{self.base.name}.{len(self.parts) + 1}")
        self.parts.append(nxt); self._in_part = 0
        self.fd = os.open(nxt, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    def write(self, b) -> int:
        mv = memoryview(b); n = len(mv)
        while mv:
            room = len(mv) if self.limit is None else self.limit - self._in_part
            if room <= 0: self._next(); continue
            try: w = os.write(self.fd, mv[:room])
            except OSError as e:
                if e.errno == errno.EFBIG and self._in_part > 0: self._next(); continue
                raise
            if w == 0: self._next(); continue
            mv = mv[w:]; self._in_part += w; self.total += w
            if self.on_bytes: self.on_bytes(self.total)
        return n
    def flush(self): pass
    def close(self):
        if self.fd is not None: os.fsync(self.fd); os.close(self.fd); self.fd = None

def _remove_parts(base: Path):
    for f in _parts(base):
        try: f.unlink()
        except OSError: pass

def _parts(base: Path) -> list[Path]:
    base = Path(base); out = [base] if base.exists() else []
    i = 2
    while (nxt := base.with_name(f"{base.name}.{i}")).exists(): out.append(nxt); i += 1
    return out

def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes):
    import io
    ti = tarfile.TarInfo(name); ti.size = len(data); ti.mtime = int(time.time()); ti.mode = 0o644
    tar.addfile(ti, io.BytesIO(data))

def _add_tree(tar: tarfile.TarFile, root: Path, arc: str, skip, r, unreadable: list):
    root = Path(root)
    tar.add(str(root), arcname=arc, recursive=False)
    for dirpath, dirs, files in os.walk(root):
        rel = os.path.relpath(dirpath, root); rel = "" if rel == "." else rel
        if skip: dirs[:] = [d for d in dirs if not skip(os.path.join(rel, d))]
        dirs.sort()
        for n, is_file in [(d, False) for d in dirs] + [(f, True) for f in sorted(files)]:
            relp = os.path.join(rel, n)
            if skip and is_file and skip(relp): continue
            fp = os.path.join(dirpath, n)
            try:
                if is_file and not os.path.islink(fp) and not os.access(fp, os.R_OK):
                    unreadable.append(fp); continue
                tar.add(fp, arcname=f"{arc}/{relp}", recursive=False)
            except PermissionError: unreadable.append(fp)

def default_archive_name() -> str:
    return f"vstenv-{socket.gethostname()}-{time.strftime('%Y-%m-%d')}{SUFFIX}"

def export_archive(p, dest: Path, libs: list[Library], chosen: set[str], reporter=None,
                   part_limit: int | None = None) -> list[Path]:
    """Write the copy to `dest` (a folder: a file named for this computer and
    today is made in it; or a file name). Returns the parts written."""
    r = null_reporter(reporter)
    _check_idle(p, r)
    dest = Path(dest)
    out = dest / default_archive_name() if dest.is_dir() else dest
    if not out.name.endswith(SUFFIX): out = out.with_name(out.name + SUFFIX)
    r.step("Measuring what to copy")
    total = estimate(libs, chosen); r.ok(human(total))
    free = shutil.disk_usage(out.parent).free
    if free < total + (64 << 20):
        raise RuntimeError(f"{out.parent} has {human(free)} free; the copy needs {human(total)}.")
    man = _manifest(p, libs, chosen, total)
    r.step(f"Writing {out.name}")
    last = [0.0]
    def on_bytes(n):
        now = time.monotonic()
        if now - last[0] > 0.5: last[0] = now; r.progress(n, total, f"{human(n)} of {human(total)}")
    unreadable: list[str] = []
    _remove_parts(out)
    w = SplitWriter(out, on_bytes, part_limit)
    try:
        with tarfile.open(fileobj=w, mode="w|", format=tarfile.PAX_FORMAT, bufsize=1 << 20) as tar:
            _add_bytes(tar, MANIFEST, json.dumps(asdict(man), indent=1).encode())
            for root, arc, skip in _sources(libs, chosen):
                _add_tree(tar, root, arc, skip, r, unreadable)
            _add_bytes(tar, END, b"complete\n")
        w.close()
    except BaseException:
        try: w.close()
        except OSError: pass
        _remove_parts(out); raise
    r.ok(f"{human(w.total)} in {len(w.parts)} file(s)" if len(w.parts) > 1 else human(w.total))
    for f in unreadable[:20]: r.log(f"not readable, left out: {f}")
    if unreadable: r.log(f"{len(unreadable)} file(s) could not be read and were left out")
    mark_copied_away(str(out))
    return w.parts

# ---- archive: reading ---------------------------------------------------------------

class PartsReader:
    """The parts of a split archive read as one stream."""
    def __init__(self, parts: list[Path], on_bytes=None):
        self.parts = list(parts); self.i = 0; self.f = open(self.parts[0], "rb"); self.on_bytes = on_bytes; self.total = 0
    def read(self, n=-1) -> bytes:
        out = bytearray()
        while n < 0 or len(out) < n:
            b = self.f.read(-1 if n < 0 else n - len(out))
            if b:
                out += b; continue
            if self.i + 1 >= len(self.parts): break
            self.f.close(); self.i += 1; self.f = open(self.parts[self.i], "rb")
        self.total += len(out)
        if self.on_bytes: self.on_bytes(self.total)
        return bytes(out)
    def close(self): self.f.close()

def _first_part(path: Path) -> Path:
    m = re.match(rf"^(.*{re.escape(SUFFIX)})\.(\d+)$", Path(path).name)
    return Path(path).with_name(m.group(1)) if m else Path(path)

def read_manifest(source: Path) -> Manifest:
    """The manifest of an archive or of a copy received over SSH (a folder)."""
    source = Path(source)
    if source.is_dir():
        try: return Manifest.load(json.loads((source / MANIFEST).read_text()))
        except OSError: raise RuntimeError("The copy has not finished arriving: start it again on the other computer.")
    parts = _parts(_first_part(source))
    if not parts: raise RuntimeError(f"{source} was not found.")
    rd = PartsReader(parts)
    try:
        with tarfile.open(fileobj=rd, mode="r|") as tar:
            m = tar.next()
            if m is None or m.name != MANIFEST: raise RuntimeError(f"{source.name} is not a copy made by this app.")
            return Manifest.load(json.loads(tar.extractfile(m).read()))
    except tarfile.TarError as e: raise RuntimeError(f"{source.name} cannot be read: {e}")
    finally: rd.close()

def incoming_ready() -> Manifest | None:
    """A copy sent over SSH that has finished arriving."""
    try: return read_manifest(INCOMING) if (INCOMING / MANIFEST).is_file() else None
    except RuntimeError: return None

# ---- import ------------------------------------------------------------------------

def default_destination(lib: dict, man: Manifest, home: Path | None = None) -> str:
    """Where a library taken along goes on this computer: the same place, with the
    old home swapped for this one; outside a home, the same path if it can be
    made, else 'Sample Libraries' in the home folder."""
    home = Path(home or Path.home()); old = lib["path"]
    if _under(old, man.home): return str(home / os.path.relpath(old, man.home))
    probe = Path(old)
    while not probe.exists() and probe != probe.parent: probe = probe.parent
    if os.access(probe, os.W_OK): return old
    return str(home / "Sample Libraries" / Path(old).name)

def _set_aside(r) -> Path | None:
    """An environment already here (most likely the fresh one the app set up on
    its first start) is renamed, never deleted."""
    pfx = paths.PREFIX
    if not pfx.exists(): return None
    from . import wine
    b = wine.installed_build()
    if b is not None:
        r.step("Stopping Wine in the environment already here")
        try: wine.Prefix(pfx, b).kill(); r.ok()
        except Exception as e: r.skip(str(e)[:80])
    aside = pfx.with_name(f"prefix.before-copy-{time.strftime('%Y%m%d-%H%M%S')}")
    r.step("Setting the environment already here aside"); pfx.rename(aside); r.ok(str(aside))
    return aside

def _place(rel_top: str, rest: str, lib_dest: dict[str, str]) -> Path | None:
    if rel_top == "data": return paths.DATA / rest if rest else paths.DATA
    if rel_top == "config": return paths.CONFIG / rest if rest else paths.CONFIG
    if rel_top == "libraries":
        lid, _, sub = rest.partition("/")
        d = lib_dest.get(lid)
        if d is None: return None
        return Path(d) / sub if sub else Path(d)
    return None

def _split(name: str) -> tuple[str, str]:
    top, _, rest = name.strip("/").partition("/")
    return top, rest

def _extract_archive(source: Path, man: Manifest, lib_dest: dict[str, str], r):
    parts = _parts(_first_part(source))
    last = [0.0]
    def on_bytes(n):
        now = time.monotonic()
        if now - last[0] > 0.5: last[0] = now; r.progress(n, man.size or None, f"{human(n)} of {human(man.size)}")
    rd = PartsReader(parts, on_bytes)
    complete = False; links = []; symlinks = []
    try:
        with tarfile.open(fileobj=rd, mode="r|", bufsize=1 << 20) as tar:
            for m in tar:
                if m.name == END: complete = True; continue
                if m.name == MANIFEST: continue
                top, rest = _split(m.name)
                dst = _place(top, rest, lib_dest)
                if dst is None: continue
                if ".." in Path(rest).parts: raise RuntimeError(f"unsafe name in the archive: {m.name}")
                if m.islnk():
                    lt, lr = _split(m.linkname)
                    if ".." in Path(lr).parts: raise RuntimeError(f"unsafe link in the archive: {m.name}")
                    links.append((dst, _place(lt, lr, lib_dest))); continue
                if m.isdir(): dst.mkdir(parents=True, exist_ok=True); continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.is_symlink() or dst.exists():
                    if dst.is_dir() and not dst.is_symlink(): shutil.rmtree(dst)
                    else: dst.unlink()
                # Symlinks are made after every file is written: a link planted by the archive
                # (every prefix has dosdevices/z: -> /) must never be a folder that a later
                # member is written through, out of the environment and onto the person's files.
                if m.issym(): symlinks.append((dst, m.linkname)); continue
                if not m.isfile(): continue
                src = tar.extractfile(m)
                with open(dst, "wb") as f: shutil.copyfileobj(src, f, 1 << 20)
                os.chmod(dst, (m.mode & 0o777) | 0o600)
                os.utime(dst, (m.mtime, m.mtime))
    except tarfile.TarError as e:
        raise RuntimeError(f"The archive is damaged or incomplete ({e}).")
    finally: rd.close()
    for dst, target in symlinks:
        if dst.is_symlink() or dst.exists(): continue       # something was unpacked at that name: it stays what it is
        try: os.symlink(target, dst)
        except OSError: pass
    for dst, target in links:
        if target is None: continue
        try: os.link(target, dst)
        except OSError: shutil.copy2(target, dst)
    if not complete:
        raise RuntimeError("The archive ends early: it was cut short while being written or copied. Make it again.")

def _move_into(src: Path, dst: Path):
    """Move a tree, merging into what is there (renames on the same disk)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists() and not dst.is_symlink():
        try: os.rename(src, dst); return
        except OSError: shutil.move(str(src), str(dst)); return
    if src.is_dir() and not src.is_symlink() and dst.is_dir() and not dst.is_symlink():
        for c in list(src.iterdir()): _move_into(c, dst / c.name)
        try: src.rmdir()
        except OSError: pass
        return
    if dst.is_dir() and not dst.is_symlink(): shutil.rmtree(dst)
    else: dst.unlink()
    shutil.move(str(src), str(dst))

def _take_incoming(src: Path, lib_dest: dict[str, str], r):
    # Libraries first: they are the big move onto other disks and the likely one to
    # fail (disk full, not writable). The prefix moves last, once nothing else can.
    libdir = src / "libraries"
    if libdir.is_dir():
        for c in sorted(libdir.iterdir()):
            dst = lib_dest.get(c.name)
            if dst: r.log(f"library → {dst}"); _move_into(c, Path(dst))
    for top in ("config", "data"):
        d = src / top
        if not d.is_dir(): continue
        for c in sorted(d.iterdir(), key=lambda c: c.name == "prefix"): _move_into(c, _place(top, c.name, lib_dest))

# ---- relocation -------------------------------------------------------------------

@dataclass
class Moves:
    """Old host path -> new host path, plus the Windows profile rename."""
    paths: list[tuple[str, str]]
    old_user: str
    new_user: str

    def unix(self, p: str) -> str:
        for old, new in self.paths:
            if p == old or p.startswith(old + "/"): return new + p[len(old):]
        return p

def moves_for(man: Manifest, lib_new: dict[str, str], home: Path | None = None, user: str | None = None) -> Moves:
    home = str(home or Path.home()); user = user or unix_user()
    pairs = [(l["path"], lib_new[l["id"]]) for l in man.libraries if lib_new.get(l["id"])]
    pairs += [(man.data, str(paths.DATA)), (man.config, str(paths.CONFIG)), (man.home, home)]
    seen = set(); out = []
    for old, new in sorted(pairs, key=lambda t: -len(t[0])):
        old, new = old.rstrip("/"), new.rstrip("/")
        if old and old != new and old not in seen: seen.add(old); out.append((old, new))
    return Moves(out, man.user, user)

_END = r"""(?=[\\/"'<>\s,;|]|$)"""

def _rules(mv: Moves, reg: bool) -> list[tuple[re.Pattern, str]]:
    """Regexes for every spelling of each moved path. In a .reg file every
    backslash is doubled; in JSON too; XML and INI use single ones; some
    programs write forward slashes."""
    out = []
    seps = ("\\\\",) if reg else ("\\\\", "\\", "/")
    for old, new in mv.paths:
        o = old.strip("/").split("/"); n = new.strip("/").split("/")
        for s in seps:
            pat = r"(?i:[Zz]:)" + "".join(re.escape(s) + re.escape(c) for c in o) + _END
            out.append((re.compile(pat, re.I), "Z:" + "".join(s + c for c in n)))
        out.append((re.compile(re.escape(old) + r"(?=[/\"'<>\s,;:|]|$)"), new))
    if mv.old_user != mv.new_user:
        for s in seps:
            pat = r"([Cc]:" + re.escape(s) + r"users" + re.escape(s) + r")" + re.escape(mv.old_user) + _END
            out.append((re.compile(pat, re.I), r"\g<1>" + mv.new_user.replace("\\", "\\\\")))
    return out

def _rewrite(text: str, rules) -> tuple[str, int]:
    n = 0
    for pat, rep in rules:
        text, k = pat.subn(lambda m, rep=rep: m.expand(rep) if "\\g<" in rep else rep, text); n += k
    return text, n

def _rewrite_file(f: Path, rules) -> int:
    try: raw = f.read_bytes()
    except OSError: return 0
    text, enc = _decode(raw)
    new, n = _rewrite(text, rules)
    if n:
        tmp = f.with_name(f.name + ".vstenv-tmp")
        tmp.write_bytes(_encode(new, enc)); shutil.copymode(f, tmp); os.replace(tmp, f)
    return n

def relocate(man: Manifest, mv: Moves, lib_new: dict[str, str], reporter=None) -> dict:
    """Make the copied prefix fit this computer (see the module docstring)."""
    r = null_reporter(reporter)
    pfx = paths.PREFIX; drive_c = pfx / "drive_c"; stats = {}
    if mv.old_user != mv.new_user:
        r.step(f"Renaming the Windows profile folder to {mv.new_user}")
        old = drive_c / "users" / mv.old_user; new = drive_c / "users" / mv.new_user
        if old.is_dir():
            if new.exists(): new.rename(new.with_name(f"{mv.new_user}.before-copy"))
            old.rename(new); r.ok()
        else: r.skip("no profile folder")
    r.step("Pointing the registry at this computer's folders")
    reg_rules = _rules(mv, reg=True); n = 0
    for reg in ("system.reg", "user.reg", "userdef.reg"):
        if (pfx / reg).is_file(): n += _rewrite_file(pfx / reg, reg_rules)
    r.ok(f"{n} value(s)"); stats["registry"] = n
    r.step("Pointing programs' settings files at this computer's folders")
    text_rules = _rules(mv, reg=False); n = files = 0
    targets = list(_text_files(drive_c))
    targets += [f for f in paths.DATA.iterdir() if f.is_file() and f.stat().st_size <= TEXT_MAX] if paths.DATA.is_dir() else []
    targets += [f for f in paths.CONFIG.rglob("*") if f.is_file() and f.stat().st_size <= TEXT_MAX] if paths.CONFIG.is_dir() else []
    for f in targets:
        k = _rewrite_file(f, text_rules)
        if k: n += k; files += 1
    r.ok(f"{n} path(s) in {files} file(s)"); stats["settings"] = n
    r.step("Updating drive letters and links")
    dd = pfx / "dosdevices"; changed = dropped = 0; missing = []
    by_letter = {l["letter"]: l for l in man.libraries if l.get("letter")}
    if dd.is_dir():
        for e in list(dd.iterdir()):
            if not e.is_symlink(): continue
            if e.name.endswith("::"):
                e.unlink(); dropped += 1; continue   # the old machine's disk devices
            t = os.readlink(e)
            if not t.startswith("/") or t == "/": continue
            lib = by_letter.get(e.name[0].lower())
            nt = lib_new.get(lib["id"]) if lib else None
            nt = nt or mv.unix(t)
            if nt != t: e.unlink(); os.symlink(nt, e); changed += 1
            if not os.path.exists(nt): missing.append(f"{e.name.upper()} → {nt}")
    for dirpath, dirs, files in os.walk(drive_c):
        for name in dirs + files:
            fp = os.path.join(dirpath, name)
            if not os.path.islink(fp): continue
            t = os.readlink(fp)
            if not t.startswith("/"): continue
            nt = mv.unix(t)
            if nt != t: os.unlink(fp); os.symlink(nt, fp); changed += 1
    r.ok(f"{changed} changed, {dropped} disk device(s) dropped")
    for m in missing: r.log(f"drive {m} does not exist on this computer")
    stats.update(links=changed, dropped=dropped, missing=missing)
    return stats

def import_copy(source: Path, lib_dest: dict[str, str] | None = None, lib_found: dict[str, str] | None = None,
                reporter=None, finish=True) -> dict:
    """Bring a copy (archive or received folder) in, make it fit this computer,
    then set up and bridge. lib_dest: library id -> where a library taken along
    goes (default: default_destination); lib_found: library id -> where a
    library not taken along already is on this computer."""
    from . import __version__
    r = null_reporter(reporter)
    source = Path(source)
    man = read_manifest(source)
    if _vtuple(man.app_version) > _vtuple(__version__):
        raise RuntimeError(f"The copy was made with version {man.app_version} of the app; this computer has "
                           f"{__version__}. Update the app here first.")
    dests = {l["id"]: (lib_dest or {}).get(l["id"]) or default_destination(l, man) for l in man.copied()}
    for d in dests.values():
        if Path(d).is_dir() and any(Path(d).iterdir()):
            r.log(f"{d} already has files: the library's files are added to it, same names replaced")
    need = sum(l.get("size", 0) for l in man.libraries if l.get("copied")) if source.is_dir() else man.size
    free = shutil.disk_usage(paths.DATA.parent if paths.DATA.parent.exists() else Path.home()).free
    if not source.is_dir() and free < need + (256 << 20):
        raise RuntimeError(f"This computer has {human(free)} free; the copy needs {human(need)}.")
    aside = _set_aside(r)
    paths.DATA.mkdir(parents=True, exist_ok=True)
    try:
        if source.is_dir():
            r.step("Moving the received copy into place"); _take_incoming(source, dests, r); r.ok()
        else:
            r.step(f"Unpacking {source.name}"); _extract_archive(source, man, dests, r); r.ok()
    except BaseException:
        # A received folder's prefix is the only copy there is (hours of transfer): put it
        # back where it came from so the import can be tried again. An archive's half-unpacked
        # prefix is disposable; the archive is still there.
        if source.is_dir():
            back = source / "data" / "prefix"
            if paths.PREFIX.exists() and not back.exists():
                try: back.parent.mkdir(parents=True, exist_ok=True); paths.PREFIX.rename(back); r.log("the received copy is kept for another try")
                except OSError: pass
        elif aside is not None: shutil.rmtree(paths.PREFIX, ignore_errors=True)
        if aside is not None and not paths.PREFIX.exists():
            r.log("restoring the environment that was here"); aside.rename(paths.PREFIX)
        raise
    lib_new = {**{k: v for k, v in (lib_found or {}).items() if v}, **dests}
    mv = moves_for(man, lib_new)
    stats = relocate(man, mv, lib_new, r)
    MARKER.unlink(missing_ok=True)          # what was copied away from here before is not what is here now
    if source.is_dir():
        if source.resolve() == INCOMING.resolve(): shutil.rmtree(source, ignore_errors=True)
        else:
            for d in sorted(source.rglob("*"), key=lambda x: -len(x.parts)):
                if d.is_dir() and not d.is_symlink():
                    try: d.rmdir()
                    except OSError: pass
    if finish: _finish(r)
    return {"manifest": man, "aside": str(aside) if aside else None, "libraries": dests, **stats}

def _finish(r):
    """Setup for this computer (its own Wine, fixes, yabridge), then bridge the plugins."""
    from . import wine, setup
    b = wine.provision(r); p = wine.Prefix(paths.PREFIX, b)
    setup.setup(p, r)
    setup.after_change(p, r, force=True)
    setup.mark_version_ran()

# ---- over SSH ---------------------------------------------------------------------

@dataclass
class Remote:
    target: str               # user@host or host
    password: str = ""
    port: int | None = None

    def _askpass(self) -> Path:
        """ssh asks this script for the password. It reads it from a file only this user
        can open, removed when the app exits (forget()). The password used to travel in
        an environment variable, which in the sandbox becomes an argument of flatpak-spawn:
        readable by every user of the computer in the process list, for hours of sending."""
        import atexit
        d = paths.CACHE / "ssh"; d.mkdir(parents=True, exist_ok=True); os.chmod(d, 0o700)
        secret = d / "secret"
        paths.write_atomic(secret, self.password + "\n", mode=0o600)
        f = d / "askpass.sh"
        f.write_text(f'#!/bin/sh\ncat {shlex.quote(str(secret))}\n'); os.chmod(f, 0o700)
        if not getattr(Remote, "_cleanup", False): atexit.register(Remote.forget); Remote._cleanup = True
        return f

    @staticmethod
    def forget():
        try: (paths.CACHE / "ssh" / "secret").unlink()
        except OSError: pass

    def ssh_opts(self) -> list[str]:
        o = ["-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30"]
        if not self.password: o += ["-o", "BatchMode=yes"]
        else: o += ["-o", "PreferredAuthentications=password,keyboard-interactive,publickey", "-o", "NumberOfPasswordPrompts=1"]
        if self.port: o += ["-p", str(self.port)]
        return o

    def env(self) -> dict:
        if not self.password: return {}
        return {"SSH_ASKPASS": str(self._askpass()), "SSH_ASKPASS_REQUIRE": "force",
                "DISPLAY": os.environ.get("DISPLAY", ":0")}

    def run(self, script: str, timeout=60) -> subprocess.CompletedProcess:
        return host.run(["ssh", *self.ssh_opts(), self.target, script], env=self.env(),
                        capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)

PROBE = r"""printf 'home=%s\n' "$HOME"; command -v rsync >/dev/null && echo rsync=yes;
df -Pk "$HOME" 2>/dev/null | awk 'NR==2{print "free=" $4*1024}';
test -d "$HOME/.local/share/vstenv/prefix/drive_c" && echo existing=yes; echo probe=done"""

def probe(rm: Remote) -> dict:
    """Reach the other computer: its home, free space, rsync, an environment there."""
    if host.which("ssh") is None or host.which("rsync") is None:
        raise RuntimeError("This computer needs ssh and rsync installed to send the copy (they come with most distributions).")
    try: cp = rm.run(PROBE)
    except subprocess.TimeoutExpired: raise RuntimeError(f"{rm.target} did not answer.")
    info = dict(l.split("=", 1) for l in cp.stdout.splitlines() if "=" in l)
    if info.get("probe") != "done":
        err = (cp.stderr.strip().splitlines() or ["no answer"])[-1]
        if "Permission denied" in err:
            raise RuntimeError(f"{rm.target} refused the sign-in. Check the user name and password "
                               "(or set up an SSH key).")
        if "Connection refused" in err or "No route" in err or "timed out" in err or "Could not resolve" in err:
            raise RuntimeError(f"Could not reach {rm.target}: {err}. Is the computer on, and is SSH turned on there "
                               "(install openssh-server and start it)?")
        raise RuntimeError(f"Could not sign in to {rm.target}: {err}")
    if info.get("rsync") != "yes":
        raise RuntimeError(f"{rm.target} needs rsync installed (sudo apt install rsync, or sudo dnf install rsync).")
    return info

def _rsync(rm: Remote, src: str, dst: str, r, total: int, done_before: int, excludes=()) -> int:
    cmd = ["rsync", "-aHs", "--partial", "--delete", "--info=progress2", "--no-inc-recursive",
           "-e", " ".join(["ssh", *(f"'{o}'" if " " in o else o for o in rm.ssh_opts())]),
           *(f"--exclude={x}" for x in excludes), src.rstrip("/") + "/", f"{rm.target}:{dst.rstrip('/')}/"]
    errf = tempfile.TemporaryFile()       # not a pipe: hundreds of "file vanished" lines filled it, and rsync then waited for ever
    proc = host.popen(cmd, env=rm.env(), stdout=subprocess.PIPE, stderr=errf, stdin=subprocess.DEVNULL)
    buf = b""; sent = 0; last = 0.0
    while True:
        ch = proc.stdout.read(4096)
        if not ch: break
        buf += ch
        *lines, buf = re.split(rb"[\r\n]", buf)
        for l in lines:
            m = re.match(rb"\s*([\d,]+)\s+\d+%", l)
            if m:
                sent = int(m.group(1).replace(b",", b""))
                now = time.monotonic()
                if now - last > 0.5:
                    last = now; n = done_before + sent; r.progress(n, total, f"{human(n)} of {human(total)}")
    rc = proc.wait()
    errf.seek(0); err = errf.read().decode(errors="replace"); errf.close()
    if rc not in (0, 24):     # 24: a file vanished while sending
        raise RuntimeError(f"Sending stopped: {(err.strip().splitlines() or ['rsync failed'])[-1]}. "
                           "Send again: what already arrived is not sent twice.")
    return sent

def send_ssh(p, rm: Remote, libs: list[Library], chosen: set[str], reporter=None, remote_dir: str | None = None) -> str:
    """Send the copy to the other computer's ~/.cache/vstenv/incoming. The app
    there offers to finish on its next start (or `vstenv import`)."""
    try: return _send_ssh(p, rm, libs, chosen, reporter, remote_dir)
    finally: Remote.forget()          # the password file does not outlive the send

def _send_ssh(p, rm: Remote, libs: list[Library], chosen: set[str], reporter=None, remote_dir: str | None = None) -> str:
    r = null_reporter(reporter)
    _check_idle(p, r)
    r.step(f"Connecting to {rm.target}")
    info = probe(rm)
    dest = remote_dir or f"{info['home']}/.cache/vstenv/incoming"
    r.ok(f"home {info['home']}, {human(int(info.get('free', 0)))} free" + (" — has an environment already" if info.get("existing") else ""))
    r.step("Measuring what to copy")
    total = estimate(libs, chosen); r.ok(human(total))
    if int(info.get("free", 0)) and int(info["free"]) < total:
        raise RuntimeError(f"{rm.target} has {human(int(info['free']))} free; the copy needs {human(total)}.")
    q = lambda s: "'" + s.replace("'", "'\\''") + "'"
    cp = rm.run(f"mkdir -p {q(dest)}/data {q(dest)}/config {q(dest)}/libraries && rm -f {q(dest + '/' + MANIFEST)}")
    if cp.returncode != 0: raise RuntimeError(f"Could not make {dest} there: {cp.stderr.strip()[-200:]}")
    done = 0
    excludes = [f"/{s}" for s in SKIP_DATA] + ["/prefix/drive_c/windows/temp/", "/prefix/drive_c/users/*/AppData/Local/Temp/",
                                               "/prefix/drive_c/users/*/Temp/"]
    for root, arc, _skip in _sources(libs, chosen):
        r.step(f"Sending {'the environment' if arc == 'data' else 'settings' if arc == 'config' else root}")
        done += _rsync(rm, str(root), f"{dest}/{arc}", r, total, done, excludes if arc == "data" else ())
        r.ok()
    man = _manifest(p, libs, chosen, total)
    r.step("Finishing")
    paths.CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=paths.CACHE) as td:
        mf = Path(td) / MANIFEST; mf.write_text(json.dumps(asdict(man), indent=1))
        cp = host.run(["rsync", "-s", "-e", " ".join(["ssh", *rm.ssh_opts()]), str(mf), f"{rm.target}:{dest}/{MANIFEST}"],
                      env=rm.env(), capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    if cp.returncode != 0: raise RuntimeError(f"Could not finish: {cp.stderr.strip()[-200:]}")
    r.ok()
    mark_copied_away(f"{rm.target}:{dest}")
    return dest
