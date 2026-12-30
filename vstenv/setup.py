"""Setting the environment up and keeping it consistent: the core steps, then
every vendor module's own, in one idempotent pass."""
import time
from pathlib import Path
from . import paths, runtime, dxvk, yabridge, menu, urlschemes, vendors, tools, winefixes, winid, wineasio, shim, dcomp, desktopfix, webview2, programs, runtimedir, recipes, filemanager, desktoplinks, winsw, crashlog, scaling
from .progress import null_reporter
from .wine import Prefix

def _guarded(r, title, fn):
    t0 = time.monotonic()
    try: fn()
    except Exception as e:
        r.step(title); r.fail(str(e)[:100])
        # A step that timed out because a vendor daemon held its output open
        # knows which processes those were; say so instead of leaving a bare
        # "timed out" (wine.py, lingering.py).
        note = getattr(e, "vstenv_lingering", "")
        if note: r.log(note)
    finally:
        dt = time.monotonic() - t0
        if dt >= 2: r.log(f"({title}: {dt:.0f} s)")      # what a slow pass spent its time on

def _timed(r, title, fn):
    """fn() (errors pass through), saying how long it took when that was long."""
    t0 = time.monotonic()
    try: return fn()
    finally:
        dt = time.monotonic() - t0
        if dt >= 2: r.log(f"({title}: {dt:.0f} s)")

def prepare(p: Prefix, reporter=None):
    """Everything that does not need a vendor's manager: prefix, fonts, C runtime,
    patched Wine DLLs, DXVK, yabridge, then each vendor's own prerequisites. Safe to re-run."""
    r = null_reporter(reporter)
    _guarded(r, "7-Zip", lambda: tools.ensure(r))
    # Before the slow steps: the pass takes minutes, and who opened the window only to
    # update and closed it early went on with the old one (#59). Needs no Wine.
    if yabridge.outdated(): _guarded(r, "Updating yabridge", lambda: yabridge.install(r))
    _timed(r, "Wine prefix", lambda: p.create(r)); _timed(r, "Wine version", lambda: p.declare_wine(r))
    _timed(r, "Wine's own DLLs", lambda: p.refresh_builtins(r)); _timed(r, "C runtime", lambda: runtime.install(p, r))
    _guarded(r, "Windows install date", lambda: winid.ensure(p, r))   # XLN's computer code: one per setup, not one for all
    _guarded(r, "Wine fixes (patched DLLs)", lambda: winefixes.install(p.build, r))   # dcomp for Steinberg; needs the release asset
    _guarded(r, "Windows Runtime classes", lambda: winefixes.register_classes(p, r))   # classes a fix adds (Calendar: Cubase Pro, #48)
    _guarded(r, "Size of Windows programs", lambda: scaling.apply(p, r))   # a high-resolution screen: LogPixels as the desktop's scale
    _guarded(r, "WineASIO", lambda: wineasio.refresh(p, r))   # opt-in: only an existing registration is kept current
    _guarded(r, "Installing DXVK", lambda: dxvk.install(p, r))     # skipped without a hardware Vulkan driver
    _timed(r, "Waiting for Wine to settle", p.wait_idle)
    _guarded(r, "Installing yabridge", lambda: yabridge.install(r))
    _guarded(r, "The vstenv command", lambda: shim.install(r))      # Flatpak only: ~/.local/bin/vstenv
    _guarded(r, "nilinux leftovers", lambda: yabridge.remove_nilinux_leftovers(r))
    _guarded(r, "Plugin DLL overrides", lambda: yabridge.write_plugin_overrides(dcomp.all_plugin_overrides(p)))
    _guarded(r, "Plugin host variables", lambda: yabridge.write_plugin_env(dcomp.all_plugin_host_env(p)))
    _guarded(r, "yabridge plugin options", lambda: yabridge.write_config(recipes.plugin_yabridge_options(p)))
    _guarded(r, "DirectComposition programs", lambda: dcomp.apply_program_overrides(p, dcomp.program_exes(p), r))
    _guarded(r, "Crash reports go to the log", lambda: crashlog.apply(p, r))
    # Also here: an update that learns of more plugins needing it reaches people who install nothing new
    _guarded(r, "Microsoft WebView2 runtime", lambda: webview2.needed(p) and webview2.install(p, r))
    _guarded(r, "WebView2 presentation flags", lambda: webview2.apply_presentation_flags(p, r))
    _guarded(r, "WebView2 DXVK options", lambda: webview2.write_dxvk_conf(p, r))
    for v in vendors.all():
        _guarded(r, f"{v.name}: preparing", lambda v=v: v.prepare(p, r))
    # Recipes last: a person's choice, or a merged recipe, wins over detection.
    # The app fetches the table as it starts, alongside this pass: not twice in a row (4-6 s each)
    _guarded(r, "Recipe table", lambda: recipes.update_if_stale(600, r))
    _guarded(r, "Recipes", lambda: recipes.apply_all(p, r))
    _guarded(r, "URL handlers", lambda: urlschemes.register_all(p, r))
    _guarded(r, "File manager entries", lambda: filemanager.apply(r))   # right-click "Install with VST Environment"
    _guarded(r, "Wine runtime folder", runtimedir.heal)     # distro Wine refuses a /run/user/<uid>/wine open to others
    _guarded(r, "Desktop window behaviour", lambda: desktopfix.apply(r))   # Cinnamon: stop Wine windows raising themselves
    _guarded(r, "Windows shortcuts", lambda: desktoplinks.apply(p, r))     # .lnk files on ~/Desktop do nothing on Linux
    _guarded(r, "Desktop menu entries", lambda: menu.sync(p, r))
    # Repair is what people press when a DAW does not show a new plugin
    _guarded(r, "Bridging new plugins", lambda: yabridge.sync(p, r) if yabridge.unbridged(p) else None)

def setup(p: Prefix, reporter=None, installer: Path | None = None):
    """prepare(); then install the vendor manager an installer belongs to, or
    re-apply every installed manager's fixes (repair)."""
    r = null_reporter(reporter)
    prepare(p, r)
    changed = False
    if installer:
        v = vendors.for_manager_installer(installer)
        if v is None: raise LookupError(f"{Path(installer).name} is not a manager installer of any vendor module")
        v.install_manager(p, Path(installer), r); changed = True
    else:
        for v in vendors.with_manager():
            if v.manager_installed(p):
                _guarded(r, f"{v.manager_name}: repair", lambda v=v: v.repair_manager(p, r)); changed = True
    if changed: _guarded(r, "Desktop menu entries", lambda: menu.sync(p, r))   # prepare() already synced once

STAMP = paths.DATA / "last-run-version"

def needs_upgrade_pass() -> bool:
    """True on the first run after the app's version changed: the code ships new
    fixes (patched Wine DLLs, launcher blocks, registry keys) that only land when
    prepare() runs, and a ready-looking environment would otherwise keep the old
    ones until a manual repair."""
    from . import __version__
    try: return STAMP.read_text().strip() != __version__
    except OSError: return True

def mark_version_ran():
    from . import __version__
    try: STAMP.parent.mkdir(parents=True, exist_ok=True); STAMP.write_text(__version__)
    except OSError: pass

def upgrade_pass(p: Prefix, reporter=None):
    """prepare() is idempotent and cheap when everything is in place; running it on
    the first launch after an update is how existing users pick up new fixes
    without knowing to press repair."""
    prepare(p, reporter)
    mark_version_ran()

CATCH_UP_LOG = paths.DATA / "logs" / "wine-fixes-catch-up.log"

def catch_up_fixes(p: Prefix, reporter=None, wait: float = 30.0, sleep=time.sleep, now=time.monotonic) -> str:
    """The new Wine fixes for who updated the app but has not opened its window since.
    upgrade_pass() runs only there, and most people start their programs from the
    desktop menu and their plugins in the DAW: two failure reports on 0.1.307
    (2026-12-23) still ran the 0.1.292 and 0.1.294 fixes, without the input-device
    and menu fixes made since. Called when the program a menu launch started, or
    the DAW that loaded plugins, has closed: once this prefix's wineserver is gone
    too, nothing has the old files open. Only the patched files (no Wine call, no
    registry): the window's full pass still runs at its next start. Returns what
    happened, for the log."""
    if p is None or p.build is None: return "up to date"
    bridged = ""
    if yabridge.outdated():        # needs no Wine, and a running DAW keeps the files it has open
        try: yabridge.install(reporter); bridged = "" if yabridge.outdated() else "yabridge updated; "
        except Exception as e: bridged = f"yabridge not updated ({str(e)[:80]}); "
    return bridged + _catch_up_wine_fixes(p, reporter, wait, sleep, now)

def _catch_up_wine_fixes(p: Prefix, reporter, wait, sleep, now) -> str:
    if not needs_upgrade_pass(): return "up to date"
    t0 = now()
    while p.wineserver_running():
        if now() - t0 >= wait: return "Wine still running"
        sleep(2)
    got = winefixes.install(p.build, reporter, wait=False)
    if got is None: return "another install is running"
    return f"in place: {(winefixes.marker(p.build) or {}).get('release', '?')}"

def catch_up_logged(p: Prefix, why: str) -> str:
    """catch_up_fixes with its steps kept in CATCH_UP_LOG (nobody watches a menu launch's output). Never raises."""
    from .progress import ConsoleReporter
    try:
        CATCH_UP_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(CATCH_UP_LOG, "a") as fh:
            fh.write(f"== {time.strftime('%Y-%m-%d %H:%M:%S')} {why}\n")
            out = catch_up_fixes(p, ConsoleReporter(fh)); fh.write(out + "\n")
            return out
    except Exception as e: return f"failed: {e}"

CHANGE_SIG = paths.DATA / "after-change.sig"

def change_signature(p: Prefix) -> str:
    """A cheap fingerprint of everything the after-install pass reacts to:
    the program tree (two levels), every plugin directory in full, NI's
    installed-products records and the vendors' staged downloads. Host-side
    stats only -- no Wine calls -- so it costs well under a second."""
    import hashlib, os
    h = hashlib.sha1()
    def feed(s: str): h.update(s.encode(errors="replace")); h.update(b"\0")
    for base in ("Program Files", "Program Files (x86)"):
        root = p.drive_c / base
        if not root.is_dir(): continue
        for d in sorted(root.iterdir()):
            try: feed(f"{d.name}:{d.stat().st_mtime_ns}")
            except OSError: continue
            if d.is_dir():
                for sub in sorted(d.iterdir()):
                    try: feed(f"{d.name}/{sub.name}:{sub.stat().st_mtime_ns}")
                    except OSError: pass
    for rel in yabridge.STANDARD_DIRS + [d for v in vendors.all() for d in v.plugin_dirs()]:
        for dirpath, dirs, files in os.walk(p.drive_c / rel):
            dirs.sort(); feed(dirpath)
            for f in sorted(files):
                try: st = os.stat(os.path.join(dirpath, f)); feed(f"{f}:{st.st_size}:{st.st_mtime_ns}")
                except OSError: pass
    ipd = p.public_docs / "Native Instruments/installed_products"
    if ipd.is_dir():
        for f in sorted(ipd.glob("*.json")):
            try: feed(f"{f.name}:{f.stat().st_mtime_ns}")
            except OSError: pass
    for v in vendors.all():
        try:
            for name, _src in v.staged_installs(p): feed(f"staged:{v.id}:{name}")
        except Exception: pass
    return h.hexdigest()

def after_change(p: Prefix, reporter=None, force=False) -> dict:
    """_after_change, then open again what an installer had started too early."""
    try: return _after_change(p, reporter, force)
    finally: programs.reopen_stopped(p, reporter)

def _after_change(p: Prefix, reporter=None, force=False) -> dict:
    """The epilogue of every install or removal: vendor bookkeeping (libraries
    registered, ...), plugins bridged, menu entries current. Skipped outright
    when nothing it reacts to has changed since the last completed pass -- a
    manager opened and closed without installing anything used to cost the full
    ten-second pass anyway."""
    r = null_reporter(reporter)
    programs.invalidate()      # an install or removal just changed what is there
    # An installer that carries an old VC++ redistributable leaves older runtime
    # DLLs over ours; put ours back before anything is started again (#39).
    _guarded(r, "VC++ runtime", lambda: runtime.heal_vc_runtime(p, r))
    # A vendor's WinSW service fails to register under Wine; run it in WinSW's place (#50: UJAM)
    _guarded(r, "Windows services", lambda: winsw.ensure(p, r))
    try: sig = change_signature(p)
    except Exception: sig = None
    if not force and sig is not None:
        try:
            if CHANGE_SIG.read_text() == sig:
                r.step("After-install bookkeeping")
                r.skip("nothing changed since the last pass")
                # A scheme a program registered when it ran is a registry change,
                # which the fingerprint does not see (#50: ujam://).
                _guarded(r, "URL handlers", lambda: urlschemes.register_new(p, r))
                return {"skipped": True}
        except OSError: pass
    for v in vendors.all():
        _guarded(r, f"{v.name}: after install", lambda v=v: v.after_install(p, r))
    _guarded(r, "DirectComposition programs", lambda: dcomp.apply_program_overrides(p, dcomp.program_exes(p), r))
    # A WebView2 program (SINE, Audio Modeling) crashes at startup without a runtime,
    # and a plugin (Universal Audio's) shows an error instead of its window.
    _guarded(r, "Microsoft WebView2 runtime", lambda: webview2.needed(p) and webview2.install(p, r))
    _guarded(r, "WebView2 presentation flags", lambda: webview2.apply_presentation_flags(p, r))
    _guarded(r, "WebView2 DXVK options", lambda: webview2.write_dxvk_conf(p, r))
    _guarded(r, "Recipes", lambda: recipes.apply_all(p, r))
    _guarded(r, "Plugin DLL overrides", lambda: yabridge.write_plugin_overrides(dcomp.all_plugin_overrides(p)))
    _guarded(r, "Plugin host variables", lambda: yabridge.write_plugin_env(dcomp.all_plugin_host_env(p)))
    _guarded(r, "yabridge plugin options", lambda: yabridge.write_config(recipes.plugin_yabridge_options(p)))
    res = yabridge.sync(p, r)
    # A program that registered its own link scheme (a browser sign-in returning to
    # kchub://, KORG Software Pass) needs it handed over from the desktop.
    _guarded(r, "URL handlers", lambda: urlschemes.register_all(p, r))
    _guarded(r, "Desktop menu entries", lambda: menu.sync(p, r))
    try:   # the pass itself changes things (bridges, menu): fingerprint the result
        CHANGE_SIG.parent.mkdir(parents=True, exist_ok=True)
        CHANGE_SIG.write_text(change_signature(p))
    except Exception: pass
    return res
