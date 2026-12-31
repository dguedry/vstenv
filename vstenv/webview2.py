"""The Microsoft WebView2 runtime, for apps whose window is an embedded Edge.

Some vendor apps host their UI in Microsoft's WebView2 control (Orchestral
Tools' SINE Player; Audio Modeling's Software Center, a Rust/wry app). Without a
WebView2 runtime present they do not just fail gracefully: they crash at startup
in ole32 on the "Could not find the WebView2 Runtime" path. Installing the
Evergreen runtime into the prefix stops that crash, so the app launches and
opens its window.

Honesty note: this fixes the *crash*, not everything. WebView2 content still
renders poorly or blank under Wine and its text fields do not take keyboard
input (see docs/how-it-works.md, "WebView2 apps"). So this is a
best-effort improvement, launch instead of crash, not full support. It is
installed on demand (a ~150 MB download), only when a WebView2 app or
plugin is in the prefix, not for everyone.
"""
from __future__ import annotations

import json
import os

from pathlib import Path

from . import paths
from .download import fetch
from .progress import null_reporter
from . import wine
from .wine import Prefix

# The Evergreen *standalone* installer: the full runtime in one checksummed file,
# so nothing is downloaded from inside Wine (the tiny bootstrapper fetches the
# payload through Wine's networking, which is the fragile part). This is the same
# pinned artifact Bottles' "webview2" dependency installs -- the configuration the
# "works with the Soda runner" reports are based on.
URL = ("https://msedge.sf.dl.delivery.mp.microsoft.com/filestreamingservice/files/"
       "79f5276c-391e-481d-9e0f-50d730ae66a9/MicrosoftEdgeWebView2RuntimeInstallerX64.exe")
SHA256 = "91d82975e73cf4c0b1315679282c9f67e6cdbfeefc0ac6eaf2e68e5be71e982e"
VERSION = "146.0.3856.62"      # what that installer puts in; raise it together with URL and SHA256
# The runtime registers itself here (the GUID is Microsoft's WebView2 client id).
CLIENT_KEY = r"HKLM\Software\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

def version(p: Prefix) -> str:
    """The registered runtime's version, "" when there is none."""
    try:
        return p.reg_query(CLIENT_KEY).get("pv") or ""
    except Exception:
        return ""

def installed(p: Prefix) -> bool:
    """True if a WebView2 runtime is registered in the prefix."""
    return bool(version(p))

def outdated(p: Prefix) -> bool:
    """A runtime older than ours is registered. Vendor installers bring their own
    (96.0.1054.29, from 2021, on two reporters' computers), and under Wine nothing
    updates it afterwards. A newer one is left alone."""
    num = lambda v: tuple(int(x) for x in v.split("."))
    try: return num(version(p)) < num(VERSION)
    except ValueError: return False      # none, or not a plain version number

# The WebView2 runtime installs itself under here; its own folders are not "apps".
_RUNTIME_DIRS = ("Microsoft/EdgeWebView", "Microsoft/EdgeCore", "Microsoft/EdgeUpdate")

def apps_present(p: Prefix) -> list[str]:
    """Top-level installed programs (not the runtime itself) whose main exe hosts a
    WebView2 control. Matched by the exe named like the program dir carrying the
    marker, or a bundled BrowserRuntime, so we do not flag every dir that merely
    mentions the string."""
    out = []
    for base in ("Program Files", "Program Files (x86)"):
        root = p.drive_c / base
        if not root.is_dir(): continue
        for d in root.iterdir():                       # vendor dirs, one level down
            if not d.is_dir(): continue
            rel = str(d.relative_to(p.drive_c)).replace("\\", "/")
            if any(part in rel for part in _RUNTIME_DIRS): continue
            for sub in [d, *[x for x in d.rglob("*") if x.is_dir() and len(x.relative_to(d).parts) <= 2]]:
                if any(r in str(sub) for r in _RUNTIME_DIRS): continue
                if (sub / "BrowserRuntime/msedgewebview2.exe").exists():
                    out.append(sub.name); break
                # an exe in this dir that hosts WebView2 (its name need not match the dir)
                if any(_exe_uses_webview2(exe) for exe in sub.glob("*.exe")):
                    out.append(sub.name); break
    _save_cache()
    return sorted(set(out))

# Marker-scan cache: reading every vendor exe and VST3 module costs hundreds of
# MB of disk per setup pass; a (size, mtime) entry per file makes the rescans a
# stat() each. Same pattern as the DirectComposition import scan's cache.
_SCAN_CACHE = paths.DATA / "webview2-scan.json"
_cache: dict | None = None

def _load_cache() -> dict:
    global _cache
    if _cache is None:
        try:
            import json; _cache = json.loads(_SCAN_CACHE.read_text())
        except Exception:
            _cache = {}
    return _cache

def _save_cache():
    if _cache is None: return
    try:
        import json
        _SCAN_CACHE.parent.mkdir(parents=True, exist_ok=True)
        _SCAN_CACHE.write_text(json.dumps(_cache))
    except OSError: pass

# What marks a WebView2 host. Tauri 2 builds (wry with webview2-com 0.38, e.g.
# the Mercurial Tones Hub) load the runtime without WebView2Loader and carry
# "CoreWebView2" only in UTF-16, so the crate's own name is the plain marker.
_MARKERS = (b"CoreWebView2", b"msedgewebview2", b"WebView2Loader")
_TAURI2_MARKERS = ("CoreWebView2".encode("utf-16-le"), b"webview2-com")
# Bumped when the markers change, so a cached "no" from older markers is re-read.
_MARKERS_VERSION = 2

NOT_A_HOST, HOST, TAURI2_HOST = 0, 1, 2

def _scan(exe: Path) -> int:
    """NOT_A_HOST, HOST, or TAURI2_HOST: a host only the Tauri 2 markers find."""
    try: st = exe.stat()
    except OSError: return NOT_A_HOST
    c = _load_cache(); key = str(exe)
    hit = c.get(key)
    if (hit and hit[0] == st.st_size and hit[1] == st.st_mtime
            and (hit[2] or (len(hit) > 3 and hit[3] == _MARKERS_VERSION))):
        return int(hit[2])             # True from an older cache is HOST
    try: b = exe.read_bytes()
    except OSError: return NOT_A_HOST
    kind = (HOST if any(m in b for m in _MARKERS)
            else TAURI2_HOST if any(m in b for m in _TAURI2_MARKERS) else NOT_A_HOST)
    c[key] = [st.st_size, st.st_mtime, kind, _MARKERS_VERSION]
    return kind

def _exe_uses_webview2(exe: Path) -> bool:
    return _scan(exe) != NOT_A_HOST

# Universal Audio's native plugins draw their whole window with WebView2 ("a
# necessary component", their help says) and without the runtime show "Windows
# Runtime Update Required" instead. Known by name: the .vst3 is a small loader,
# the code is in a .lunacomponent folder elsewhere, and it is iLok-wrapped, so
# the markers cannot be relied on.
_UA_COMPONENTS = "Program Files/Common Files/Universal Audio/Plug-Ins"
_UA_PREFIX = "uaudio_"

def plugins_present(p: Prefix) -> list[str]:
    """Installed plugins that show WebView2 pages. They run in yabridge's host,
    so they need the runtime as much as a program does."""
    from . import yabridge
    out = set()
    try: out.update(d.stem for d in (p.drive_c / _UA_COMPONENTS).glob("*.lunacomponent"))
    except OSError: pass
    for rel in yabridge.STANDARD_DIRS:
        for dirpath, _dirs, files in os.walk(p.drive_c / rel):
            for name in files:
                f = Path(dirpath) / name
                if f.suffix.lower() not in (".vst3", ".dll", ".clap"): continue
                if f.name.lower().startswith(_UA_PREFIX) or _exe_uses_webview2(f): out.add(f.stem)
    _save_cache()
    return sorted(out)

# Chromium presents WebView2 content through DirectComposition and repaints only
# each frame's damaged region, trusting the swapchain to preserve the rest;
# neither assumption holds under Wine with DXVK, so half-drawn regions alternate
# and embedded video churns (the Audio Modeling catalog, SINE's tips video).
# These flags make the browser present full frames through a plain swapchain.
# They can only be delivered through WebView2's per-app policy registry key:
# the documented WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS variable is ignored
# under Wine, where every process counts as elevated.
PRESENTATION_FLAGS = "--disable-direct-composition --ui-disable-partial-swap"

# Tauri 2 hosts get only the second flag. With DirectComposition off, their page
# sits in a window of its own that Wine loses track of once the main window is
# moved: the wheel still scrolls, but every click lands somewhere else (the
# Mercurial Tones Hub's buttons stopped working). Full-frame presentation alone
# is enough to stop their scrolling jitter.
TAURI2_FLAGS = "--ui-disable-partial-swap"
_tauri2_hosts: set[str] = set()     # exe names host_exes found to be Tauri 2 hosts

# Some stacks need more than full-frame presentation: the window downloads its
# page and then never paints at all, white turning black, taking no input.
# Reported on Fedora 44 + niri (Wayland/XWayland) with an AMD RX 9070 XT, where
# the flags above alone were not enough and software GL rendered it correctly.
# It is not the default because it costs GPU rendering for everyone, and the
# same app paints fine on hardware elsewhere (NVIDIA/X11, verified).
#
# It is a setting of the prefix, switched from the app's menu or the CLI, so a
# Flatpak user who only ever clicks "Re-run setup" can turn it on. The
# environment variable is an override for one-off runs and tests.
POLICY_KEY = r"HKLM\Software\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments"
SOFTWARE_GL_FLAGS = "--use-gl=swiftshader --enable-unsafe-swiftshader --disable-gpu"
SOFTWARE_GL_ENV = "VSTENV_WEBVIEW2_SOFTWARE_GL"
SETTINGS = "vstenv-webview2.json"          # in drive_c, like the DXVK marker
SOFTWARE_GL_LABEL = "Store app windows stay blank on this computer"   # the switch under Health ▸ Repair

def _settings(p: Prefix | None) -> dict:
    if p is None: return {}
    try: return json.loads((p.drive_c / SETTINGS).read_text())
    except (OSError, ValueError): return {}

def software_gl(p: Prefix | None = None) -> bool:
    """Whether WebView2 hosts get the software-GL flags: the prefix setting, or
    VSTENV_WEBVIEW2_SOFTWARE_GL=1 for this run."""
    if (os.environ.get(SOFTWARE_GL_ENV) or "").strip().lower() in ("1", "true", "yes", "on"):
        return True
    return bool(_settings(p).get("software_gl"))

def presentation_flags(p: Prefix | None = None, exe: str | None = None) -> str:
    """The flags a WebView2 host gets (`exe`: its name, for a Tauri 2 host's
    lighter set), plus software GL when it is on."""
    if exe is not None and p is not None and not _tauri2_hosts: host_exes(p)
    base = TAURI2_FLAGS if exe in _tauri2_hosts else PRESENTATION_FLAGS
    return base + (" " + SOFTWARE_GL_FLAGS if software_gl(p) else "")

def restart_note(done: list[str]) -> str:
    """'Restart X, Y and 29 more to pick it up': every SWAM standalone and the
    yabridge hosts carry the marker too, so the full list is unreadable."""
    names = [x.rsplit(".", 1)[0] for x in done if not x.startswith("yabridge-host")]
    if not names: return ""
    shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    return f"Restart {shown} to pick it up"

def set_software_gl(p: Prefix, on: bool, reporter=None) -> list[str]:
    """Switch software GL for this prefix and rewrite every WebView2 host's
    flags to match, right away -- no setup run needed. Returns the hosts
    rewritten; a running one picks the change up when it is next started."""
    r = null_reporter(reporter)
    st = _settings(p); st["software_gl"] = bool(on)
    (p.drive_c / SETTINGS).write_text(json.dumps(st, indent=1))
    exes = host_exes(p)
    if not exes: return []
    try: have = p.reg_query(POLICY_KEY)
    except Exception: have = {}
    r.step(f"WebView2 apps: software rendering {'on' if on else 'off'}")
    done = []
    for exe in exes:
        # A host that already has DirectComposition off keeps it (a vendor
        # module set it, as Minimal's does for its Hub); only the GL part changes.
        flags = (presentation_flags(p) if "--disable-direct-composition" in (have.get(exe) or "")
                 else presentation_flags(p, exe))
        cp = p.run(["reg", "add", POLICY_KEY, "/v", exe, "/t", "REG_SZ",
                    "/d", flags, "/f"], timeout=120)
        if cp.returncode == 0: done.append(exe)
    (r.ok if len(done) == len(exes) else r.fail)(", ".join(exes))
    return done

_hosts_memo: dict[str, tuple[tuple, list[str]]] = {}

def host_exes(p: Prefix) -> list[str]:
    """host_exes, remembered until something is installed or removed under
    Program Files (programs.program_files_stamp): the walk took about a second
    and the Programs page asked on every visit."""
    from . import programs
    stamp = programs.program_files_stamp(p)
    hit = _hosts_memo.get(str(p.path))
    if hit and hit[0] == stamp: return list(hit[1])
    out = _host_exes(p)
    _hosts_memo[str(p.path)] = (stamp, out)
    return list(out)

def _host_exes(p: Prefix) -> list[str]:
    """Exe names of installed programs that host a WebView2 control -- the policy
    key's per-app value names. The exe carrying the marker, or (next to a bundled
    BrowserRuntime) every exe but the uninstaller. A PLUGIN that hosts WebView2
    (SINE Player's VST3) runs inside yabridge's host processes, so those exe
    names are included when such a plugin is in the prefix."""
    out = set()
    for base in ("Program Files", "Program Files (x86)"):
        root = p.drive_c / base
        if not root.is_dir(): continue
        for d in root.iterdir():
            if not d.is_dir(): continue
            rel = str(d.relative_to(p.drive_c)).replace("\\", "/")
            if any(part in rel for part in _RUNTIME_DIRS): continue
            for sub in [d, *[x for x in d.rglob("*") if x.is_dir() and len(x.relative_to(d).parts) <= 2]]:
                if any(r in str(sub) for r in _RUNTIME_DIRS): continue
                if sub.name == "BrowserRuntime": continue      # a bundled runtime's own exes are not hosts
                exes = [e for e in sub.glob("*.exe") if e.name.lower() != "msedgewebview2.exe"]
                for e in exes:
                    kind = _scan(e)
                    if kind: out.add(e.name)
                    if kind == TAURI2_HOST: _tauri2_hosts.add(e.name)
                if (sub / "BrowserRuntime/msedgewebview2.exe").exists():
                    out.update(e.name for e in exes if not e.name.lower().startswith("unins"))
    if plugins_present(p): out.update(("yabridge-host.exe", "yabridge-host-32.exe"))
    _save_cache()
    return sorted(out)

def apply_presentation_flags(p: Prefix, reporter=None) -> int:
    """Give every WebView2 host the presentation flags, where no per-app value
    exists yet (a vendor module that needs different flags owns its own value)."""
    r = null_reporter(reporter)
    exes = host_exes(p)
    if not exes: return 0
    try: have = p.reg_query(POLICY_KEY)
    except Exception: have = {}
    missing = [x for x in exes if x not in have]
    if not missing: return 0
    r.step("WebView2 apps: stable frame presentation")
    n = 0
    for exe in missing:
        cp = p.run(["reg", "add", POLICY_KEY, "/v", exe, "/t", "REG_SZ",
                    "/d", presentation_flags(p, exe), "/f"], timeout=120)
        if cp.returncode == 0: n += 1
    (r.ok if n == len(missing) else r.fail)(", ".join(missing))
    return n

# DXVK reads dxvk.conf from the current folder, and a WebView2 child process runs
# in its runtime's folder. The GPU process gets a Windows environment of its own,
# without the DXVK_CONFIG every program is started with (Prefix.wine_env), so
# DXVK refused the composition swap chain there: UVI Portal's page (a composition-
# hosted WebView2) lost its GPU process seven times, then the whole page ("GPU
# process isn't usable. Goodbye."), and only the app's own menu bar was left on
# black. The same options as a file beside each msedgewebview2.exe reach it.
DXVK_CONF = "dxvk.conf"
_DXVK_CONF_MARK = "# Written by VST Environment"
DXVK_CONF_TEXT = (f"{_DXVK_CONF_MARK}: the options every program gets, for WebView2's own processes.\n"
                  + "".join(f"{o}\n" for o in wine.DXVK_DEFAULTS))

def runtime_dirs(p: Prefix) -> list[Path]:
    """Folders holding a msedgewebview2.exe: each version of the installed runtime,
    and a runtime an app brings along (a BrowserRuntime folder, up to three levels
    under its Program Files folder)."""
    out = set()
    pats = ["Microsoft/EdgeWebView/Application/*/msedgewebview2.exe",
            *(("*/" * n) + "BrowserRuntime/msedgewebview2.exe" for n in (1, 2, 3))]
    for base in ("Program Files", "Program Files (x86)"):
        root = p.drive_c / base
        if not root.is_dir(): continue
        for pat in pats:
            out.update(f.parent for f in root.glob(pat) if f.is_file())
    return sorted(out)

def write_dxvk_conf(p: Prefix, reporter=None) -> int:
    """Put DXVK_CONF_TEXT beside every WebView2 runtime where it is missing or out
    of date; a dxvk.conf someone else wrote is left alone. Returns how many were written."""
    r = null_reporter(reporter)
    n = 0
    for d in runtime_dirs(p):
        f = d / DXVK_CONF
        try: cur = f.read_text(errors="replace")
        except FileNotFoundError: cur = None
        except OSError: continue
        if cur == DXVK_CONF_TEXT or (cur is not None and not cur.startswith(_DXVK_CONF_MARK)): continue
        try: paths.write_atomic(f, DXVK_CONF_TEXT); n += 1
        except OSError as e: r.log(f"could not write {f}: {e}")
    if n: r.log(f"WebView2: DXVK options written beside {n} runtime folder(s)")
    return n

def needed(p: Prefix) -> bool:
    """A WebView2 program or plugin is present but no runtime, or an outdated one, is installed."""
    return (not installed(p) or outdated(p)) and bool(apps_present(p) or plugins_present(p))

def install(p: Prefix, reporter=None, force=False) -> bool:
    """Install the WebView2 runtime into the prefix. Idempotent. Returns True if it
    is present afterwards. Prevents the ole32 startup crash of WebView2 apps; does
    not make their content render or accept keys (a Wine limitation)."""
    r = null_reporter(reporter)
    r.step("Microsoft WebView2 runtime (for embedded-Edge apps)")
    if installed(p) and not outdated(p) and not force:
        r.skip("already"); return True
    exe = fetch(URL, paths.DOWNLOADS / "MicrosoftEdgeWebView2RuntimeInstallerX64.exe",
                sha256=SHA256, reporter=r, label="WebView2 runtime (193 MB)")
    dst = p.user_dir / "MicrosoftEdgeWebView2Setup.exe"
    try:
        import shutil; dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(exe, dst)
    except Exception as e:
        r.fail(f"could not stage the installer: {str(e)[:80]}"); return False
    win = rf"C:\users\{p.user_dir.name}\MicrosoftEdgeWebView2Setup.exe"
    cp = p.run([win, "/silent", "/install"], timeout=1200)
    try: dst.unlink()
    except OSError: pass
    if not installed(p):
        r.fail(f"installer exit {cp.returncode}; runtime not registered"); return False
    if outdated(p):
        r.fail(f"installer exit {cp.returncode}; still the old version {version(p)}"); return False
    r.ok(p.reg_query(CLIENT_KEY).get("pv", "installed") + " (apps launch; WebView2 UI may still not render under Wine)")
    write_dxvk_conf(p, r)
    return True

def status(p: Prefix) -> dict:
    return {"installed": installed(p), "version": version(p), "outdated": outdated(p), "apps": apps_present(p), "plugins": plugins_present(p)}
