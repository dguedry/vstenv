"""Health checks: the environment's own, then every vendor module's."""
import os, shutil
from pathlib import Path
from . import APP_ID, paths, wine, runtime, yabridge, prefixes, dxvk, host, menu, vendors, winefixes, wineasio, dcomp, desktopfix, webview2, wedge, shellwedge, displaycache, runtimedir
from .vendors import Check

class _Checks(list):
    """A list that reports each Check to a callback as it is appended."""
    def __init__(self, on_check=None):
        super().__init__(); self._on = on_check
    def append(self, item):
        super().append(item)
        if self._on is not None:
            try: self._on(item)
            except Exception: pass

def run(p: wine.Prefix | None = None, on_check=None) -> list[Check]:
    """Every health check. Takes a while: several start Wine or probe ports.
    `on_check` is called with each Check as it completes, so a UI can show
    results as they arrive instead of a blank page until the last one lands."""
    c = _Checks(on_check)
    from . import tools
    sz = tools.seven_zip_status()
    c.append(Check("7-Zip (24+) for unpacking vendor packages", bool(sz["path"]), f"{sz['version']} ({sz['source']})" if sz["path"] else "none new enough on this host; setup fetches the official static build",
                   fix="vstenv setup"))
    try: import olefile; c.append(Check("python: olefile", True))
    except ImportError: c.append(Check("python: olefile", False, fix="pip install olefile"))
    from . import gldriver
    v = gldriver.missing()
    c.append(Check("this app's graphics driver matches the computer's", not v,
                   "yes, or none is needed" if not v else
                   f"NVIDIA {v} is running, but Flatpak apps have no driver of that version, usually after a driver update. "
                   "This window is drawn without the graphics card until then; Windows programs and plugins are not affected",
                   fix="flatpak update, then open VST Environment again"))
    b = wine.installed_build()
    c.append(Check("wine build", b is not None, b.version() if b else "not provisioned", fix="vstenv setup"))
    if p is None:
        if b is None: return c
        p = wine.Prefix(paths.PREFIX, b)
    wf = winefixes.status(b)
    c.append(Check("patched Wine DLLs (DirectComposition, vblank wait, credential attributes)", wf["installed"],
                   ", ".join(wf["files"]) if wf["installed"] else f"{', '.join(wf['missing'])} not installed: DirectComposition GUIs (Steinberg, JUCE 8) are refused, hang or stay blank, or Steinberg's sign-in is forgotten",
                   fix="vstenv wine-fixes install (fetches this app's build from its release)"))
    ok, detail = wine.module_libs_check(wine.missing_module_libs(b))
    c.append(Check("Wine modules find their host libraries", ok, detail, fix="install the named libraries with your package manager (optional modules only lose that feature)"))
    c.append(Check("prefix", p.exists, str(p.path), fix="vstenv setup"))
    if not p.exists: return c
    from . import transfer
    gone = transfer.copied_away()
    if gone:
        c.append(Check("environment not copied to another computer", bool(gone.get("dismissed")),       # a dismissed message is not a problem to report for ever
                       f"copied on {gone.get('when', '?')}: both copies carry the same licences, use the plugins only on the new computer"
                       + (". You dismissed the message about it" if gone.get("dismissed") else ""),
                       fix="vstenv remove-environment, once the new computer works"))
    try:
        exes = dcomp.program_exes(p); missing = [e for e in exes if not dcomp.program_fix_applied(p, e)]
        c.append(Check("DirectComposition programs run on Wine's own Direct3D", not missing,
                       (", ".join(exes) if exes else "none installed") if not missing else f"{', '.join(missing)}: DXVK has no composition swap chains, so their windows stay blank",
                       fix="vstenv setup"))
    except Exception as e: c.append(Check("DirectComposition programs run on Wine's own Direct3D", False, str(e)[:100], fix="vstenv setup"))
    if wineasio.enabled(p):     # opt-in (vstenv wineasio enable): nothing to check while it is off
        try: ok = winefixes.has(b, wineasio.DLL) and wineasio.registered(p)
        except Exception: ok = False
        c.append(Check("WineASIO registered (ASIO over JACK/PipeWire)", ok, (wineasio.KEY if ok else "its files or its registration are missing: ASIO hosts do not list it"), fix="vstenv wineasio enable"))
        jack, _ = wineasio.pipewire_jack_dir()
        c.append(Check("WineASIO reaches JACK", True, f"PipeWire's JACK library ({jack})" if jack else
                       "the system's libjack.so.0: a JACK server must be running (with PipeWire, install pipewire-jack)"))
    hok, hdetail = host.available()
    c.append(Check("Wine runs on the host", hok, hdetail, fix="reinstall the current Flatpak build (it grants the org.freedesktop.Flatpak portal)"))
    if not hok: return c
    # A program cannot sensibly have both: the composition patches hand it
    # Wine's own Direct3D, while the WebView2 flags are for content the bundled
    # browser draws through DXVK. SINE Player had both for several releases and
    # drew its tabs blank. Programs that merely ship WebView2 support beside a
    # window of their own (the SWAM instruments) are the legitimate overlap, so
    # this reports rather than fails.
    try:
        both = sorted(set(dcomp.program_exes(p)) & set(webview2.host_exes(p)))
        c.append(Check("DirectComposition and WebView2 settings do not collide", True,
                       "no program has both" if not both else
                       f"{', '.join(both[:4])}{'...' if len(both) > 4 else ''}: these draw their own "
                       "window and only ship WebView2 support, which is fine -- but if one of them "
                       "renders wrongly, name it in its vendor's browser_window_exes()",
                       fix="" if not both else "vstenv doctor after the next release, or report the program"))
    except Exception as e:
        c.append(Check("DirectComposition and WebView2 settings do not collide", True, f"not checked: {str(e)[:80]}"))

    try:
        from . import ntsync
        ns = ntsync.status(); ok, why = ntsync.summary(ns)
        c.append(Check("fast thread synchronization (ntsync)", ok, why,
                       fix="vstenv ntsync enable (asks for your password once), or Health → Speed up plugins" if ntsync.can_enable(ns) else ""))
        if ns.get("usable"):
            c.append(Check("open-file limit is high enough for ntsync", not ntsync.nofile_low(ns),
                           f"{ns['nofile']} files per program; with ntsync, plugins like Kontakt can need more and crash when they run out" if ntsync.nofile_low(ns)
                           else ("unlimited" if ns.get("nofile") is None else f"{ns['nofile']} files per program"),
                           fix=ntsync.NOFILE_FIX if ntsync.nofile_low(ns) else ""))
    except Exception as e:
        c.append(Check("fast thread synchronization (ntsync)", True, f"not checked: {str(e)[:70]}"))

    # A program that runs but never shows a window is usually not the program:
    # mutter can get a window stuck in unmanaging and then refuses to map any
    # Wine window for the rest of the session. Reported as an installer with a
    # dock entry and no window on GNOME.
    try:
        sw = shellwedge.detect()
        c.append(Check("the desktop still maps Wine windows", not sw["wedged"], sw["why"],
                       fix="" if not sw["wedged"] else "log out and back in (nothing in the prefix can fix it)"))
    except Exception as e:
        c.append(Check("the desktop still maps Wine windows", True, f"not checked: {str(e)[:70]}"))

    try:
        stale = displaycache.stale_virtual_monitor(p)
        c.append(Check("Wine's display cache holds the real monitors", not stale,
                       "no virtual-desktop monitor cached" if not stale else
                       "a virtual desktop's 'Default_Monitor' is cached: every window is sized to that desktop, not the screen "
                       "(a program's window paints only a corner)",
                       fix="" if not stale else displaycache.FIX))
    except Exception as e:
        c.append(Check("Wine's display cache holds the real monitors", True, f"not checked: {str(e)[:80]}"))

    try:
        other = wedge.wrong_display(p)
        c.append(Check("Wine runs on this desktop's screen", not other,
                       "the running Wine session is on your screen, or none runs" if not other else
                       f"the running Wine session was started on another screen ({other}, a test or remote display?): "
                       "Windows programs open cut off, sized for that screen, or not at all",
                       fix="" if not other else "Restart Wine, at the top or below (closes running Windows programs, including a DAW's plugins; or vstenv wedge clear)"))
    except Exception as e:
        c.append(Check("Wine runs on this desktop's screen", True, f"not checked: {str(e)[:80]}"))

    try:
        ok = wedge.probe_session(p)
        c.append(Check("a new Wine window can open", ok is not False,
                       {True: "a probe program got its window at once",
                        None: "not checked: the probe could not run"}.get(ok,
                       "a probe hung waiting for the session's desktop: nothing new gets a window until the Wine session restarts"),
                       fix="" if ok is not False else "Restart Wine, below (closes running Windows programs, including a DAW's plugins; or vstenv wedge clear)"))
    except Exception as e:
        c.append(Check("a new Wine window can open", True, f"not checked: {str(e)[:80]}"))

    try:
        stuck = wedge.detect(p)
        c.append(Check("DirectComposition programs are not wedged", not stuck,
                       "none hung" if not stuck else
                       f"{len(stuck)} program(s) hung windowless after loading dcomp.dll (pids "
                       f"{', '.join(str(s) for s in stuck)}); every DirectComposition GUI stays hung until "
                       "the Wine session restarts",
                       fix="Restart Wine, below (closes running Windows programs, including a DAW's plugins; or vstenv wedge clear)"))
    except Exception as e:
        c.append(Check("DirectComposition programs are not wedged", True, f"not checked: {str(e)[:80]}"))
    scope = p.wineserver_scope()
    c.append(Check("wineserver reachable from here", scope != "foreign",
                   {"none": "not running (starts on first use)", "ours": "running on the host, reachable from here",
                    "foreign": "running in a pid namespace this app cannot reach (a sandboxed DAW with its own Wine?)",
                    "unknown": "running; could not read /proc/locks or scan /proc just now (retry)"}[scope],
                   fix="close the DAW or the other instance and wait for its wineserver to exit"))
    rs = runtime.status(p)
    c.append(Check("prefix prepared (fonts, C runtime)", rs["prepared"], fix="vstenv setup"))
    if rs["prepared"]:
        c.append(Check("real ucrtbase.dll", rs["ucrtbase"], fix="vstenv setup"))
        c.append(Check("VC++ 2022 runtime", rs["vc_runtime"], fix="vstenv setup"))
        stale = runtime.vc_outdated(p)
        c.append(Check("VC++ runtime is current", not stale,
                       f"an installer replaced it with an older one ({', '.join(stale)}); programs built with newer tools crash at start (Native Access's NTKDaemon)" if stale else "",
                       fix="vstenv setup" if stale else ""))
        c.append(Check("Segoe UI font family for DirectWrite", rs["segoe"], "" if rs["segoe"] else "programs drawing dialog text with DirectWrite (Steinberg's) show blank dialogs", fix="vstenv setup"))
    foreign = p.foreign_dlls()
    c.append(Check("prefix files from this wine", not foreign,
                   f"{', '.join(foreign)} were written by another Wine (a DAW using the host wine?)" if foreign else "", fix="vstenv setup (refreshes them)"))
    # Inside a Flatpak without --allow=multiarch every 32-bit program fails at once
    cp = p.run([r"C:\windows\syswow64\cmd.exe", "/c", "echo ok"], timeout=120)
    c.append(Check("32-bit programs run (WoW64)", cp.returncode == 0 and "ok" in cp.stdout,
                   "" if cp.returncode == 0 else "cannot start a 32-bit program: 32-bit installers will fail (Flatpak: needs --allow=multiarch)",
                   fix="reinstall the current Flatpak build"))
    others = prefixes.other_prefixes(p)
    c.append(Check("single vstenv prefix", not others,
                   "" if not others else "also: " + ", ".join(prefixes.short(o) for o in others) + " -- sync keeps the bridges on this one",
                   fix="delete the other prefix folders once you are sure this one is the install to keep"))
    if prefixes.flatpak_filesystems() is not None:
        gaps = prefixes.sandbox_gaps(p)
        c.append(Check("sandbox sees every path the prefix links to", not gaps,
                       "" if not gaps else "invisible from this sandbox: " + ", ".join(gaps)
                       + " -- when this app starts the prefix's wineserver, host DAW plugins cannot open them",
                       fix=f"flatpak override --user --filesystem=host {APP_ID} (the current manifest grants it; reinstall the app)"))
    d = dxvk.status(p)
    if not d["vulkan_ok"]:
        c.append(Check("DXVK (plugin GUI rendering)", True,
                       f"not used: {d['vulkan']}; Wine's own renderer is fine for most plugins, but some (JUCE/Direct3D GUIs) will not repaint until their window is resized",
                       fix="" if dxvk.too_old() else "install a Vulkan driver for your GPU, then: vstenv dxvk install"))
    else:
        c.append(Check("DXVK (plugin GUI rendering)", d["installed"] and d["complete"],
                       (f"{d['version']} on {d['vulkan']}" + ("" if d["complete"] else
                        "; the 32-bit DLLs are missing, so 32-bit programs that draw through Direct3D cannot start (re-run setup)"))
                       if d["installed"] else f"Vulkan is available ({d['vulkan']}) but DXVK is not installed", fix="vstenv dxvk install"))
    try:
        from . import recipes
        lines = recipes.in_effect(p)
        c.append(Check("Recipes in effect", True,
                       "; ".join(lines) if lines else "none: every program and plugin runs with what the app detected",
                       fix="vstenv recipe list"))
    except Exception as e:
        c.append(Check("Recipes in effect", False, f"could not read them: {str(e)[:80]}", fix="vstenv recipe list"))
    ystat = yabridge.status(p)
    foreign_dirs = prefixes.foreign_yabridge_dirs(p, ystat)
    c.append(Check("yabridge lists only this prefix", not foreign_dirs,
                   "" if not foreign_dirs else f"{len(foreign_dirs)} plugin directories of other vstenv prefixes are registered", fix="vstenv sync"))
    in_use = yabridge.plugins_in_use(p)
    try:
        from . import inuse
        hv = [v for v in vendors.all() if v.helper_exe_names()]
        procs = p.processes() if hv else []
        helpers = [n for v in hv for n in inuse.holders(p, v, procs=procs, loaded=[]).helper_names()]
    except Exception: helpers = []
    c.append(Check("no plugin loaded by a DAW right now", not in_use,
                   ("" if not in_use else "loaded: " + ", ".join(in_use) + " -- vendor installers and updates of these fail with 'files in use' until the DAW unloads them")
                   + (("; " if in_use else "") + "vendor helpers running: " + ", ".join(helpers) + " (an update of their vendor fails while they run)" if helpers else ""),
                   fix="close the DAW (or remove the plugin from its session) before installing or updating it; "
                       "Close vendor helpers on the Health page (or vstenv helpers close) stops the helpers"))
    broken = yabridge.broken_bundles()
    c.append(Check("bridged plugins point at existing files", not broken,
                   "" if not broken else "missing target for: " + ", ".join(b.name for b in broken) + " (uninstalled, or an update that did not finish)",
                   fix="vstenv finish-installs, then vstenv sync"))
    # Wine's audio driver speaks the PulseAudio protocol; PipeWire serves that
    # socket too. Without it, standalone programs are silent (DAW use is unaffected).
    pulse = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "pulse" / "native"
    c.append(Check("audio server (PulseAudio/PipeWire socket)", pulse.exists(),
                   str(pulse) if pulse.exists() else "no Pulse/PipeWire socket: standalone programs will have no sound (plugins in a DAW are unaffected)",
                   fix="install and start pipewire-pulse (or pulseaudio)"))
    yv = yabridge.installed()
    c.append(Check("yabridge", yv is not None, yv or "", fix="vstenv sync"))
    try:
        sysy = yabridge.system_installs()
        c.append(Check("no second yabridge installed system-wide", not sysy,
                       "" if not sysy else f"{', '.join(sysy[:3])}: a distribution or AUR package; your DAW may load it and run plugins with the system Wine",
                       fix="" if not sysy else "uninstall your distribution's yabridge package (yabridge, yabridge-bin, yabridge-git, yabridge-wine10-git...; vstenv brings its own)"))
    except Exception as e:
        c.append(Check("no second yabridge installed system-wide", True, f"not checked: {str(e)[:70]}"))
    if yv is not None:
        yok, ydetail = yabridge.compatibility()
        c.append(Check("yabridge matches this wine", yok, ydetail, fix="close and open VST Environment (it installs the right one), or vstenv setup"))
    left = yabridge.nilinux_leftovers()
    c.append(Check("no machine-wide Wine redirection left by nilinux", not left,
                   "" if not left else ", ".join(str(f) for f in left) + " sends every Wine process on this machine, including plugins in your other prefixes, to one Wine",
                   fix="vstenv setup (removes it)"))
    st, detail = yabridge.plugin_wine_status(p)
    c.append(Check("plugin hosts run this prefix with this wine", st == "active", detail, fix="vstenv setup"))
    entries = menu.ours()
    # The desktop drops an entry whose Exec program it cannot find, without a word.
    broken = [f.name for f in entries if not menu.exec_resolves(f)]
    c.append(Check("desktop menu entries", not broken,
                   f"{len(entries)} program{'s' if len(entries) != 1 else ''} in the app menu" if not broken
                   else f"{len(broken)} of {len(entries)} entries name a launcher the desktop cannot find (hidden from the menu)",
                   fix="vstenv menu update"))
    ws = webview2.status(p)
    users = ws["apps"] + ws["plugins"]
    if users:
        shown = ", ".join(users[:8]) + (f" and {len(users) - 8} more" if len(users) > 8 else "")
        c.append(Check("WebView2 runtime for apps and plugins that show web pages", ws["installed"] and not ws["outdated"],
                       f"version {ws['version']} is too old for some of them; used by: {shown}" if ws["outdated"]
                       else f"present ({ws['version']}); used by: {shown}" if ws["installed"]
                       else f"missing; {shown} will not show a window without it",
                       fix="vstenv webview2  (or Re-run setup / repair)"))
        # A WebView2 window that downloads its page and then never paints at
        # all -- white turning black, taking no input -- is a different fault
        # from the one the presentation flags fix, and software GL cures it on
        # the stacks where it happens (reported on Fedora 44 + niri, AMD).
        # Reported rather than applied: it costs GPU rendering, and the same
        # apps paint fine on hardware elsewhere.
        if ws["installed"]:
            on = webview2.software_gl(p)
            c.append(Check("WebView2 software rendering", True,
                           f"on ({webview2.SOFTWARE_GL_LABEL} is switched on)" if on else
                           "off — if a WebView2 window never paints (white then black, no input), "
                           f"switch on Health \u25b8 Repair \u25b8 '{webview2.SOFTWARE_GL_LABEL}'",
                           fix="" if on else "vstenv webview2 software-gl on  (or the switch under Health)"))
    rd = runtimedir.status()
    c.append(Check("other Wine builds can start (runtime folder is private)", rd["ok"],
                   f"{rd['path']} is mode {rd['mode']}" + ("" if rd["ours"] else ", owned by another user")
                   + ": Debian/Ubuntu Wine refuses to run, so plugins bridged with it fail to scan" if not rd["ok"] else "",
                   fix=("vstenv setup" if rd["ours"] else f"sudo rm -rf {rd['path']}")))
    ds = desktopfix.status()
    if ds["applies"]:
        c.append(Check("Wine windows do not jump to the front (Cinnamon)", ds["ok"],
                       f"focus-new-windows = {ds['value']}" if ds["ok"]
                       else f"focus-new-windows = {ds['value']}: Wine plugin windows raise themselves on every click; strict stops it",
                       fix="vstenv setup"))
    from . import downloadslib, psscripts
    c.append(downloadslib.check(p))
    from . import devaccess
    try: st = devaccess.status()
    except Exception as e: st = None; c.append(Check("USB devices Windows programs need", True, f"not checked: {str(e)[:70]}"))
    for k in devaccess.KINDS if st else ():
        ok, detail = devaccess.summary(k, st[k.id])
        c.append(Check(k.check, ok, detail, fix=f"vstenv device-access enable {k.id}"))
    from . import flatpakdaws
    try:
        for d in flatpakdaws.found() if flatpakdaws.available() else ():
            ok, detail = flatpakdaws.summary(d)
            c.append(Check(flatpakdaws.CHECK + d.name, ok, detail, fix=f"vstenv flatpak-daw allow {d.id}"))
    except Exception as e: c.append(Check("Flatpak DAWs", True, f"not checked: {str(e)[:70]}"))
    from . import winid
    try: ok, detail, fix = winid.status(p); c.append(Check(winid.CHECK, ok, detail, fix=fix))
    except Exception as e: c.append(Check(winid.CHECK, True, f"not checked: {str(e)[:80]}"))
    try: ok, detail, fix = psscripts.status(p); c.append(Check(psscripts.CHECK, ok, detail, fix=fix))
    except Exception as e: c.append(Check(psscripts.CHECK, True, f"not checked: {str(e)[:80]}"))
    for v in vendors.all():
        try:
            for ck in v.checks(p): c.append(ck)
        except Exception as e:
            c.append(Check(f"{v.name} checks", False, f"failed: {str(e)[:80]}"))
    return c
