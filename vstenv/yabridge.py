"""Bridge the prefix's Windows plugins to Linux DAWs with yabridge.

yabridge runs plugins with the `wine` on PATH (or WINELOADER). Its host
launcher, which the app installs, is taught to run a prefix with the wine the
prefix records, so prefix and plugin host can never drift apart while every
other prefix keeps its own wine (see "which wine runs the plugin host").
Vendor modules add their own plugin directories (Vendor.plugin_dirs).
"""
import json, os, re, shutil, subprocess, tarfile
from pathlib import Path
from . import APP_ID, paths
from .download import fetch, text
from .progress import null_reporter
from .wine import Prefix

YAB_DIR = Path.home() / ".local/share/yabridge"
YCTL = YAB_DIR / "yabridgectl"
STANDARD_DIRS = [
    "Program Files/VstPlugins",
    "Program Files/Steinberg/VstPlugins",
    "Program Files/Common Files/VST2",
    "Program Files/Common Files/Steinberg/VST2",
    "Program Files/Common Files/VST3",
    "Program Files/Common Files/CLAP",
    "Program Files (x86)/VstPlugins",       # the 32-bit VST2 install folder in the registry (runtime.VST2_32)
]
BROAD = ("", "Program Files", "Program Files/Common Files", "Program Files (x86)")

def _yctl_env(p: Prefix) -> dict:
    """yabridgectl env: our wine first on PATH; config in the *host* ~/.config so
    a yabridgectl run outside the sandbox sees the same plugin dirs."""
    e = p.env()
    # Inside Flatpak XDG_* are remapped to ~/.var/app/<id>/...; yabridgectl must see
    # the host locations (its libs in ~/.local/share/yabridge, config in ~/.config)
    # because the DAW-side yabridge on the host reads the same places.
    e["XDG_CONFIG_HOME"] = str(Path.home() / ".config"); e["XDG_DATA_HOME"] = str(Path.home() / ".local/share")
    return e

def installed() -> str | None:
    if not YCTL.exists(): return None
    if (m := build_marker()):          # the build number: vstenv's own fixes change without the commit changing (#59)
        return f"{m.get('yabridge_commit', '?')} build {build_rev(m)} (git {m.get('yabridge_ref', 'master')}, built for wine {m.get('wine_version', '?')})"
    try: return subprocess.run([str(YCTL), "--version"], capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception: return "unknown"

# --- which yabridge works with which Wine ------------------------------------------------------
# yabridge's last release (5.1.1, Nov 2024) predates the window-management changes
# in Wine 9.22: with newer Wine, mouse clicks in bridged plugin GUIs land in the
# wrong place, in every DAW. The fix lives in yabridge's master branch, so CI
# builds master against its pinned Wine (scripts/build-yabridge.sh, published with
# each release) and installs that instead of the upstream release. nilinux's
# releases carry the same build for the same pinned Wine, so they are a fallback.
RELEASE_REPOS = ("dguedry/vstenv", "dguedry/nilinux")
MARKER = YAB_DIR / "vstenv-build.json"
LEGACY_MARKER_NAME = "nilinux-build.json"     # the same tarball, installed by nilinux
WINE_NEEDS_MASTER = (9, 22)
# Revision of vstenv's own yabridge changes (patches/yabridge, BUILD_REV in
# scripts/build-yabridge.sh); an installed CI build older than this is replaced.
# 2: the log's "wine version" names the Wine in <prefix>/wineloader, not PATH's.
# 3: built with GCC 13 again (CI pinned to ubuntu-24.04); the GCC 15 builds of
#    2026-11-08..18 crashed every plugin at load on Ubuntu 24.04 systems (#20).
# 4: built from dguedry/yabridge (vstenv branch): ARA bridging for VST3 (yabridge#500 + fixes).
# 5: CLAP plugins' notifications (params rescan, request_restart, ...) no longer wait for
#    the DAW's main thread: Bitwig said "Plug-in host is not responding" (WideFire).
# 6: a plugin host stuck while exiting (Kontakt 8 online, #59) no longer keeps the DAW from closing.
# 7: each message between the DAW and a plugin goes out in one write: handing over an audio
#    buffer takes about a tenth less time and processor.
# 8: a DAW that asks for plugins at 100% on a desktop scaled to more gets them at the desktop's size.
BUILD_REV = 8

def build_rev(marker: dict | None) -> int:
    try: return int((marker or {}).get("vstenv_build_rev", 1))
    except (TypeError, ValueError): return 1

def outdated() -> bool:
    """True when the installed yabridge is our build for this Wine, but without the
    fixes this version of the app brings. The update pass installs those once; when
    that download failed, or the window was closed first, nothing tried again before
    the next release, and Health showed the same commit for both (#59: a DAW still
    hung on quit with 0.1.335, on the yabridge of 0.1.333)."""
    m = build_marker(); pinned = pinned_wine_version()
    return bool(YCTL.exists() and m and pinned and str(m.get("wine_version", "")).startswith(pinned) and build_rev(m) < BUILD_REV)

def _tarball_marker(tgz: Path) -> dict | None:
    try:
        with tarfile.open(tgz) as t:
            for m in t.getmembers():
                if Path(m.name).name in (MARKER.name, LEGACY_MARKER_NAME) and (f := t.extractfile(m)):
                    return json.loads(f.read().decode(errors="replace"))
    except (OSError, tarfile.TarError, ValueError): pass
    return None

def build_marker() -> dict | None:
    """Metadata of a CI-built yabridge, or None for an upstream release."""
    for m in (MARKER, MARKER.with_name(LEGACY_MARKER_NAME)):
        try:
            if m.exists(): return json.loads(m.read_text(errors="replace"))
        except (OSError, ValueError): return None
    return None

def pinned_wine_version() -> str:
    from .wine import WINE_BUILD
    m = re.search(r"[0-9]+(?:\.[0-9]+)+", WINE_BUILD["name"])
    return m.group(0) if m else ""

def _vtuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])

def needs_master(wine_version: str) -> bool:
    return bool(wine_version) and _vtuple(wine_version) >= WINE_NEEDS_MASTER

def pick_asset(assets: list[dict], wine_version: str) -> dict | None:
    """The nilinux-built yabridge tarball for exactly this Wine version, from a
    GitHub release's asset list ([{'name', 'browser_download_url'}, ...])."""
    pat = re.compile(rf"^yabridge-[0-9a-f]+-wine-{re.escape(wine_version)}\.tar\.gz$")
    for a in assets:
        if pat.match(a.get("name", "")): return a
    return None

def compatibility() -> tuple[bool, str]:
    """(ok, detail) for the installed yabridge against the pinned Wine."""
    if not YCTL.exists(): return False, "not installed"
    pinned = pinned_wine_version()
    if (m := build_marker()):
        if outdated(): return False, (f"build {build_rev(m)} is installed, but this version of VST Environment brings build {BUILD_REV}: "
                                      "its fixes for plugins in your DAW are missing")
        if pinned and str(m.get("wine_version", "")).startswith(pinned): return True, f"CI build {m.get('yabridge_commit', '?')} for wine {pinned}"
        return False, f"built for wine {m.get('wine_version', '?')}, but this app pins wine {pinned}"
    if not needs_master(pinned): return True, f"upstream release; fine with wine {pinned}"
    return False, (f"upstream release {installed()} predates Wine 9.22's window changes: with wine {pinned} mouse clicks in "
                   "bridged plugin GUIs land in the wrong place, in every DAW")

def _find_build_tarball(wine_version: str, r, fresh=False) -> tuple[Path | None, str]:
    """A CI-built yabridge for this Wine: VSTENV_YABRIDGE_TARBALL, else the asset
    attached to the latest release of RELEASE_REPOS. Returns (local path, label).
    fresh: download again even if a tarball of that name is cached (a newer build
    can keep the name: same yabridge commit, same Wine)."""
    override = os.environ.get("VSTENV_YABRIDGE_TARBALL")
    if override:
        f = Path(override).expanduser()
        if f.is_file(): return f, f"{f.name} (VSTENV_YABRIDGE_TARBALL)"
        r.log(f"VSTENV_YABRIDGE_TARBALL={override} does not exist; ignoring")
    from . import published
    a = published.find(pattern=re.compile(rf"^yabridge-[0-9a-f]+-wine-{re.escape(wine_version)}\.tar\.gz$"))
    if a is not None:          # with its fingerprint: a file swapped on the release is refused by fetch
        return (fetch(a["browser_download_url"], paths.DOWNLOADS / a["name"], sha256=a["sha256"], reporter=r, label="yabridge", force=fresh),
                f"{a['name']} ({published.REPO} release {a['tag']}, verified)")
    for repo in RELEASE_REPOS:
        try:
            rel = json.loads(text(f"https://api.github.com/repos/{repo}/releases/latest"))
        except Exception as e:
            r.log(f"could not read {repo} releases: {str(e)[:80]}"); continue
        a = pick_asset(rel.get("assets", []), wine_version)
        if a: return fetch(a["browser_download_url"], paths.DOWNLOADS / a["name"], reporter=r, label="yabridge", force=fresh), f"{a['name']} ({repo} release {rel.get('tag_name', '')})"
    return None, ""

def _install_tarball(tgz: Path, r):
    """Put the tarball's yabridge/ contents into ~/.local/share/yabridge.

    The directory itself is never renamed or removed: under Flatpak it is a
    `--filesystem=` grant, i.e. a bind mount, and renaming a mount point fails
    with EBUSY. Files are replaced one by one through a temporary name in the
    same directory, which is also what keeps a running DAW safe -- a plugin has
    the old libraries mapped, and overwriting them in place would crash it,
    while a rename just leaves it on the old inode.
    """
    YAB_DIR.mkdir(parents=True, exist_ok=True)
    staging = YAB_DIR.parent / (YAB_DIR.name + ".new")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        with tarfile.open(tgz) as t: t.extractall(staging, filter="tar")
        src = staging / "yabridge"
        if not src.is_dir():                      # tarball without the leading directory
            src = staging
        bak = YAB_DIR / "previous"                # keep the replaced files inside the mount
        shutil.rmtree(bak, ignore_errors=True); bak.mkdir(parents=True, exist_ok=True)
        for f in sorted(src.iterdir()):
            if f.is_dir(): continue               # the release tarballs are flat
            dst = YAB_DIR / f.name
            if dst.exists():
                try: shutil.copy2(dst, bak / f.name)
                except OSError: pass
            tmp = YAB_DIR / f".{f.name}.new"
            shutil.copy2(f, tmp)
            tmp.replace(dst)                      # atomic within the same directory
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    (Path.home() / ".local/bin").mkdir(parents=True, exist_ok=True)
    link = Path.home() / ".local/bin/yabridgectl"
    if link.is_symlink() and not link.exists(): link.unlink()      # dangling (an old install)
    if not link.exists(): link.symlink_to(YCTL)

def install(reporter=None, force=False) -> str:
    """Install yabridge, or replace an upstream release that cannot work with the
    pinned Wine by our CI build of yabridge master; then make sure its
    host launcher runs each prefix with the wine it records. Idempotent. One at a
    time: the window and a DAW that just closed (setup.catch_up_fixes) may both start."""
    import fcntl
    r = null_reporter(reporter)
    try: paths.DATA.mkdir(parents=True, exist_ok=True); lock = open(paths.DATA / "yabridge-install.lock", "a")
    except OSError: lock = None
    try:
        if lock is not None: fcntl.flock(lock, fcntl.LOCK_EX)
        res = _install(r, force)
    finally:
        if lock is not None: lock.close()
    ensure_host_launchers(r)
    return res

def _install(r, force) -> str:
    pinned = pinned_wine_version()
    marker = build_marker()
    stale = False                                 # our build for this Wine, but older vstenv changes
    if YCTL.exists() and not force:
        if marker and pinned and str(marker.get("wine_version", "")).startswith(pinned):
            if build_rev(marker) >= BUILD_REV: return installed() or "present"
            stale = True
        if not marker and not needs_master(pinned): return installed() or "present"
    r.step(("Updating" if stale else "Installing") + " yabridge" + (f" for wine {pinned}" if pinned else ""))
    tgz, label = _find_build_tarball(pinned, r, fresh=stale)
    if stale and tgz is not None and build_rev(_tarball_marker(tgz)) < BUILD_REV:
        r.skip(f"keeping {installed()}; the published build is not updated yet"); return installed() or "present"
    if tgz is not None:
        _install_tarball(tgz, r)
        if not MARKER.exists() and not MARKER.with_name(LEGACY_MARKER_NAME).exists():
            MARKER.write_text(json.dumps({"yabridge_ref": "unknown", "yabridge_commit": "unknown", "wine_version": pinned}))
        r.ok(label); return installed() or "present"
    if YCTL.exists():
        r.skip(f"keeping {installed()}; no CI build for wine {pinned} is published yet"); return installed() or "present"
    rel = json.loads(text("https://api.github.com/repos/robbert-vdh/yabridge/releases/latest"))
    url = next(a["browser_download_url"] for a in rel["assets"]
               if re.fullmatch(r"yabridge-[0-9.]+\.tar\.gz", a["name"]))
    tgz = fetch(url, paths.DOWNLOADS / Path(url).name, reporter=r, label="yabridge")
    _install_tarball(tgz, r)
    r.ok(rel["tag_name"] + (" -- NOTE: too old for this wine, see Health" if needs_master(pinned) else "")); return rel["tag_name"]

def registry_vst_path(p: Prefix) -> Path | None:
    for hive in ("system.reg", "user.reg"):
        f = p.path / hive
        if not f.exists(): continue
        txt = f.read_text(errors="ignore")
        for m in re.finditer(r"^\[Software\\\\(?:Wow6432Node\\\\)?VST\][^\[]*", txt, re.M | re.S):
            v = re.search(r'"VSTPluginsPath"="(.*)"', m.group(0))
            if v:
                host = p.to_host(v.group(1).replace("\\\\", "\\"))
                if host.is_dir(): return host
    return None

def plugin_dirs(p: Prefix, extras=()) -> list[Path]:
    """Standard dirs (created), registry VST2 path, discovered .vst3/.clap dirs, extras."""
    out: list[Path] = []
    def add(d: Path):
        d = Path(d)
        try: rel = str(d.resolve().relative_to(p.drive_c.resolve()))
        except ValueError: rel = None
        if rel is not None and rel.rstrip("/") in BROAD or rel == ".": return
        # yabridge scans each registered dir recursively, so a dir already covered
        # by an ancestor in the list would bridge its plugins a second time (a
        # plugin in Common Files/VST3/Soundtoys, with VST3 itself registered, was
        # bridged both flat and under Soundtoys/ -> doubled in DAWs). Skip a dir
        # nested under one already added, and drop any already-added dir that this
        # one is an ancestor of.
        rd = d.resolve()
        if any(rd == a.resolve() or rd.is_relative_to(a.resolve()) for a in out): return
        out[:] = [a for a in out if not a.resolve().is_relative_to(rd)]
        out.append(d)
    from . import vendors
    for rel in STANDARD_DIRS + [d for v in vendors.all() for d in v.plugin_dirs()]:
        d = p.drive_c / rel; d.mkdir(parents=True, exist_ok=True); add(d)
    rp = registry_vst_path(p)
    if rp: add(rp)
    pf = p.drive_c / "Program Files"
    # A plugin inside an application's own folder is that application's: Cubase 16's
    # Cubase 16/VST3 (its own effects, VST Connect, VST Renderer) and HALion Sonic's
    # metronome.vst3 load only in the program that ships them, and bridged into a
    # Linux DAW they hung REAPER's plugin scan (2026-11-30). Vendor modules name
    # those folders; the standard plugin folders always stay.
    standard = [(p.drive_c / s).resolve() for s in STANDARD_DIRS]
    private = [(p.drive_c / d).resolve() for v in vendors.all() for d in v.private_plugin_dirs()]
    def is_private(f: Path) -> bool:
        rf = f.resolve()
        return any(rf.is_relative_to(x) for x in private) and not any(rf.is_relative_to(s) for s in standard)
    for f in sorted(pf.rglob("*")):
        if f.suffix.lower() in (".vst3", ".clap") and "Program Files (x86)" not in str(f):
            if len(f.relative_to(pf).parts) <= 6 and not is_private(f): add(f.parent)
    for e in extras:
        d = Path(e) if str(e).startswith("/") else p.drive_c / e
        if not d.is_dir(): raise FileNotFoundError(f"extra plugin dir not found: {d}")
        add(d)
    return out

def plugin_signature(p: Prefix) -> frozenset:
    """What plugins exist in the prefix right now, cheap enough to poll.

    Name and size only -- opening or hashing 175MB of Kontakt every few seconds
    to answer "has anything appeared?" would be absurd. A plugin being replaced
    by a different build of the same size is not something this needs to catch;
    the exit-time sync covers that.
    """
    out = set()
    pf = p.drive_c / "Program Files"
    if not pf.is_dir():
        return frozenset()
    for f in pf.rglob("*"):
        if f.suffix.lower() not in (".vst3", ".clap", ".dll"):
            continue
        if "Program Files (x86)" in str(f):
            continue
        try:
            if len(f.relative_to(pf).parts) > 6:
                continue
            out.add((str(f), f.stat().st_size))
        except OSError:
            continue        # vanished or unreadable mid-scan: it will show up next time
    return frozenset(out)

# What the last completed sync bridged, as a digest of plugin_signature(): plugins
# that arrived by any other road (a store app the installer itself left running,
# an app closed after vstenv was) are noticed by comparing (Waves L2, 2026-12-15).
BRIDGED_SIG = "bridged-plugins.sig"

def _digest(sig: frozenset) -> str:
    import hashlib
    return hashlib.sha1("\n".join(f"{n}:{s}" for n, s in sorted(sig)).encode(errors="replace")).hexdigest()

def mark_bridged(sig: frozenset):
    try: paths.DATA.mkdir(parents=True, exist_ok=True); paths.write_atomic(paths.DATA / BRIDGED_SIG, _digest(sig))
    except OSError: pass

def unbridged(p: Prefix, sig: frozenset | None = None) -> bool:
    """Whether plugin files have come, gone or changed since the last completed sync."""
    if sig is None: sig = plugin_signature(p)
    try: return (paths.DATA / BRIDGED_SIG).read_text().strip() != _digest(sig)
    except OSError: return bool(sig)

def sync(p: Prefix, reporter=None, extras=()) -> dict:
    r = null_reporter(reporter)
    forget_status(p)                # what this does is exactly what the cache holds
    install(r)
    # Never hand plugins to a DAW that would run them with another Wine: its
    # prefix update replaces this prefix's DLLs (seen with the host's wine 9.0).
    p.declare_wine(r)
    st, detail = plugin_wine_status(p)
    if st != "active":
        r.step("Bridging plugins"); r.skip(f"not yet — {detail}")
        return {"dirs": [], "returncode": 0, "output": "", "summary": f"plugins not bridged: {detail}", "skipped": st}
    dirs = plugin_dirs(p, extras)
    before = plugin_signature(p)    # read first: what lands during the sync counts as not bridged yet
    r.step("Registering plugin directories")
    env = _yctl_env(p)
    # Remove our own dirs that we no longer register (e.g. a VST3 subfolder that a
    # past version added and that the parent VST3 dir now covers). yabridgectl only
    # ever gains dirs from `add`; a stale one keeps re-bridging its plugins, which a
    # DAW then lists twice. Only touch dirs under *this* prefix; foreign ones are
    # handled below, and third-party dirs are left alone.
    from . import prefixes
    wanted = {str(Path(d).resolve()) for d in dirs}
    for reg in prefixes.yabridgectl_dirs(status(p)):
        owner = prefixes.prefix_of_dir(reg)
        if owner is not None and prefixes._same(owner, p.path) and str(Path(reg).resolve()) not in wanted:
            subprocess.run([str(YCTL), "rm", reg], capture_output=True, env=env)
    for d in dirs:
        subprocess.run([str(YCTL), "add", str(d)], capture_output=True, env=env)
    r.ok(f"{len(dirs)} directories")
    # The vstenv that runs owns the bridges. Directories of *other* vstenv prefixes
    # (the Flatpak vs a source install) would make same-named plugins link into a
    # prefix whose vendor daemon is not the one running -- and hang in every DAW.
    # Third-party prefixes the user registered themselves are left alone.
    from . import prefixes
    foreign = prefixes.foreign_yabridge_dirs(p, status(p))
    removed = []
    if foreign:
        r.step("Unregistering other vstenv prefixes' plugin directories")
        for d in foreign:
            cp0 = subprocess.run([str(YCTL), "rm", d], capture_output=True, text=True, env=env)
            if cp0.returncode == 0: removed.append(d)
            else: r.log(f"could not remove {d}: {(cp0.stderr or cp0.stdout).strip()[:100]}")
        owners = sorted({prefixes.short(prefixes.prefix_of_dir(d)) for d in removed if prefixes.prefix_of_dir(d)})
        r.ok(f"{len(removed)} from {', '.join(owners)}" if removed else "nothing removed")
    r.step("Syncing yabridge")
    cp = subprocess.run([str(YCTL), "sync", "--prune"], capture_output=True, text=True, env=env, timeout=1800)
    forget_status(p)
    summary = next((l for l in cp.stdout.splitlines() if l.startswith("Finished")), "")
    if not summary: summary = (cp.stderr or cp.stdout).strip().splitlines()[-1:] or [""]; summary = summary[0][:160]
    (r.ok if cp.returncode == 0 else r.fail)(summary)
    if cp.returncode == 0: mark_bridged(before)
    for l in cp.stdout.splitlines():
        if l.startswith("WARNING"): r.log(l)
    return {"dirs": [str(d) for d in dirs], "removed_dirs": removed, "returncode": cp.returncode, "output": cp.stdout, "summary": summary}

# `yabridgectl status` walks every plugin dir (3-4 s here); the GUI's pages ask
# for it more than once per refresh, so one answer serves for a short while.
# sync() forgets it, since that is what changes it.
_status_cache: dict[str, tuple[float, str]] = {}
STATUS_TTL = 30.0

# `yabridgectl status` reads every plugin file, about 3 s for 140 plugins, and
# the Plugins page waited for it on every visit and every app start. Its answer
# changes only when a plugin folder, yabridge's own output folders, its config
# or yabridgectl itself change, so the last answer is kept on disk with the
# modification times of those, and reused while none of them moved.
STATUS_DISK = "yabridgectl-status.json"

def _status_fingerprint() -> list:
    cfg = Path.home() / ".config/yabridgectl/config.toml"
    watched = [YCTL, cfg] + [Path.home() / d / "yabridge" for d in (".vst", ".vst3", ".clap")]
    try:
        watched += [Path(m) for m in re.findall(r"^\s*'([^']+)',?\s*$", cfg.read_text(errors="replace"), re.M)]
    except OSError: pass
    out = []
    for f in watched:
        try: out.append([str(f), f.stat().st_mtime_ns])
        except OSError: out.append([str(f), None])
    return out

def _status_from_disk(p: Prefix, fp: list) -> str | None:
    try:
        d = json.loads((paths.CACHE / STATUS_DISK).read_text()).get(str(p.path)) or {}
        return d["out"] if d.get("fingerprint") == fp else None
    except (OSError, ValueError, KeyError, AttributeError): return None

def _status_to_disk(p: Prefix, fp: list, out: str):
    f = paths.CACHE / STATUS_DISK
    try: data = json.loads(f.read_text())
    except (OSError, ValueError): data = {}
    if not isinstance(data, dict): data = {}
    data[str(p.path)] = {"fingerprint": fp, "out": out}
    try:
        f.parent.mkdir(parents=True, exist_ok=True); tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(data)); tmp.replace(f)
    except OSError: pass

def status(p: Prefix, fresh=False) -> str:
    if not YCTL.exists(): return "yabridge not installed"
    import time
    hit = _status_cache.get(str(p.path))
    if hit and not fresh and time.monotonic() - hit[0] < STATUS_TTL: return hit[1]
    fp = _status_fingerprint()
    out = None if fresh else _status_from_disk(p, fp)
    if out is None:
        out = subprocess.run([str(YCTL), "status"], capture_output=True, text=True, env=_yctl_env(p), timeout=120).stdout
        _status_to_disk(p, fp, out)
    _status_cache[str(p.path)] = (time.monotonic(), out)
    return out

def forget_status(p: Prefix | None = None):
    if p is None: _status_cache.clear()
    else: _status_cache.pop(str(p.path), None)
    try: (paths.CACHE / STATUS_DISK).unlink(missing_ok=True)
    except OSError: pass

# --- which wine runs the plugin host ---------------------------------------------------------------
# yabridge starts its Windows-side plugin host through yabridge-host.exe, a
# winegcc launcher script that runs `$WINELOADER` or else the `wine` on PATH.
# By then libyabridge has set WINEPREFIX to the prefix it detected from the
# plugin's location. The app installs that script, so it teaches it one thing
# more: a prefix that records its wine in <prefix>/wineloader is run with that
# wine (Prefix.declare_wine writes the record). Any other prefix, and an
# explicit WINELOADER, behave exactly as upstream. Nothing goes on PATH and
# nothing is set in the session, so this holds for every DAW however it is
# started, and a wine the user already has (Proton, a distro package, their own
# ~/.local/bin/wine) is never touched.
HOST_LAUNCHERS = ("yabridge-host.exe", "yabridge-host-32.exe")
LAUNCHER_MARK = "# wineloader: a prefix that records its wine in <prefix>/wineloader is run with that wine"
# nilinux patches the same launcher with the same block; either mark means "done"
KNOWN_MARKS = (LAUNCHER_MARK, "# nilinux: a prefix that records its wine in <prefix>/wineloader is run with that wine")
_UPSTREAM_LOADER = 'if [ ! -x "$WINELOADER" ]; then WINELOADER="wine"; fi\n'
_OUR_LOADER = f'''{LAUNCHER_MARK}
if [ ! -x "$WINELOADER" ] && [ -n "$WINEPREFIX" ] && [ -r "$WINEPREFIX/{Prefix.WINELOADER_FILE}" ]; then
    IFS= read -r WINELOADER < "$WINEPREFIX/{Prefix.WINELOADER_FILE}"
    [ -x "$WINELOADER" ] && export WINEFSYNC=1    # the sync mode of every other client of this prefix's wineserver
fi
{_UPSTREAM_LOADER}'''

# Inside a Flatpak DAW there is no Wine to run: the helper asks vstenv's service for this plugin's
# host and stands in for it (flatpakdaws.py, dawbridge.py). First in the script: nothing below it
# makes sense in there. Not in vstenv's own sandbox, where yabridgectl tries the launcher out.
SANDBOX_BEGIN = "# vstenv: inside a Flatpak DAW, ask vstenv's service for the plugin host"
SANDBOX_END = "# vstenv: end of the Flatpak part"
_OUR_SANDBOX = f'''{SANDBOX_BEGIN}
if [ -e /.flatpak-info ] && [ "$FLATPAK_ID" != {APP_ID} ] && [ -n "$XDG_RUNTIME_DIR" ] && [ -d "$XDG_RUNTIME_DIR/vstenv" ]; then
    case "$0" in */*) _vstenv_helper="${{0%/*}}/vstenv-daw-helper";; *) _vstenv_helper=vstenv-daw-helper;; esac
    exec "$_vstenv_helper" "${{0##*/}}" "$@"
fi
{SANDBOX_END}
'''

def _with_sandbox_part(txt: str) -> str:
    a, b = txt.find(SANDBOX_BEGIN), txt.find(SANDBOX_END)
    if 0 <= a < b: return txt[:a] + _OUR_SANDBOX + txt[b + len(SANDBOX_END) + 1:]
    first, nl, rest = txt.partition("\n")
    return first + nl + _OUR_SANDBOX + rest if first.startswith("#!") else txt

# Wine prints its crash report ("Unhandled exception ... at address ...") on the
# plugin host's stderr, which yabridge relays to the DAW's stderr, i.e. usually
# nowhere the user can see. The launcher sends the host's stdout and stderr to
# the app's log directory (bounded), so a plugin crash always leaves a trace.
#
# Both go to the file itself, not through a pipe: Node.js inside a plugin
# cannot open a pipe Wine was handed from Linux as its stdout or stderr
# ("EINVAL: invalid argument, uv_pipe_open"), so the script that draws UJAM's
# plugins (VG Carbon, Finisher Micro: #50) died at its first console.log and the
# window stayed black. Until v0.1.248 stderr went through a fifo and tee, which
# also handed it on to the DAW; a file is what Node opens without complaint.
LAUNCHER_LOG_MARK = "# vstenv: keep a copy of the plugin host's stderr (Wine's crash report goes there)"
_UPSTREAM_EXEC = 'exec "$WINELOADER" "$apppath" "$@"\n'
_OUR_LOG = f'''{LAUNCHER_LOG_MARK}
_vstenv_logdir="${{XDG_DATA_HOME:-$HOME/.local/share}}/vstenv/logs"
if [ -n "$HOME" ] && mkdir -p "$_vstenv_logdir" 2>/dev/null && [ -w "$_vstenv_logdir" ]; then
    _vstenv_log="$_vstenv_logdir/plugin-host.log"
    if [ -f "$_vstenv_log" ] && [ "$(wc -c 2>/dev/null < "$_vstenv_log" || echo 0)" -gt 4000000 ]; then mv -f "$_vstenv_log" "$_vstenv_log.1"; fi
    if printf '\\n== %s pid %s: %s\\n' "$(date '+%F %T')" "$$" "$*" >> "$_vstenv_log" 2>/dev/null; then
        # A regular file, not a pipe (Node.js in a plugin cannot open a pipe: see yabridge.py)
        exec >> "$_vstenv_log" 2>&1
        # yabridge's last argument is the pid of the program that asked for the plugin
        _vstenv_by=
        for _vstenv_by in "$@"; do :; done
        [ -n "$VSTENV_DAW" ] && echo "opened by: $VSTENV_DAW (Flatpak)"
        case "$_vstenv_by" in ''|0|*[!0-9]*) ;; *) [ -r "/proc/$_vstenv_by/comm" ] && echo "opened by: $(cat "/proc/$_vstenv_by/comm" 2>/dev/null)";; esac
    fi
fi
{_UPSTREAM_EXEC}'''

# Per-plugin DLL overrides: vendors name plugins (by a path substring) whose host
# must run with specific WINEDLLOVERRIDES (Steinberg: Wine's Direct3D instead of
# DXVK). The launcher reads this file at every host start and matches the plugin
# path on its command line, so it does not reach a yabridge *group* host
# (yabridge-host.exe group <name> <socket>): plugins in a group keep the default.
PLUGIN_OVERRIDES_FILE = paths.DATA / "plugin-dll-overrides"
LAUNCHER_OVERRIDES_MARK = "# vstenv: DLL overrides some plugins need in their host (plugin-dll-overrides: <path substring>|<WINEDLLOVERRIDES>)"
_OUR_OVERRIDES = f'''{LAUNCHER_OVERRIDES_MARK}
_vstenv_ovr="${{XDG_DATA_HOME:-$HOME/.local/share}}/vstenv/plugin-dll-overrides"
if [ -n "$HOME" ] && [ -r "$_vstenv_ovr" ]; then
    while IFS='|' read -r _vstenv_pat _vstenv_val; do
        case "$_vstenv_pat" in ''|'#'*) continue;; esac
        case "$*" in *"$_vstenv_pat"*)
            if [ -n "$WINEDLLOVERRIDES" ]; then WINEDLLOVERRIDES="$WINEDLLOVERRIDES;$_vstenv_val"; else WINEDLLOVERRIDES="$_vstenv_val"; fi
            export WINEDLLOVERRIDES;;
        esac
    done < "$_vstenv_ovr"
fi
'''

# The same match for environment variables: one plugin's host can need a variable
# no other plugin should get (WINE_HIDE_WINE_VERSION, which PACE/iLok plugins must
# not have). One `<plugin path substring>|NAME=VALUE` per line.
PLUGIN_ENV_FILE = paths.DATA / "plugin-host-env"
HIDE_WINE_VERSION = "WINE_HIDE_WINE_VERSION=1"
# Only the computer's own network cards are listed to the process (patches/wine: iphlpapi-physical-adapters)
PHYSICAL_ADAPTERS = "WINE_PHYSICAL_ADAPTERS=1"
LAUNCHER_ENV_MARK = "# vstenv: variables some plugins need in their host (plugin-host-env: <path substring>|NAME=VALUE)"
_OUR_ENV = f'''{LAUNCHER_ENV_MARK}
_vstenv_env="${{XDG_DATA_HOME:-$HOME/.local/share}}/vstenv/plugin-host-env"
if [ -n "$HOME" ] && [ -r "$_vstenv_env" ]; then
    while IFS='|' read -r _vstenv_pat _vstenv_val; do
        case "$_vstenv_pat" in ''|'#'*) continue;; esac
        case "$*" in *"$_vstenv_pat"*) export "$_vstenv_val";; esac
    done < "$_vstenv_env"
fi
'''

# Wine prints a "fixme" for every unimplemented detail it meets, and a plugin
# GUI meets the same ones sixty times a second: the DAW's output and the host
# log drown in them. Unless the DAW set WINEDEBUG itself, the host runs with the
# fixme class off; err (and Wine's crash report) still print.
LAUNCHER_QUIET_MARK = "# vstenv: no per-frame fixme chatter from the host (set WINEDEBUG yourself to see it)"
_OUR_QUIET = f'''{LAUNCHER_QUIET_MARK}
if [ -z "${{WINEDEBUG+x}}" ]; then WINEDEBUG=fixme-all; export WINEDEBUG; fi
if [ -z "${{DXVK_CONFIG+x}}" ]; then DXVK_CONFIG="dxgi.enableDummyCompositionSwapchain = True; d3d11.enableContextLock = True"; export DXVK_CONFIG; fi
if [ -z "${{WINE_HIDE_TIMER_RESOLUTION+x}}" ]; then WINE_HIDE_TIMER_RESOLUTION=1; export WINE_HIDE_TIMER_RESOLUTION; fi
'''

# After the program that loaded the plugin closes, ask once whether the plugins it used worked
# (afterdaw.py). The launcher only starts the app's watcher script, detached, with the pid of that
# program (yabridge's last argument); the script keeps one watcher per program and does the rest.
LAUNCHER_AFTER_MARK = "# vstenv: after the program that loaded plugins closes, ask whether they worked (after-daw.sh)"
_OUR_AFTER = f'''{LAUNCHER_AFTER_MARK}
_vstenv_after="${{XDG_DATA_HOME:-$HOME/.local/share}}/vstenv/after-daw.sh"
if [ -n "$HOME" ] && [ -r "$_vstenv_after" ]; then
    _vstenv_daw=
    for _vstenv_daw in "$@"; do :; done
    case "$_vstenv_daw" in ''|0|*[!0-9]*) ;; *)        # 0: a Flatpak DAW, whose pid means nothing out here
        if command -v setsid >/dev/null 2>&1; then (setsid sh "$_vstenv_after" "$_vstenv_daw" </dev/null >/dev/null 2>&1 &)
        else (sh "$_vstenv_after" "$_vstenv_daw" </dev/null >/dev/null 2>&1 &); fi;;
    esac
fi
'''

# A host started with no display at all gets the desktop's. Wine then has no window driver:
# Kontakt crashed in a DAW's scanner process ("PlugInScanner", CachyOS KDE, 2026-12-23), and
# the wineserver it started had no desktop process ("The explorer process failed to start"),
# so the plugins loaded after it, in the DAW itself, started in that broken session. The
# desktop's own values are in the systemd user environment, as for the app (host.display_env).
LAUNCHER_DISPLAY_MARK = "# vstenv: a host started with no display (a DAW's plugin scanner) gets the desktop's"
_OUR_DISPLAY = f'''{LAUNCHER_DISPLAY_MARK}
if [ -z "$DISPLAY" ] && [ -z "$WAYLAND_DISPLAY" ] && command -v systemctl >/dev/null 2>&1; then
    _vstenv_senv=$(systemctl --user show-environment 2>/dev/null)
    _vstenv_x=$(printf '%s\\n' "$_vstenv_senv" | sed -n 's/^DISPLAY=//p' | head -n 1)
    _vstenv_w=$(printf '%s\\n' "$_vstenv_senv" | sed -n 's/^WAYLAND_DISPLAY=//p' | head -n 1)
    _vstenv_a=$(printf '%s\\n' "$_vstenv_senv" | sed -n 's/^XAUTHORITY=//p' | head -n 1)
    if [ -n "$_vstenv_x" ]; then DISPLAY=$_vstenv_x; export DISPLAY; fi
    if [ -n "$_vstenv_w" ]; then WAYLAND_DISPLAY=$_vstenv_w; export WAYLAND_DISPLAY; fi
    if [ -n "$_vstenv_a" ] && [ -z "$XAUTHORITY" ]; then XAUTHORITY=$_vstenv_a; export XAUTHORITY; fi
    # only into the log: yabridge reads `yabridge-host.exe --version` from the host's output
    if [ -n "$_vstenv_log" ] && [ -n "$_vstenv_x$_vstenv_w" ]; then echo "no display from the program that asked: the desktop's (DISPLAY=${{DISPLAY:-none}} WAYLAND_DISPLAY=${{WAYLAND_DISPLAY:-none}})"; fi
fi
'''

# Plugins as large as the desktop shows everything else, checked before each host starts (scaling.py).
# After the display block: xrdb needs one. Not for `yabridge-host.exe --version` (one argument).
LAUNCHER_SCALE_MARK = "# vstenv: the plugin's size follows the desktop's scale (scaling.sh)"
_OUR_SCALE = f'''{LAUNCHER_SCALE_MARK}
_vstenv_scale="${{XDG_DATA_HOME:-$HOME/.local/share}}/vstenv/scaling.sh"
if [ -n "$HOME" ] && [ -n "$WINEPREFIX" ] && [ -x "$_vstenv_scale" ] && [ "$#" -ge 2 ]; then
    _vstenv_said=$(WINELOADER="$WINELOADER" "$_vstenv_scale" 2>/dev/null)
    if [ -n "$_vstenv_log" ] && [ -n "$_vstenv_said" ]; then echo "$_vstenv_said"; fi
fi
'''

def write_plugin_overrides(entries: list[tuple[str, str]]) -> Path:
    """Write the per-plugin overrides file the launcher reads (one `pattern|value` per line)."""
    PLUGIN_OVERRIDES_FILE.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# written by vstenv: <plugin path substring>|<WINEDLLOVERRIDES for its yabridge host>"]
    lines += [f"{pat}|{val}" for pat, val in entries if "|" not in pat and pat]
    paths.write_atomic(PLUGIN_OVERRIDES_FILE, "\n".join(lines) + "\n")
    return PLUGIN_OVERRIDES_FILE

def write_plugin_env(entries: list[tuple[str, str]]) -> Path:
    """Write the per-plugin variables file the launcher reads (one `pattern|NAME=VALUE` per line)."""
    PLUGIN_ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# written by vstenv: <plugin path substring>|NAME=VALUE for its yabridge host"]
    lines += [f"{pat}|{val}" for pat, val in entries if "|" not in pat and pat]
    paths.write_atomic(PLUGIN_ENV_FILE, "\n".join(lines) + "\n")
    return PLUGIN_ENV_FILE

# yabridge's own per-plugin options live in a yabridge.toml beside the bridged
# plugins (it looks in the plugin's directory and its parents; a section name is
# a glob over the path relative to the file, and the FIRST matching section
# wins). vstenv writes only its own marked block, at the end, so a section the
# person wrote for the same plugin still takes precedence.
CONFIG_BEGIN = "# >>> vstenv: per-plugin options from Troubleshoot (rewritten on every pass; edit outside this block)"
CONFIG_END = "# <<< vstenv"
_CONFIG_ROOTS = {".dll": (".vst/yabridge", ".so"), ".vst3": (".vst3/yabridge", ".vst3"), ".clap": (".clap/yabridge", ".clap")}

def _glob_literal(name: str) -> str:
    """A section name that matches exactly this path (glob specials bracketed)."""
    return "".join(f"[{c}]" if c in "*?[]" else c for c in name)

def config_sections(names_options: dict[str, dict[str, bool]]) -> dict[Path, list[str]]:
    """{yabridge.toml path: its block's lines} for `yabridgectl status` plugin
    names (relative to their plugin dir) -> {option: value}."""
    out: dict[Path, list[str]] = {}
    for name, opts in sorted(names_options.items()):
        sfx = Path(name).suffix.lower()
        if sfx not in _CONFIG_ROOTS or not opts: continue
        root, linux_sfx = _CONFIG_ROOTS[sfx]
        rel = name[: -len(sfx)] + linux_sfx
        key = _glob_literal(rel).replace("\\", "\\\\").replace('"', '\\"')
        lines = out.setdefault(Path.home() / root / "yabridge.toml", [])
        lines += [f'["{key}"]'] + [f"{k} = {'true' if v else 'false'}" for k, v in sorted(opts.items())] + [""]
    return out

def _replace_block(text: str, block: list[str]) -> str:
    lines = text.splitlines()
    if CONFIG_BEGIN in lines:
        i = lines.index(CONFIG_BEGIN)
        j = lines.index(CONFIG_END, i) + 1 if CONFIG_END in lines[i:] else len(lines)
        lines = lines[:i] + lines[j:]
    while lines and not lines[-1].strip(): lines.pop()
    if block:
        if lines: lines.append("")
        lines += [CONFIG_BEGIN, *block, CONFIG_END]
    return "\n".join(lines) + "\n" if lines else ""

def write_config(names_options: dict[str, dict[str, bool]]) -> list[Path]:
    """Write vstenv's block into each yabridge.toml (VST2, VST3, CLAP roots);
    a file left with nothing else in it is removed."""
    wanted = config_sections(names_options)
    changed = []
    for root, _ in _CONFIG_ROOTS.values():
        f = Path.home() / root / "yabridge.toml"
        old = f.read_text() if f.exists() else ""
        new = _replace_block(old, wanted.get(f, []))
        if new == old: continue
        if new: f.parent.mkdir(parents=True, exist_ok=True); f.write_text(new)
        else: f.unlink(missing_ok=True)
        changed.append(f)
    return changed

# A distribution's yabridge package (Arch's, for one) installs its own
# libyabridge-*.so and yabridge-host.exe under /usr. yabridge's plugin side
# finds whichever it meets first, and the packaged host runs the
# distribution's wine instead of ours (reported on CachyOS: REAPER loaded
# TONEX with the system Wine until the package was removed).
_SYSTEM_YABRIDGE_GLOBS = ("/usr/lib/libyabridge*.so", "/usr/lib64/libyabridge*.so",
                          "/usr/lib/x86_64-linux-gnu/libyabridge*.so", "/usr/local/lib/libyabridge*.so",
                          "/usr/bin/yabridge-host.exe", "/usr/local/bin/yabridge-host.exe")

def system_installs() -> list[str]:
    """Files of a yabridge installed system-wide (on the host), outside the app's copy."""
    from . import host
    out = host.sh("for f in " + " ".join(_SYSTEM_YABRIDGE_GLOBS) + '; do [ -e "$f" ] && echo "$f"; done', timeout=20)
    return [l for l in out.splitlines() if l.strip()]

def host_launchers() -> list[Path]:
    return [YAB_DIR / n for n in HOST_LAUNCHERS if (YAB_DIR / n).exists()]

# After a plugin's load did not finish, its next start is traced once, and a load that takes too long
# is looked at while it waits (diag.py): the two blocks come after the quiet block, whose WINEDEBUG
# the trace replaces, and after the log block, whose file the watcher reads.
from .diag import LAUNCHER_TRACE_MARK, LAUNCHER_TRACE as _OUR_TRACE, LAUNCHER_WATCH_MARK, LAUNCHER_WATCH as _OUR_WATCH

_BLOCKS = ((LAUNCHER_LOG_MARK, _OUR_LOG[:-len(_UPSTREAM_EXEC)]), (LAUNCHER_OVERRIDES_MARK, _OUR_OVERRIDES), (LAUNCHER_ENV_MARK, _OUR_ENV),
           (LAUNCHER_QUIET_MARK, _OUR_QUIET), (LAUNCHER_AFTER_MARK, _OUR_AFTER), (LAUNCHER_TRACE_MARK, _OUR_TRACE), (LAUNCHER_WATCH_MARK, _OUR_WATCH),
           (LAUNCHER_DISPLAY_MARK, _OUR_DISPLAY), (LAUNCHER_SCALE_MARK, _OUR_SCALE))

def _refresh_blocks(txt: str) -> str:
    """Replace a block an older app version wrote with the current text. A block
    runs from its mark to the next block's mark or the exec line."""
    for mark, body in _BLOCKS:
        start = txt.find(mark)
        if start < 0: continue
        ends = [i for i in (txt.find(m, start + len(mark)) for m, _ in _BLOCKS) if i > start] + [txt.find(_UPSTREAM_EXEC, start)]
        end = min(i for i in ends if i > start) if any(i > start for i in ends) else -1
        if end < 0: continue
        if txt[start:end] != body: txt = txt[:start] + body + txt[end:]
    return txt

def patch_host_launcher(script: Path) -> str:
    """'patched' | 'already' | 'unrecognised'. Same-directory atomic replace, mode kept.
    Two edits: the wineloader record (essential) and the stderr copy (added to a
    launcher that only has the first, when its exec line is the upstream one)."""
    txt = script.read_text(errors="replace"); orig = txt
    if not any(m in txt for m in KNOWN_MARKS):
        if txt.count(_UPSTREAM_LOADER) != 1: return "unrecognised"
        txt = txt.replace(_UPSTREAM_LOADER, _OUR_LOADER, 1)
    if LAUNCHER_LOG_MARK not in txt and txt.count(_UPSTREAM_EXEC) == 1:
        txt = txt.replace(_UPSTREAM_EXEC, _OUR_LOG, 1)
    if LAUNCHER_OVERRIDES_MARK not in txt and txt.count(_UPSTREAM_EXEC) == 1:
        txt = txt.replace(_UPSTREAM_EXEC, _OUR_OVERRIDES + _UPSTREAM_EXEC, 1)
    if LAUNCHER_ENV_MARK not in txt and txt.count(_UPSTREAM_EXEC) == 1:
        txt = txt.replace(_UPSTREAM_EXEC, _OUR_ENV + _UPSTREAM_EXEC, 1)
    if LAUNCHER_QUIET_MARK not in txt and txt.count(_UPSTREAM_EXEC) == 1:
        txt = txt.replace(_UPSTREAM_EXEC, _OUR_QUIET + _UPSTREAM_EXEC, 1)
    if LAUNCHER_AFTER_MARK not in txt and txt.count(_UPSTREAM_EXEC) == 1:
        txt = txt.replace(_UPSTREAM_EXEC, _OUR_AFTER + _UPSTREAM_EXEC, 1)
    if LAUNCHER_TRACE_MARK not in txt and txt.count(_UPSTREAM_EXEC) == 1:
        txt = txt.replace(_UPSTREAM_EXEC, _OUR_TRACE + _UPSTREAM_EXEC, 1)
    if LAUNCHER_WATCH_MARK not in txt and txt.count(_UPSTREAM_EXEC) == 1:
        txt = txt.replace(_UPSTREAM_EXEC, _OUR_WATCH + _UPSTREAM_EXEC, 1)
    if LAUNCHER_DISPLAY_MARK not in txt and txt.count(_UPSTREAM_EXEC) == 1:
        txt = txt.replace(_UPSTREAM_EXEC, _OUR_DISPLAY + _UPSTREAM_EXEC, 1)
    if LAUNCHER_SCALE_MARK not in txt and txt.count(_UPSTREAM_EXEC) == 1:
        txt = txt.replace(_UPSTREAM_EXEC, _OUR_SCALE + _UPSTREAM_EXEC, 1)
    txt = _with_sandbox_part(_refresh_blocks(txt))
    if txt == orig: return "already"
    tmp = script.with_name(f".{script.name}.new")
    tmp.write_text(txt); tmp.chmod(script.stat().st_mode)
    tmp.replace(script)
    return "patched"

def ensure_host_launchers(reporter=None) -> bool:
    """Patch every installed host launcher. True when all of them honour the record."""
    r = null_reporter(reporter)
    r.step("Plugin hosts run each prefix with the wine it records")
    ls = host_launchers()
    if not ls: r.fail(f"no yabridge-host.exe in {YAB_DIR}"); return False
    res = {l.name: patch_host_launcher(l) for l in ls}
    try:
        from . import afterdaw
        afterdaw.write_script(r)                # what the launcher's after-daw block starts
    except Exception as e: r.log(f"after-daw question: {e}")
    try:
        from . import flatpakdaws
        flatpakdaws.install_helper(r)           # what the launcher's Flatpak block starts
    except Exception as e: r.log(f"Flatpak DAW helper: {e}")
    try:
        from . import diag
        diag.write_watch_script(r)              # what the launcher's load-watch block starts
    except Exception as e: r.log(f"plugin load watcher: {e}")
    try:
        from . import scaling
        scaling.write_script(r)                 # what the launcher's size block starts
    except Exception as e: r.log(f"plugin size: {e}")
    bad = [n for n, st in res.items() if st == "unrecognised"]
    if bad: r.fail(f"{', '.join(bad)}: not the winegcc launcher this app knows -- plugins would run with the host's wine"); return False
    (r.ok if "patched" in res.values() else r.skip)(", ".join(f"{n} {st}" for n, st in res.items()))
    return True

def plugin_wine_status(p: Prefix) -> tuple[str, str]:
    """('active' | 'missing', detail). active: a DAW's plugin host runs this prefix
    with this wine (the prefix records it and the launcher honours the record).
    missing: it would use the host's wine, whose prefix update rewrites the
    app's prefix with another Wine's DLLs."""
    try: rec = p.wineloader_file.read_text(errors="replace").strip()
    except OSError: rec = ""
    if rec != str(p.build.wine): return "missing", f"{p.wineloader_file} does not record this wine"
    ls = host_launchers()
    if not ls: return "missing", "yabridge is not installed"
    plain = [l.name for l in ls if not any(m in l.read_text(errors="replace") for m in KNOWN_MARKS)]
    if plain: return "missing", f"{', '.join(plain)} would run plugins with the host's wine (an upstream yabridge installed over ours?)"
    logged = all(LAUNCHER_LOG_MARK in l.read_text(errors="replace") and LAUNCHER_OVERRIDES_MARK in l.read_text(errors="replace") for l in ls)
    return "active", (f"yabridge's host launcher reads {p.wineloader_file.name} and runs {p.build.root.name}; other prefixes keep their own wine"
                      + ("; plugin crashes are logged to logs/plugin-host.log" if logged else "; (no plugin-host.log copy: launcher predates it, run setup)"))

# nilinux, this app's predecessor, made DAWs use its Wine by putting a `wine`
# shim first on PATH and a WINELOADER in environment.d. That reached every Wine
# process on the machine, so plugins in the user's other prefixes ran with the
# wrong Wine and broke. vstenv scopes its Wine to its own prefix through the
# launcher record instead; a leftover shim would still redirect everything.
NILINUX_SHIM_MARK = "# nilinux:"
def nilinux_leftovers() -> list[Path]:
    out = []
    shim = Path.home() / ".local/bin/wine"
    try:
        if shim.is_file() and NILINUX_SHIM_MARK in shim.read_text(errors="replace")[:400]: out.append(shim)
    except OSError: pass
    conf = Path.home() / ".config/environment.d/50-nilinux.conf"
    if conf.exists(): out.append(conf)
    return out

def remove_nilinux_leftovers(reporter=None) -> list[Path]:
    r = null_reporter(reporter)
    left = nilinux_leftovers()
    if not left: return []
    r.step("Removing nilinux's machine-wide Wine redirection")
    gone = []
    for f in left:
        try: f.unlink(); gone.append(f)
        except OSError as e: r.log(f"{f}: {e}")
    (r.ok if len(gone) == len(left) else r.fail)(", ".join(str(f) for f in gone) + (" (log out and in for environment.d to forget it)" if any(f.name.endswith(".conf") for f in gone) else ""))
    return gone

def plugins_in_use(p: Prefix) -> list[str]:
    """Names of the prefix's plugins a DAW has loaded right now (their yabridge
    hosts are running). Installers and updaters refuse to touch files a running
    host has mapped: Arturia's "Cannot start installation. Files are in use.",
    Inno Setup's "access denied", InstallAware's silent failure."""
    names = []
    for _, cmd in p.processes("yabridge-host"):
        m = re.search(r"\b(?:VST2|VST3|CLAP)\s+(.+?\.(?:vst3|dll|clap))(?=\s+/|\s*$)", cmd, re.I)
        if m:
            name = Path(m.group(1)).name
            if name not in names: names.append(name)
    return names

def broken_bundles() -> list[Path]:
    """yabridge VST3 bundles whose Windows plugin link no longer resolves (the
    plugin was uninstalled, or an update removed it and did not finish)."""
    out = []
    root = Path.home() / ".vst3/yabridge"
    if not root.is_dir(): return out
    for bundle in sorted(root.glob("*.vst3")):
        win = bundle / "Contents/x86_64-win"
        links = list(win.iterdir()) if win.is_dir() else []
        if links and any(l.is_symlink() and not l.exists() for l in links): out.append(bundle)
    return out

def bridged(p: Prefix) -> list[dict]:
    """Parsed `yabridgectl status`, limited to plugin dirs inside this prefix
    (yabridge's config is global and may list other prefixes), deduplicated by plugin name."""
    out, seen, cur_in_prefix = [], set(), False
    root = str(p.drive_c.resolve())
    for line in status(p).splitlines():
        if not line.startswith(" ") and line.rstrip().endswith("/"):
            cur_in_prefix = str(Path(line.strip()).resolve()).startswith(root); continue
        if cur_in_prefix and "::" in line:
            name, info = (x.strip() for x in line.split("::", 1))
            if name in seen: continue
            seen.add(name); out.append({"name": name, "info": info})
    return out
