"""Patched Wine DLLs installed over the pinned Wine build.

The pinned Wine is used as upstream ships it, with a few exceptions: DLLs that
vstenv patches because a vendor's programs need what Wine lacks (the patches
live in patches/wine/, with a README). Today:

- dcomp.dll: DirectComposition. Steinberg's current products draw through it
  (their graphics2d.dll: HALion Sonic 7, and the same library in Cubase and
  Dorico of that generation); Wine's dcomp is stubs and they abort at start.
- advapi32.dll: Credential Manager attributes. Steinberg's License Engine
  stores its sign-in (the refresh token) with a credential attribute; Wine
  dropped attributes, so every restart of the engine found an "old format"
  token, reset it, and the user was "signed out automatically".

CI builds the DLLs from the Wine sources with those patches
(scripts/build-wine-fixes.sh) and attaches wine-fixes-<wine version>.tar.gz to
every release; this module installs them into the Wine build's PE directory,
keeping the originals next to them as .orig. Wine loads a builtin DLL from the
build directory even though the prefix's system32 holds a copy, so nothing in
the prefix needs touching.

The DLLs land in the build, not the prefix, so everything that runs this
Wine gets them: standalone programs and the yabridge plugin hosts alike.
"""
import hashlib, json, os, re, shutil, subprocess, tarfile, tempfile
from datetime import date
from pathlib import Path
from . import paths, wine
from .download import fetch, text
from .progress import null_reporter

RELEASE_REPO = wine.RELEASE_REPO
PE_DIR = "lib/wine/x86_64-windows"
MARKER_NAME = "vstenv-wine-fixes.json"
FIXES = {"dcomp.dll": "DirectComposition (Steinberg's VSTGUI: HALion Sonic 7, Cubase, Dorico; JUCE 8 GUIs: Spitfire Audio; Komplete Kontrol 3), "
                     "and hands composition-swapchain content to the host window; see-through menu windows stay see-through (Komplete Kontrol 3's menus blacked out the screen)",
         "dxgi.dll": "DXGI composition swapchains that present into the host window (JUCE 8 apps like the Spitfire app), and follow the app's resizes (TONEX drew pixelated after a resize)",
         "wined3d.dll": "keep-back-buffers swapchains and the composition GL present path (composition swapchains)",
         "win32u.dll": "window and OpenGL plumbing for composition swapchains",
         "d2d1.dll": "layers are drawn with their transparency and shape, and filled shapes have smooth edges (Baby Audio BA-1: values drawn over the names, letters with pieces missing); shapes with a point given twice no longer crash the plugin (Serum 2's wavetable editor froze the DAW), and see-through gradients are drawn see-through; Direct2D's copy blend mode (JUCE 8 plugins clear cached images with it; Minimal Audio's readouts smeared when they changed), and the shaders every drawing context needs are made once per device (Squash made them 190 times a second); shapes are drawn from a reused upload buffer instead of a new pair of buffers each and its D3D state is swapped in once per drawing session instead of twice per shape (Squash: 107% → 57% of a core)",
         "dwrite.dll": "font fallback reads an app's text once, as Windows does (SINE Player 1.4.5 crashed at start: JUCE has its text at position 0 only), and a program that asks for a font that is not installed can use the replacement Windows' way (MIDI Mutator drew no text)",
         "propsys.dll": "the Bluetooth device properties a program may ask for are known, so its search for devices starts (Waves' Nx head tracker crashed when it was closed)",
         "mshtml.dll": "web pages inside a plugin get the Internet Explorer version the plugin asked for, and WebSockets (Waves' preset browser stayed empty)",
         "winhttp.dll": "a WebSocket survives the server's \"are you still there?\" messages (the same preset browser would lose its connection after 20 seconds)",
         "ws2_32.dll": "a program can keep its network connections when one of its parts ends networking once too often (UA Connect lost every connection at its iLok step)",
         "crypt32.dll": "signatures whose details are stored in a different order than the strict one are checked correctly, as on Windows (FL Studio 2026 said \"The validity of the program could not be verified\" and closed)",
         "i386-windows/crypt32.dll": "the same, for 32-bit programs and installers",
         "sensapi.dll": "\"is the network up?\" answers the way Windows does (KORG Software Pass said \"No Internet Connection\")",
         "ntdll.dll": "a plugin host can hide Wine from JUCE 8.0.13 plugins (Minimal Audio's sign-in panel and interface stayed empty), Minimal Hub's Open button starts their standalone apps with Wine hidden too (Current showed an empty grey box), and DXVK no longer spins the CPU while it waits for the next screen refresh (SINE Player, Hammond B-3X: 40% of a core per open plugin)",
         "user32.dll": "a plugin host can be made DPI-aware on its own (Jamstix 4 will not embed its editor in an unaware host), and an embedded browser stops drawing when its page is hidden (SINE Player's Store page stayed over the Library)",
         "windows.globalization.dll": "a Windows.Globalization.Calendar (Cubase Pro and Artist stopped at start, in Safe-Start mode: Steinberg's head-tracking component makes one, #48)",
         "wbemprox.dll": "the list of network adapters that newer copy protection reads (Mastering The Mix said \"enable the network adapters\", error 28, and would not activate)",
         "advapi32.dll": "credential attributes (Steinberg's License Engine keeps its sign-in)",
         "ole32.dll": "drag-drop teardown survives a stale target (WebView2 apps crashed at startup)",
         "hidparse.sys": "HID controls with hundreds of usages reach Windows programs (Komplete Kontrol S-series MK1 keyboards)",
         "iphlpapi.dll": "listing the network adapters is cheap (KORG's TRITON lists them thousands of times as it starts: a minute, now seconds); Waves sees only the real network cards, so its licences stay with this computer",
         "x86_64-unix/nsiproxy.so": "the adapter list holds only interfaces that exist (it grew with every container or VPN interface since Wine started)",
         "sechost.dll": "a service's failure actions can be read (WiX installers read them before setting their own: iLok License Support 6 stopped there)",
         "i386-windows/sechost.dll": "the same, for 32-bit installer steps",
         "msi.dll": "an installer database saved with more than 65,535 strings reads back intact (Native Instruments' Kontakt 8 and Absynth 5 setups stopped half-way, and Native Access said the install failed)",
         "i386-windows/msi.dll": "the same, for 32-bit setups (NI's setups are 32-bit)",
         "powershell.exe": "answers \"is this program running?\" honestly (electron-builder installers: Softube Central); tells programs its version, 5.1 (Waves Central would not start); checks who signed a file, so apps can update themselves (Softube Central, UA Connect, UJAM)",
         "i386-windows/powershell.exe": "the same, for 32-bit installers",
         "wineasio.dll": "WineASIO's PE half: an ASIO driver over JACK/PipeWire for low-latency audio (Cubase); off until `vstenv wineasio enable`",
         "x86_64-unix/wineasio.dll.so": "WineASIO's unix half, under the name Wine loads it by",
         "vstenv-winsw.exe": "Windows services set up with WinSW run, as WinSW cannot register them under Wine (UJAM App's Install Service, #50)",
         "vstenv-crashout.exe": "when a windowed program or a plugin crashes, Wine's report of it reaches the log (it was written only for console programs)",
         "ntoskrnl.exe": "a USB driver is told the part of the name a program opened below its device, and can split a transfer into parts (Steinberg's eLicenser key: the eLicenser Control Center reads it)",
         "nirescan.exe": "NI controllers plugged in after Wine started are seen (Komplete Kontrol keyboards, Maschine; from ni-wine)",
         "x86_64-unix/winex11.so": "a cursor set from another process shows as an arrow, not nothing (WebView2 windows: Minimal Hub); a dropped file's dialog takes clicks, one taskbar click restores a minimized window, and closing a window ends its open menu first (Cubase 14); clicks in other programs no longer reach a Wine program behind them, and the click that brings one forward is not lost (Cubase 16 jumped in front and opened help tabs); JUCE popup menus stay open (Arturia V Collection ≡ menus closed at once, #44); a program no longer closes when the shared cursor-clipping window has gone after a partial Wine restart (the UJAM App closed as it started an installer); on Xwayland with NVIDIA, OpenGL windows with alpha bits exist again (Rust plugins on baseview such as Nyasynth crashed the DAW, #50), and such windows are copied onto the screen without closing the program (Arturia, Grind); full-screen menu windows that belong to another window are kept from the window manager (Komplete Kontrol's menus closed at once as a plugin); single-buffered OpenGL windows keep what they drew (FluxCenter was black); on wlroots compositors such as Mango, menus no longer take the focus and close at once (Valhalla Supermassive, #54); a click from an input device that has just gone no longer closes every Wine program with the focus (the Spitfire Audio app closed on Xwayland); on Wayland desktops, knobs that drag endlessly turn by the distance the mouse moved instead of faster and faster (WideFire)",
         "x86_64-unix/ntdll.so": "a program that asks for it (WINE_FILE_BIRTH_TIME=1, set for D16 plugins) gets the real creation date of files and folders instead of the last change: D16 plugins asked to be activated again each time (#53)",
         "x86_64-unix/winealsa.so": "MIDI ports that cannot be connected to are no longer listed (PipeWire's own ports showed as MIDI inputs that failed with \"the driver was not enabled\" in FL Studio), and an input that fails to open can be opened again instead of staying \"already allocated\"",
         "x86_64-unix/opengl32.so": "single-buffered OpenGL windows show what they draw instead of black (FluxCenter)",
         "x86_64-unix/win32u.so": "menu icons keep their alpha (32-bit menu bitmaps are alpha-blended); a see-through window drawn through DirectComposition keeps its alpha when its opacity changes (Komplete Kontrol 3); built with FreeType and fontconfig",
         "bin/wineserver": "a program can open a name below a device interface, as on Windows (the eLicenser key's pipes); a plugin's new threads start at normal priority, as on Windows, instead of inheriting the bridge's realtime policy (twelve SINE Players' busy workers froze the desktop and caused xruns, #41); time-critical ones get the strongest nice value; WINE_KEEP_INHERITED_RT=1 keeps the old inheritance; in a program whose audio_helpers setting is on, threads at priority 15 and up (the audio workers) run SCHED_FIFO 70-80 where RLIMIT_RTPRIO allows (Cubase on WineASIO at 64 samples dropped periods)"}

# Windows Runtime classes a fix adds. Wine finds a class's DLL through
# HKLM\Software\Microsoft\WindowsRuntime\ActivatableClassId\<class>, which
# wineboot writes only when the prefix is made, so a prefix older than the fix
# gets the key from register_classes.
CLASSES = {"Windows.Globalization.Calendar": "windows.globalization.dll"}
CLASS_KEY = "HKLM\\Software\\Microsoft\\WindowsRuntime\\ActivatableClassId"

def missing_classes(p) -> list[str]:
    """Classes whose fix is installed but which the prefix does not register yet."""
    try: text = (p.path / "system.reg").read_text(errors="replace")
    except OSError: return []
    want = [c for c, dll in CLASSES.items() if has(p.build, dll)]
    return [c for c in want if f"\\\\ActivatableClassId\\\\{c}]".lower() not in text.lower()]   # system.reg doubles each backslash

def register_classes(p, reporter=None) -> list[str]:
    """Register the classes the installed fixes add. Returns what was registered."""
    r = null_reporter(reporter)
    r.step("Windows Runtime classes")
    todo = missing_classes(p)
    if not todo: r.skip("registered"); return []
    p.reg_import_values({f"{CLASS_KEY}\\{c}": {"DllPath": ("REG_SZ", f"C:\\windows\\system32\\{CLASSES[c]}")} for c in todo},
                        name="vstenv-winrt-classes.reg")
    left = [c for c in todo if not p.reg_query(f"{CLASS_KEY}\\{c}").get("DllPath")]   # system.reg is written later, by wineserver
    (r.fail if left else r.ok)(("not registered: " + ", ".join(left)) if left else ", ".join(todo))
    return [c for c in todo if c not in left]

def dest(build: wine.WineBuild, name: str) -> Path:
    """Where a packaged file goes in the Wine build: a bare name is a 64-bit PE
    module (lib/wine/x86_64-windows); a name with a folder, such as
    i386-windows/powershell.exe, is relative to lib/wine; bin/wineserver to the build's root."""
    if name.startswith("bin/"): return build.root / name
    return build.root / ("lib/wine/" + name if "/" in name else f"{PE_DIR}/{name}")

def wine_version(build=None) -> str:
    """The pinned Wine's version number, from the build's directory name."""
    name = (build.root.name if build is not None else wine.WINE_BUILD["name"])
    m = re.search(r"wine-(\d+(?:\.\d+)*)", name)
    return m.group(1) if m else "unknown"

def asset_name(build=None) -> str: return f"wine-fixes-{wine_version(build)}.tar.gz"

_sha_cache: dict[tuple, str] = {}

def _sha(f: Path) -> str:
    """sha256 of a file, remembered per file state: installed() is asked many times in one
    pass (per DLL, per vendor), and each time hashed every patched file again."""
    try: st = f.stat(); key = (str(f), st.st_size, st.st_mtime_ns)
    except OSError: key = None
    if key in _sha_cache: return _sha_cache[key]
    h = hashlib.sha256()
    with open(f, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""): h.update(block)
    if key is not None:
        if len(_sha_cache) > 256: _sha_cache.clear()
        _sha_cache[key] = h.hexdigest()
    return h.hexdigest()

def marker(build: wine.WineBuild) -> dict | None:
    try:
        f = build.root / MARKER_NAME
        return json.loads(f.read_text()) if f.exists() else None
    except (OSError, ValueError): return None

def installed(build: wine.WineBuild | None) -> dict[str, str]:
    """The patched DLLs actually in place: name -> sha256, per the marker and
    verified against the files (a re-extracted Wine silently puts the stock DLL back)."""
    if build is None: return {}
    m = marker(build) or {}
    out = {}
    for name, sha in (m.get("files") or {}).items():
        f = dest(build, name)
        if f.exists() and _sha(f) == sha: out[name] = sha
    return out

def has(build: wine.WineBuild | None, dll: str) -> bool: return dll in installed(build)

def status(build: wine.WineBuild | None) -> dict:
    inst = installed(build)
    # only what the installed tarball carries: an older release without bin/wineserver is complete, not missing it for good
    m = marker(build) or {}
    offered = set(m.get("offered") or FIXES)
    rejected = m.get("rejected") or {}      # a server that failed its start check is not missing: retried when the tarball carries another
    missing = [d for d in FIXES if d in offered and d not in inst and d not in rejected]
    return {"installed": not missing, "files": sorted(inst), "missing": missing, "asset": asset_name(build), "marker": marker(build) if build else None}

def _release(r) -> tuple[dict | None, str]:
    """The app's latest release (its JSON) and tag, or (None, '') when offline."""
    try:
        rel = json.loads(text(f"https://api.github.com/repos/{RELEASE_REPO}/releases/latest"))
        return rel, rel.get("tag_name", "")
    except Exception as e:
        r.log(f"could not read {RELEASE_REPO} releases: {str(e)[:80]}"); return None, ""

def _locate(build, r) -> tuple[Path | None, dict | None, str, str]:
    """Where the fixes come from: VSTENV_WINE_FIXES (a local tarball, for builds made
    by hand) as a path, else the asset on the app's latest release, not yet fetched.
    Returns (local path, release asset, label, release tag)."""
    override = os.environ.get("VSTENV_WINE_FIXES")
    if override:
        f = Path(override).expanduser()
        if f.is_file(): return f, None, f"{f.name} (VSTENV_WINE_FIXES)", "local"
        r.log(f"VSTENV_WINE_FIXES={override} does not exist; ignoring")
    name = asset_name(build)
    from . import published
    a = published.find(name=name)            # with its fingerprint, checked after the download
    if a is not None: return None, a, f"{name} ({RELEASE_REPO} release {a['tag']}, verified)", a["tag"]
    rel, tag = _release(r)
    if rel is None: return None, None, "", ""
    a = next((a for a in rel.get("assets", []) if a.get("name") == name), None)
    return None, a, f"{name} ({RELEASE_REPO} release {tag})" if a else "", tag

# Files without which nothing starts, and the program that shows whether they work here.
START_CHECK = {"bin/wineserver": "bin/wineserver", "x86_64-unix/ntdll.so": "bin/wine"}

def _runs(exe: Path) -> bool:
    """The program starts and answers --version (the rebuilt wineserver is linked against this system's libraries)."""
    try: return subprocess.run([str(exe), "--version"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError): return False

LOCK_NAME = ".vstenv-wine-fixes.lock"

def install(build: wine.WineBuild, reporter=None, force=False, wait=True) -> dict[str, str] | None:
    """Put the release's patched DLLs into the Wine build. Idempotent: nothing is
    touched when the installed set came from the latest release (or, offline, when
    every file is in place). Returns what is installed. One at a time: the window's
    update pass and the menu launcher's catch-up (setup.catch_up_fixes) may both
    start; with wait=False the second returns None instead of waiting."""
    import fcntl
    try: lock = open(build.root / LOCK_NAME, "a")
    except OSError: lock = None              # a read-only build: _install fails on its own terms
    try:
        if lock is not None:
            try: fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except OSError: return None
        return _install(build, reporter, force)
    finally:
        if lock is not None: lock.close()

def _install(build: wine.WineBuild, reporter=None, force=False) -> dict[str, str]:
    r = null_reporter(reporter)
    r.step("Wine fixes (patched DLLs)")
    tgz, asset, label, tag = _locate(build, r)
    in_place = not status(build)["missing"]
    current = (marker(build) or {}).get("release")
    available = tgz is not None or asset is not None
    if not force and in_place and (not available or (tag and tag == current)):
        r.skip(f"in place: {', '.join(sorted(installed(build)))}" + (f" ({current})" if current else "")); return installed(build)
    if not available:
        r.fail(f"no {asset_name(build)} on the latest {RELEASE_REPO} release (or offline); Steinberg's DirectComposition programs stay unavailable")
        return installed(build)
    if tgz is None:   # cached per release: the same asset name carries a different build on every release
        tgz = fetch(asset["browser_download_url"], paths.DOWNLOADS / f"{tag}-{asset_name(build)}", sha256=asset.get("sha256"), reporter=r, label="wine fixes")
        for old in paths.DOWNLOADS.glob(f"v*-{asset_name(build)}"):      # one per release piled up for ever: only this one is kept
            if old != tgz:
                try: old.unlink()
                except OSError: pass
    with tempfile.TemporaryDirectory(prefix="wine-fixes-") as tmp:
        with tarfile.open(tgz) as t: t.extractall(tmp, filter="tar")
        src = next((d for d in Path(tmp).rglob("manifest.json")), None)
        if src is None: r.fail(f"{tgz.name} has no manifest.json"); return installed(build)
        man = json.loads(src.read_text()); src = src.parent
        if man.get("wine_version") != wine_version(build):
            r.fail(f"{tgz.name} is for Wine {man.get('wine_version')}, this build is {wine_version(build)}"); return installed(build)
        done, rejected = {}, {}
        was_rejected = (marker(build) or {}).get("rejected") or {}
        try:
            for name, sha in man.get("files", {}).items():
                if ".." in Path(name).parts or Path(name).is_absolute(): r.log(f"{name}: not a file of the Wine build; skipped"); continue
                f = src / name
                if not f.exists() or _sha(f) != sha: r.log(f"{name}: missing or hash mismatch in {tgz.name}; skipped"); continue
                if not force and was_rejected.get(name) == sha: rejected[name] = sha; continue   # same build failed before: not checked again
                dst = dest(build, name); dst.parent.mkdir(parents=True, exist_ok=True)
                orig = dst.with_suffix(dst.suffix + ".orig")
                if dst.exists() and not orig.exists() and _sha(dst) != sha: shutil.copy2(dst, orig)
                if dst.exists() and _sha(dst) == sha: done[name] = sha; continue
                tmpf = dst.with_name(f".{dst.name}.new")
                shutil.copy2(f, tmpf); tmpf.replace(dst)      # rename: a running program keeps its old mapping
                if name in START_CHECK and not _runs(build.root / START_CHECK[name]):   # one that does not start breaks every program
                    r.log(f"{name} from {tgz.name} does not run here; the stock one is back")
                    if orig.exists(): shutil.copy2(orig, tmpf); tmpf.replace(dst)
                    rejected[name] = sha; continue
                done[name] = sha
        finally:   # record what did land even if a later copy failed (disk full): status() must not deny a DLL that is in place
            m = marker(build) or {}
            files = dict(m.get("files") or {}); files.update(done)
            (build.root / MARKER_NAME).write_text(json.dumps({"wine_version": wine_version(build), "files": files, "source": label, "release": tag, "offered": sorted(man.get("files", {})), "rejected": rejected,
                                                               "patches": man.get("patches", []), "installed": date.today().isoformat()}, indent=2))
    (r.ok if done else r.fail)(", ".join(f"{n} ({FIXES.get(n, 'patched')})" for n in done) if done else "nothing usable in the tarball")
    return installed(build)

def remove(build: wine.WineBuild, reporter=None) -> list[str]:
    """Put the stock DLLs back from their .orig copies; a fix with no stock original is an addition (WineASIO) and is deleted."""
    r = null_reporter(reporter); r.step("Restoring stock Wine DLLs")
    back = []
    for name in list((marker(build) or {}).get("files") or {}):
        dst = dest(build, name); orig = dst.with_suffix(dst.suffix + ".orig")
        if orig.exists(): orig.replace(dst); back.append(name)
        elif dst.exists(): dst.unlink(); back.append(name)
    (build.root / MARKER_NAME).unlink(missing_ok=True)
    r.ok(", ".join(back) if back else "nothing to restore")
    return back
