"""Native Access under Wine: install it from the installer the user downloads,
and every fix it needs. Each public function is idempotent and reports through
a Reporter. See docs/how-it-works.md for the diagnosis behind each fix.
"""
import hashlib, json, os, re, shutil, struct, subprocess, tempfile, time
from pathlib import Path
from ... import paths, pe
from ...download import text
from ...progress import null_reporter
from ... import tools
from ...wine import Prefix

NA_DOWNLOAD_PAGE = "https://www.native-instruments.com/pages/native-access"
UPDATE_FEED = "https://na-update.native-instruments.com"   # version lookup only; the installer is never downloaded by this app
# NA versions validated on this stack (all fixes apply, window renders, installs work)
KNOWN_GOOD = {"3.23.0", "3.25.2", "3.26.0"}
# Versions that do not work on this stack, with the reason shown to the user.
# (Empty for now: 3.26.0 was listed here for a day after a transient prefix
# state made its child processes and renderer fail; a clean setup cleared it.)
KNOWN_BAD: dict[str, str] = {}
DEP_MARK = "/*NA_DEP_PATCH*/"
NTK_PORTS = (7865, 5563, 5146)   # NTKDaemon listens on 127.0.0.1 — one daemon per machine

NA_REL = Path("Program Files/Native Instruments/Native Access")
NTK_REL = Path("Program Files/Common Files/Native Instruments/NTKDaemon")

def na_dir(p: Prefix) -> Path: return p.drive_c / NA_REL
def na_exe(p: Prefix) -> Path: return na_dir(p) / "Native Access.exe"
def na_roaming(p: Prefix) -> Path: return p.user_dir / "AppData/Roaming/Native Instruments/Native Access"
def na_log(p: Prefix) -> Path: return p.public_docs / "Native Instruments/Logs/Native Access/native-access.log"

# --- feed / download ------------------------------------------------------------
def feed() -> dict:
    """Parse NA's electron-updater feed (latest.yml) without pyyaml."""
    y = text(f"{UPDATE_FEED}/latest.yml")
    ver = re.search(r"^version:\s*(\S+)", y, re.M)
    path = re.search(r"^path:\s*(\S+)", y, re.M)
    sha = re.search(r"^sha512:\s*(\S+)", y, re.M)
    size = re.search(r"size:\s*(\d+)", y)
    return {"version": ver.group(1), "file": path.group(1), "sha512": sha.group(1), "size": int(size.group(1)) if size else None}

def latest_version() -> str | None:
    """Current NA version from NI's feed, for display only."""
    try: return feed()["version"]
    except Exception: return None

# --- install -----------------------------------------------------------------------
def extract_app(installer: Path, dest_dir: Path):
    """The NSIS package does not run under Wine; pull app-64.7z out of it."""
    sz = tools.seven_zip()
    with tempfile.TemporaryDirectory() as t:
        subprocess.run([sz, "e", "-y", f"-o{t}", str(installer), "$PLUGINSDIR/app-64.7z"], check=True, capture_output=True)
        app7z = Path(t) / "app-64.7z"
        if not app7z.exists(): raise RuntimeError("installer has no $PLUGINSDIR/app-64.7z")
        subprocess.run([sz, "x", "-y", f"-o{dest_dir}", str(app7z)], check=True, capture_output=True)
    if not (dest_dir / "Native Access.exe").exists(): raise RuntimeError("extracted app has no Native Access.exe")

def install(p: Prefix, installer: Path, reporter=None, keep_previous=True):
    r = null_reporter(reporter)
    r.step("Installing Native Access application files")
    d = na_dir(p)
    # Unpack first, swap after: a truncated download, a wrong file or a full disk must
    # leave the Native Access that was here in place, not moved aside and gone.
    tmp = d.with_name("Native Access.new"); shutil.rmtree(tmp, ignore_errors=True)
    try: extract_app(installer, tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True); raise
    prev = d.with_name("Native Access.prev")
    if d.exists():
        shutil.rmtree(prev, ignore_errors=True)
        d.rename(prev)
    try: tmp.rename(d)
    except BaseException:
        if prev.exists() and not d.exists(): prev.rename(d)
        raise
    if not keep_previous: shutil.rmtree(prev, ignore_errors=True)
    r.ok(pe.version(na_exe(p)) or "installed")

# --- fix 4: NTK Daemon helper service ----------------------------------------------------------------
def ntk_daemon(p: Prefix, reporter=None) -> str | None:
    r = null_reporter(reporter); sz = tools.seven_zip(r)
    r.step("Installing NTK Daemon helper service")
    setups = sorted((na_dir(p) / "resources/daemon").rglob("NTKDaemon*Setup*.exe"))
    if not setups: r.fail("NTKDaemon setup exe not found in NA resources"); return None
    setup = setups[-1]
    dest = p.drive_c / NTK_REL; dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as t:
        subprocess.run([sz, "x", "-y", f"-o{t}", str(setup)], check=True, capture_output=True)
        exes = list(Path(t).rglob("NTKDaemon.exe"))
        if not exes: r.fail("NTKDaemon.exe not in extracted setup"); return None
        if p.is_running("NTKDaemon.exe"): p.sc("stop", "NTKDaemon"); time.sleep(2)
        shutil.copytree(exes[0].parent, dest, dirs_exist_ok=True)
    ver = pe.version(dest / "NTKDaemon.exe")
    binpath = "C:\\Program Files\\Common Files\\Native Instruments\\NTKDaemon\\NTKDaemon.exe"
    # sc wants "binPath=" and the value as separate argv tokens
    if not p.reg_query(r"HKLM\System\CurrentControlSet\Services\NTKDaemon").get("ImagePath"):
        p.sc("create", "NTKDaemon", "binPath=", f'"{binpath}"', "start=", "auto")
    # belt and braces: SERVICE_AUTO_START so it comes up with every prefix boot
    p.reg_add(r"HKLM\System\CurrentControlSet\Services\NTKDaemon", "Start", "2", "REG_DWORD")
    p.sc("start", "NTKDaemon"); time.sleep(2)
    running = p.is_running("NTKDaemon.exe") or "RUNNING" in p.sc("query", "NTKDaemon")
    r.ok(f"{ver or ''} {'running' if running else 'installed (starts with prefix)'}".strip())
    return ver

# --- fix 5: NA settings -----------------------------------------------------------------------------------
def config(p: Prefix, reporter=None):
    r = null_reporter(reporter)
    r.step("Enabling hardware acceleration in NA settings")
    d = na_roaming(p); n = 0
    if d.exists():
        for f in d.glob("*.json"):
            try: j = json.loads(f.read_text())
            except Exception: continue
            if isinstance(j, dict) and j.get("disableHardwareAcceleration") is True:
                j["disableHardwareAcceleration"] = False
                f.write_text(json.dumps(j, indent=2)); n += 1
    r.ok(f"{n} file(s) updated" if n else "nothing to change (first run)")

# --- fix 8: a writable download location ------------------------------------------------------------
NA_PREFS_KEY = r"HKCU\Software\Native Instruments\Native Access"

def default_download_dir(p: Prefix) -> Path:
    """C:\\users\\Public\\Downloads: inside the prefix, next to NA's content location
    (Public\\Documents). Wine turns the per-user Downloads folder into a symlink to
    the host's ~/Downloads, which the Flatpak sandbox mounts read-only; Public
    folders are never symlinked, so this one is always writable."""
    return p.drive_c / "users/Public/Downloads"

def writable_dir(host: Path) -> bool:
    """Can we create a file there? (os.access says yes on a read-only bind mount, so really try.)"""
    try:
        host.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=host, prefix=".vstenv-write-test-"): pass
        return True
    except OSError: return False

def download_location_status(p: Prefix) -> tuple[str, bool]:
    """(NA's configured download location as a Windows path, or '' when unset; writable from here)"""
    cur = p.reg_query(NA_PREFS_KEY).get("DownloadLocation", "")
    return cur, bool(cur) and writable_dir(p.to_host(cur))

def download_location(p: Prefix, reporter=None) -> bool:
    """A fresh prefix has no download location at all (the daemon then fails every
    download with "Download folder does not exist"), and a location on the host's
    ~/Downloads is read-only inside the sandbox ("could not create new file").
    Keep a user-chosen location that works; otherwise point NA at
    default_download_dir. Returns True if the preference was changed."""
    r = null_reporter(reporter)
    r.step("Download location")
    cur, ok = download_location_status(p)
    if ok: r.skip(cur); return False
    d = default_download_dir(p); d.mkdir(parents=True, exist_ok=True)
    win = p.to_win(d)
    # The NTK daemon serves these preferences to NA from memory, read at its start:
    # restart it around the write so NA sees the new value without a prefix reboot.
    # (sc talks to the prefix's services.exe, so this works across Flatpak instances.)
    running = "RUNNING" in p.sc("query", "NTKDaemon")
    if running: p.sc("stop", "NTKDaemon"); time.sleep(2)
    p.reg_add(NA_PREFS_KEY, "DownloadLocation", win)
    if running: p.sc("start", "NTKDaemon")
    r.ok(f"{win} (was {cur}: not writable)" if cur else f"{win} (was unset)")
    return True

# --- asar patching (fixes 6 and 7) -----------------------------------------------------------------------------
def _patch_asar(p: Prefix, edits: dict[str, "callable"], reporter=None) -> dict[str, str]:
    """Rewrite entries of NA's app.asar. edits: {path regex: fn(bytes) -> bytes | None}
    (None = no change). Only the edited entries change; offsets and per-file
    SHA-256 integrity are recomputed, unpacked entries untouched, and the asar
    header hash in the exe's Integrity resource is updated (NA ships with the
    EnableEmbeddedAsarIntegrityValidation fuse on). Returns {regex: patched|unchanged|missing}."""
    asar = na_dir(p) / "resources/app.asar"; exe = na_exe(p)
    data = asar.read_bytes()
    json_len = struct.unpack_from("<I", data, 12)[0]
    hjson = data[16:16 + json_len]; header = json.loads(hjson.rstrip(b"\0"))
    base = 16 + ((json_len + 3) & ~3)
    old_hash = hashlib.sha256(hjson).hexdigest()
    entries = []
    def walk(node, path):
        for k, v in node.get("files", {}).items():
            q = f"{path}/{k}" if path else k
            if "files" in v: walk(v, q)
            elif not v.get("unpacked"): entries.append((q, v))
    walk(header, "")
    BLOCK = 4 * 1024 * 1024
    def integrity(b):
        return {"algorithm": "SHA256", "hash": hashlib.sha256(b).hexdigest(), "blockSize": BLOCK,
                "blocks": [hashlib.sha256(b[i:i + BLOCK]).hexdigest() for i in range(0, len(b), BLOCK)]}
    result = {rx: "missing" for rx in edits}; replaced: dict[str, bytes] = {}
    for q, node in entries:
        for rx, fn in edits.items():
            if re.fullmatch(rx, q):
                o = int(node["offset"]); blob = data[base + o: base + o + node["size"]]
                nb = fn(blob)
                result[rx] = "patched" if nb is not None and nb != blob else "unchanged"
                if nb is not None and nb != blob: replaced[q] = nb
    if not replaced: return result
    entries.sort(key=lambda e: int(e[1]["offset"]))
    chunks, cur = [], 0
    for q, node in entries:
        if q in replaced: blob = replaced[q]; node["integrity"] = integrity(blob)
        else: o = int(node["offset"]); blob = data[base + o: base + o + node["size"]]
        node["offset"] = str(cur); node["size"] = len(blob); chunks.append(blob); cur += len(blob)
    hj = json.dumps(header, separators=(",", ":")).encode("utf-8")
    new_hash = hashlib.sha256(hj).hexdigest()
    pad = ((len(hj) + 3) & ~3) - len(hj)
    head = struct.pack("<IIII", 4, len(hj) + pad + 8, len(hj) + pad + 4, len(hj))
    ed = exe.read_bytes()
    if ed.count(old_hash.encode()) < 1: raise RuntimeError("asar header hash not found in exe — asar/exe mismatch")
    orig = asar.with_suffix(".asar.orig")
    if not orig.exists(): shutil.copy2(asar, orig)
    exb = exe.with_suffix(".exe.pre-asarpatch")
    if not exb.exists(): shutil.copy2(exe, exb)
    tmp = asar.with_suffix(".asar.tmp")
    with open(tmp, "wb") as f:
        f.write(head); f.write(hj); f.write(b"\0" * pad)
        for c in chunks: f.write(c)
    tmp.replace(asar)
    exe.write_bytes(ed.replace(old_hash.encode(), new_hash.encode()))
    return result

RENDERER_RX = r"out/renderer/assets/index-[\w-]+\.js"
MAIN_RX = r"out/main/index\.js"

# --- fix 6: dependency check patch --------------------------------------------------------------------------------
_DEP_PAT = re.compile(rb"(_0x[0-9a-f]+)=(_0x[0-9a-f]+)\[0x0\]\?\?(_0x[0-9a-f]+)\[0x0\],(_0x[0-9a-f]+)=\2\[_0x[0-9a-f]+\(0x[0-9a-f]+\)\]\((_0x[0-9a-f]+)=>\5\[")

# NA >= 3.26.0 rewrote the selector and prefers installed products itself:
# cand = bestInstalled ?? installed[0] ?? deploying ?? owned[0] ?? players[0]
_DEP_NATIVE_PAT = re.compile(rb"(_0x[0-9a-f]+)=(_0x[0-9a-f]+)\?\?(_0x[0-9a-f]+)\[0x0\]\?\?(_0x[0-9a-f]+)\?\?(_0x[0-9a-f]+)\[0x0\]\?\?(_0x[0-9a-f]+)\[0x0\];if\(!\1\)")

def dependency_native(js: bytes) -> bool:
    """True when this renderer already lets an installed viable product satisfy
    the dependency (NA >= 3.26.0), so no patch is needed."""
    return _DEP_NATIVE_PAT.search(js) is not None

def _dep_edit(js: bytes):
    if DEP_MARK.encode() in js or dependency_native(js): return None
    ms = list(_DEP_PAT.finditer(js))
    if len(ms) != 1: raise LookupError(f"patch site not found ({len(ms)} matches)")
    m = ms[0]; cand, owned, players = m.group(1), m.group(2), m.group(3)
    old = b"%s=%s[0x0]??%s[0x0]" % (cand, owned, players)
    new = b"%s=%s%s.find(p=>p.isInstalled)??%s.find(p=>p.isInstalled)??%s[0x0]??%s[0x0]" % (cand, DEP_MARK.encode(), owned, players, owned, players)
    return js.replace(old, new, 1)

def dependency_patch(p: Prefix, reporter=None) -> str:
    """Make an *installed* viable Kontakt satisfy library dependency checks
    (NA <= 3.25 picked the first owned non-Player product and reported the
    installed Player as missing). NA >= 3.26 does this itself: nothing to patch."""
    r = null_reporter(reporter)
    r.step("Patching NA dependency check (installed Player wins)")
    st = dependency_status(p)
    if st == "patched": r.skip("already"); return "already"
    if st == "native": r.skip("built into Native Access 3.26+, no patch needed"); return "native"
    try: res = _patch_asar(p, {RENDERER_RX: _dep_edit}, r)
    except LookupError as e: r.fail(f"{e} — NA version not yet supported"); return "unsupported"
    st = res[RENDERER_RX]
    (r.ok if st == "patched" else r.fail)(st); return st if st == "patched" else "unsupported"

def dependency_status(p: Prefix) -> str:
    """'patched' (our marker present), 'native' (NA >= 3.26 selector), or 'missing'."""
    asar = na_dir(p) / "resources/app.asar"
    if not asar.exists(): return "missing"
    data = asar.read_bytes()
    if DEP_MARK.encode() in data: return "patched"
    return "native" if dependency_native(data) else "missing"

def dependency_patched(p: Prefix) -> bool:
    return dependency_status(p) != "missing"

# --- NI's own files: edits this app used to make, and undoing them ------------------------------------------
_AU_ON, _AU_OFF = b"autoUpdateEnabled:!0", b"autoUpdateEnabled:!1"

_FLAGS_MARK = b"/*VSTENV_NA_FLAGS*/"

def _asar_header_hash(asar: Path) -> str:
    with open(asar, "rb") as h:
        head = h.read(16); n = struct.unpack_from("<I", head, 12)[0]
        return hashlib.sha256(h.read(n)).hexdigest()

def stock_status(p: Prefix) -> str:
    """'stock' when app.asar is NI's own, 'edited' when it carries one of the
    edits this app used to make (self-updates off, launch switches built in)."""
    asar = na_dir(p) / "resources/app.asar"
    if not asar.exists(): return "missing"
    data = asar.read_bytes()
    return "edited" if (_AU_OFF in data or _FLAGS_MARK in data) else "stock"

def restore_stock(p: Prefix, reporter=None) -> str:
    """Put NI's own app.asar and exe back where this app used to edit them.

    Until 2026-11 the bundle was edited to switch NA's self-updater off and to
    build --disable-gpu --no-sandbox in. Neither is needed on Wine 11.17 (see
    composition_off and launch), and an edited bundle is what a future NA
    update could break: the edits depend on patch sites that move. With NI's
    files in place NA updates itself the way it does on Windows."""
    r = null_reporter(reporter)
    r.step("Native Access: NI's own files, self-updates on")
    st = stock_status(p)
    if st != "edited": r.skip("already" if st == "stock" else "not installed"); return st
    if p.is_running("Native Access.exe"): r.skip("Native Access is open; done the next time it is closed"); return "running"
    asar = na_dir(p) / "resources/app.asar"; exe = na_exe(p)
    orig = asar.with_suffix(".asar.orig"); exb = exe.with_suffix(".exe.pre-asarpatch")
    if not (orig.exists() and exb.exists()):
        r.fail("the copies of NI's files are gone; install Native Access again from NI's installer"); return "unsupported"
    # The exe carries the hash of the bundle's header and refuses any other
    # bundle, so the two copies must be a pair (a stale exe from an older NA
    # next to a newer bundle would leave NA unable to start).
    if _asar_header_hash(orig).encode() not in exb.read_bytes():
        r.fail("the copies of NI's files do not belong together; install Native Access again from NI's installer"); return "unsupported"
    for src, dst in ((orig, asar), (exb, exe)):
        tmp = dst.with_name(dst.name + ".tmp"); shutil.copy2(src, tmp); tmp.replace(dst)
    # The copies now equal the live files; left behind they would go stale at
    # NA's next update and pass for "NI's files" of a version that is gone.
    orig.unlink(missing_ok=True); exb.unlink(missing_ok=True)
    r.ok("restored")
    return "restored"

# --- drawing --------------------------------------------------------------------------------------------------
# NA's GPU process, on this app's patched dcomp.dll, presents through
# DirectComposition: about half a core while NA sits idle, and a window that
# jitters (measured 2026-11-19: 52% with DXVK, 36% with Wine's Direct3D). With
# dcomp.dll kept from NA alone, Chromium presents the ordinary way: 1% idle and
# smooth, GPU and sandbox on, no switches (2026-11-23). A per-program registry
# value rather than switches because it also holds when Komplete Kontrol or a
# plugin starts NA with no arguments, and it survives NA updating itself.
NA_DLL_KEY = r"HKCU\Software\Wine\AppDefaults\Native Access.exe\DllOverrides"

def composition_is_off(p: Prefix) -> bool:
    return p.reg_query(NA_DLL_KEY).get("dcomp", "").lower().startswith("d")

def composition_off(p: Prefix, reporter=None) -> bool:
    r = null_reporter(reporter)
    r.step("Native Access: drawing without DirectComposition")
    if composition_is_off(p): r.skip("already"); return False
    p.reg_add(NA_DLL_KEY, "dcomp", "disabled")
    r.ok("smooth, with its GPU on")
    return True

def version_notice(p: Prefix) -> dict:
    """installed vs latest (from NI's feed, version string only) and whether latest is validated."""
    inst = pe.version(na_exe(p)) if na_exe(p).exists() else None
    inst_short = ".".join(inst.split(".")[:3]) if inst else None
    latest = latest_version()
    newer = bool(inst_short and latest and _vtuple(latest) > _vtuple(inst_short))
    return {"installed": inst_short, "latest": latest, "newer": newer, "latest_known_good": latest in KNOWN_GOOD if latest else False,
            "installed_known_bad": KNOWN_BAD.get(inst_short) if inst_short else None,
            "latest_known_bad": KNOWN_BAD.get(latest) if latest else None}

def _vtuple(v: str): return tuple(int(x) for x in re.findall(r"\d+", v)[:3])

# --- launch / update -------------------------------------------------------------------------------------------
def clear_stale_mutexes(p: Prefix):
    """boost named mutexes are not crash-safe; clear when no NI app runs."""
    if any(p.is_running(x) for x in ("Native Access.exe", "Kontakt", "NTKDaemon.exe")): return
    d = p.drive_c / "ProgramData/boost_interprocess"
    if d.exists():
        for f in d.rglob("*"):
            if f.is_file(): f.unlink(missing_ok=True)

FOREIGN_WINESERVER = ("The prefix is already running under a wineserver this app cannot reach (started in another pid "
                      "namespace, e.g. by a sandboxed DAW with its own Wine). Wine cannot work across that boundary (Native "
                      "Access would crash and every Wine process would hang). Close that program, wait a few seconds for "
                      "its wineserver to exit, then try again.")

def launch(p: Prefix, reporter=None, extra_args=()) -> subprocess.Popen:
    r = null_reporter(reporter)
    exe = na_exe(p)
    if not exe.exists(): raise RuntimeError(f"Native Access is not installed yet — download it from {NA_DOWNLOAD_PAGE} and use install-na")
    scope = p.wineserver_scope()
    if scope == "foreign":
        raise RuntimeError(f"{FOREIGN_WINESERVER}\n(lock {p.wineserver_dir() / 'lock'} is held, but no wineserver for {p.path} is visible from the host)")
    if scope == "unknown": r.log("could not tell whose wineserver holds the prefix lock; launching anyway")
    if p.is_running("Native Access.exe"): p.kill_exe("Native Access.exe")
    clear_stale_mutexes(p)
    # No stack-reserve patch: NA's JavaScript engine overflowed NI's 8 MB main
    # stack under GE-Proton 10 (2026-08), but NA 3.26 runs on NI's own exe on
    # Wine 11.17, signed in and browsing (2026-11-16). Exes patched before keep 64 MB.
    daemon_current(p, r)
    ensure_daemon(p, r)
    download_location(p, r)
    paths.ensure_dirs()
    log = paths.LOGS / "native-access-launch.log"
    composition_off(p)          # one registry read when it is already set
    # No switches: NA 3.26 runs with its GPU and sandbox on under Wine 11.17
    # once it is kept off DirectComposition (see composition_off).
    return p.spawn([str(exe), *extra_args], log=log)

def bundled_daemon_version(p: Prefix) -> str | None:
    """Version of the NTK daemon setup NA carries ("NTKDaemon 1.32.0 Setup PC.exe")."""
    found = [m.group(1) for f in (na_dir(p) / "resources/daemon").rglob("NTKDaemon*Setup*.exe")
             if (m := re.search(r"(\d+\.\d+\.\d+)", f.name))]
    return max(found, key=_vtuple) if found else None

def daemon_current(p: Prefix, reporter=None) -> bool:
    """Install the daemon NA carries when it is newer than the installed one.
    NA updating itself brings a newer daemon setup and then asks to install
    it through an elevation that does not exist under Wine; this app has
    always installed the daemon from NA's own files, so it does that here too.
    Returns whether it installed one."""
    want = bundled_daemon_version(p)
    exe = p.drive_c / NTK_REL / "NTKDaemon.exe"
    have = pe.version(exe) if exe.exists() else None
    if not want or (have and _vtuple(have) >= _vtuple(want)): return False
    ntk_daemon(p, reporter)
    return True

def ensure_daemon(p: Prefix, reporter=None) -> bool:
    """Start the NTK daemon if it is installed but not running. Returns whether
    it is running afterwards.

    The service is registered auto-start, but that only fires on a prefix boot.
    A Wine session that was restarted without one -- `vstenv wedge clear`, a
    killed wineserver, the first launch after a crash -- has services.exe up
    and the daemon down, and NA then shows "Please grant permission to Native
    Access to install dependencies" instead of its login (2026-10-16)."""
    r = null_reporter(reporter)
    if p.is_running("NTKDaemon.exe"): return True
    if not (p.drive_c / NTK_REL / "NTKDaemon.exe").exists(): return False   # not installed: setup's job
    p.sc("start", "NTKDaemon"); time.sleep(2)
    running = p.is_running("NTKDaemon.exe")
    r.log("started the NTK daemon" if running else "the NTK daemon did not start; NA will ask to install dependencies")
    return running

def pending_update(p: Prefix) -> Path | None:
    f = p.user_dir / "AppData/Local/nativeaccess2-updater/pending/Native-Access-latest.exe"
    return f if f.exists() else None

def apply_pending_update(p: Prefix, reporter=None) -> bool:
    r = null_reporter(reporter)
    f = pending_update(p)
    if not f: return False
    if p.is_running("Native Access.exe"): p.kill_exe("Native Access.exe")
    install_native_access(p, f, r)
    return True

def install_native_access(p: Prefix, installer: Path, reporter=None):
    """Install (or update) NA from an installer the user downloaded from NI, then apply the NA-side fixes."""
    r = null_reporter(reporter)
    installer = Path(installer)
    if not installer.is_file(): raise FileNotFoundError(f"installer not found: {installer}")
    if p.is_running("Native Access.exe"): p.kill_exe("Native Access.exe")
    from ... import runtime, setup
    if not runtime.status(p)["prepared"]: setup.prepare(p, r)
    install(p, installer, r)
    composition_off(p, r); ntk_daemon(p, r); config(p, r); download_location(p, r); dependency_patch(p, r); p.wait_idle()

def install_native_access_fixes(p: Prefix, reporter=None):
    """Re-apply the NA-side fixes to an already installed Native Access (repair)."""
    r = null_reporter(reporter)
    restore_stock(p, r); composition_off(p, r); ntk_daemon(p, r); config(p, r); download_location(p, r); dependency_patch(p, r); p.wait_idle()

def status(p: Prefix) -> dict:
    exe = na_exe(p)
    return {
        "installed": exe.exists(),
        "version": pe.version(exe) if exe.exists() else None,
        "ntk_daemon": (p.drive_c / NTK_REL / "NTKDaemon.exe").exists(),
        "ntk_version": pe.version(p.drive_c / NTK_REL / "NTKDaemon.exe") if (p.drive_c / NTK_REL / "NTKDaemon.exe").exists() else None,
        "dependency_patch": dependency_patched(p) if exe.exists() else False,
        "files": stock_status(p) if exe.exists() else "missing",
        "composition_off": composition_is_off(p) if exe.exists() else False,
        "pending_update": pending_update(p) is not None,
        "running": p.is_running("Native Access.exe"),
    }
