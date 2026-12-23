"""Native Instruments: Native Access, the products it installs, and the NTK daemon.

Native Access is an Electron app. Its files are extracted from NI's installer
and left as NI ships them (so it updates itself), accompanied by the NTK
Daemon service and a per-program Wine setting that keeps its window smooth. Its product installers
are InstallAware setups (see installers.installaware). Sign-in returns from the
browser through native-access:// links. See docs/how-it-works.md for every fix.
"""
from __future__ import annotations

import re
from pathlib import Path

from .. import Vendor, Product, Check, UrlScheme, Note
from ... import unmanaged
from ...installers import installaware
from ...programs import Program
from ...wine import Prefix
from . import native_access as na, products as prod, rescan

# Programs whose dropdowns are fullscreen popup windows: the window manager
# activates the popup, the main window deactivates, and the program closes its
# own menu (see unmanaged.py). Komplete Kontrol 2.9.6 measured on Cinnamon.
MENU_POPUP_EXES = ("Komplete Kontrol.exe",)

# What install_diagnostics keeps from NI's logs.
DAEMON_INSTALL = re.compile(r"Installation(Started|Failed|Succeeded)|InstallAware|Installer path|completed with exit code|"
                            r"\[error\]|\[critical\]|KnownProductsRepository\.cpp:64|Download(Failed|Succeeded)|PreDeploymentChecks")
NA_INSTALL = re.compile(r"\[error\]|installation\w*Event|download(Failed|Succeeded)Event|Installation failed", re.I)
# Logged on every start under Wine and unrelated to installing (the network watch, a drive type
# query, NI's product-info cache warming up): they would push the install lines out.
DAEMON_NOISE = re.compile(r"NotifyAddrChange|DRIVE_NO_ROOT_DIR|temp xml hash was empty|Path does not exist: .*\.xml|"
                          r"cache is not ready yet|Unable to retrieve ownership information")
NA_NOISE = re.compile(r"daemonStatusEvent|downloadProgressedEvent|certificate-error: \\{$|cache is not ready yet|Unable to retrieve ownership")

def _daemon_log(p: Prefix) -> Path: return p.public_docs / "Native Instruments/Logs/NTK/daemon.log"

class NativeInstruments(Vendor):
    id = "ni"
    name = "Native Instruments"
    publisher = re.compile(r"native\s*instruments", re.I)
    manager_name = "Native Access"
    download_page = na.NA_DOWNLOAD_PAGE
    installer_hint = "Native-Access-latest.exe (the Windows version)"
    daemon_ports = na.NTK_PORTS

    # -- Native Access -----------------------------------------------------------
    def manager_installed(self, p): return na.na_exe(p).exists()
    def manager_version(self, p):
        # Just the file version: na.status() also scans the host's processes,
        # which cost every GUI page a second for a number that does not change.
        from ... import pe
        exe = na.na_exe(p)
        v = pe.version(exe) if exe.exists() else None
        return ".".join(v.split(".")[:3]) if v else None
    def manager_exe_names(self): return ("Native Access.exe",)
    def manager_notice(self, p):
        v = na.version_notice(p)
        if v["installed_known_bad"]:
            return f"Installed {v['installed']} does not work on this stack: {v['installed_known_bad']}. Install a validated version ({', '.join(sorted(na.KNOWN_GOOD))})."
        if v["newer"]:
            return f"Installed {v['installed']} · {v['latest']} available " + (
                "(validated on this stack)." if v["latest_known_good"] else
                (f"(does not work on this stack: {v['latest_known_bad']}). Stay on {v['installed']}." if v["latest_known_bad"] else "(not yet validated on this stack)."))
        return f"Installed {v['installed']} (current)." if v["installed"] else None
    def accepts_manager_installer(self, f):
        return bool(re.search(r"native[-_ ]?access.*\.exe$", Path(f).name, re.I))
    def launch_args(self): return {"Native Access": []}     # no --disable-gpu: see native_access.composition_off
    def install_manager(self, p, installer, r=None): na.install_native_access(p, installer, r)
    def repair_manager(self, p, r=None): na.install_native_access_fixes(p, r)
    def pending_manager_update(self, p): return na.pending_update(p)
    def apply_pending_manager_update(self, p, r=None): return na.apply_pending_update(p, r)
    def launch_manager(self, p, r=None, args=()): return na.launch(p, r, extra_args=args)

    # -- prefix -------------------------------------------------------------------------
    def prepare(self, p, r=None):
        na.download_location(p, r)
        unmanaged.apply(p, list(MENU_POPUP_EXES), r)
        rescan.ensure(p, r)

    # -- content ---------------------------------------------------------------------------
    def products(self, p):
        return [Product(name=x.name, vendor=self.id, kind=x.type, version=x.version, install_dir=x.install_dir,
                        content_dir=x.content_dir, registered=x.registered, licensed=x.licensed) for x in prod.installed(p)]
    def product_notes(self, p):
        return [Note("Native Access", "patched", "NI's storefront is a web page in a browser. It runs here on NI's own files and updates "
                     "itself as on Windows; what this app adds sits beside it: it unpacks NI's installer, installs the helper daemon from "
                     "NI's files (Native Access cannot do that itself under Wine), keeps it off DirectComposition so its window is "
                     "smooth, and wires the browser sign-in link."),
                Note("Kontakt", "patched", "The flagship sampler arrives in an InstallAware wrapper that unpacks its payload, then sits at half a core "
                     "doing nothing, forever. This app kills it and copies the files the installer already had. Libraries the daemon "
                     "cannot be bothered to register, the app registers."),
                Note("", "works", "Installed by Native Access and bridged as is.")]
    def programs(self, p):
        out = prod.ni_programs(p)
        if self.manager_installed(p):
            out.append(Program(name=self.manager_name, version=self.manager_version(p) or "", publisher=self.name,
                               exe=p.to_win(na.na_exe(p)), install_dir=p.to_win(na.na_dir(p)), sources=["vendor"]))
        return out
    def plugin_dirs(self): return ["Program Files/Native Instruments/VSTPlugins 64 bit"]
    def content_dirs(self, p): return [v["ContentDir"] for v in prod.hive_keys(p).values() if v.get("ContentDir")]
    def url_schemes(self, p):
        # Same flags as launch(): the callback instance normally just hands the
        # URL to the running NA, but if none is running it becomes the app.
        return [UrlScheme("native-access", "Native Access login callback",
                          lambda p: [str(p.build.wine), str(na.na_exe(p))])]
    def logs(self, p): return {"native-access.log": na.na_log(p), "ntk-daemon.log": _daemon_log(p)}
    def install_diagnostics(self, p):
        """Native Access hands each install to the NTK daemon, which runs the product's
        InstallAware setup: the daemon's log says which installer ran, its exit code and
        what Native Access was told (InstallationFailed/Succeeded); Native Access's own log
        has the errors it showed. Then NI's installer logs, the half-finished installs
        still staged in Temp, and any setup still running."""
        from .. import _log_lines
        out = []; w = out.append
        lines = _log_lines(_daemon_log(p), DAEMON_INSTALL, 60, drop=DAEMON_NOISE)
        if lines: w("-- NTK daemon (installs, exit codes, product scans; newest last)"); out.extend(lines)
        lines = _log_lines(na.na_log(p), NA_INSTALL, 40, drop=NA_NOISE)
        if lines: w("-- Native Access (errors and install events; newest last)"); out.extend(lines)
        logs = p.path / "drive_c/ProgramData/Native Instruments/Installer Log"
        try: ini = sorted((f for f in logs.rglob("*.ini") if f.is_file()), key=lambda f: f.stat().st_mtime)[-5:]
        except OSError: ini = []
        if ini:
            import time
            w("-- NI installer logs (newest last)")
            for f in ini: w(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(f.stat().st_mtime))}  {f.relative_to(logs)}")
            try: out.extend(ini[-1].read_text(errors="replace")[:1500].splitlines())
            except OSError: pass
        try:
            staged = self.staged_installs(p)
            if staged:
                w("-- half-finished installs staged in Temp (setup, folder, the download still there?)")
                for st in staged: w(f"{st.name}  {st.dir.name}  download: {st.download.name if st.download else 'gone'}")
        except Exception as e: w(f"-- staged installs: unknown ({str(e)[:80]})")
        try:
            procs = dict(p.processes()); pids = installaware.install_pids(p)
            if pids:
                w("-- setups running now")
                for pid in pids: w(f"{pid}  {procs.get(pid, '')[:200]}")
        except Exception: pass
        # "Exception thrown instantiating the Daemon: Address in use" and Native Access never opens
        # (Fedora KDE, 2026-12-23): the report has to say who holds the daemon's ports
        try:
            from ... import prefixes
            o = prefixes.port_owner(na.NTK_PORTS)
            if o["busy"]:
                mine = bool(o["prefix"]) and Path(o["prefix"]).resolve() == p.path.resolve()
                w(f"-- NTK daemon ports {o['busy']}: held by " + (f"{o['exe'] or '?'} (pid {o['pid']}), " + ("this prefix" if mine else f"prefix {prefixes.short(o['prefix'])}") if o["pid"] else "a process this sandbox cannot see")
                  + f"; NTKDaemon.exe in this prefix: {'running' if p.is_running('NTKDaemon.exe') else 'not running'}")
            else: w(f"-- NTK daemon ports {list(na.NTK_PORTS)}: free")
            ws = prefixes.wineservers()
            w("-- wineservers: " + (", ".join(f"pid {x['pid']} " + ("this prefix" if x["prefix"] and Path(x["prefix"]).resolve() == p.path.resolve() else prefixes.short(x["prefix"]) or "?") for x in ws) if ws else "none running"))
        except Exception as e: w(f"-- NTK daemon ports: unknown ({str(e)[:80]})")
        return "\n".join(out)

    # -- installs ------------------------------------------------------------------------------
    def accepts_product_installer(self, f): return installaware.is_setup(f)
    def install_product(self, p, installer, r=None, **kw): return installaware.install(p, installer, r, keep_trace=kw.get("keep_trace", False))
    def watch_installs(self, p, watch=None): return installaware.stalled_setup(p, watch)
    # Native Access being open is not a reason to wait: once its setup is killed
    # it neither retries nor removes the staged folder (ones from failed attempts
    # sat in Temp for days), and NA is ALWAYS open while it drives an install --
    # so waiting for it to exit meant the GUI's automatic rescue skipped every
    # install it had just stopped (Absynth 5, 2026-10-16). The product's own
    # setup still running is the only thing to wait for, and finish_staged
    # checks that itself.
    def _busy(self, p, name): return False
    def rescue_installs(self, p, r=None): return installaware.rescue(p, r, prod.find_download, self._busy)
    def staged_installs(self, p): return installaware.staged_installs(p, prod.find_download)
    def finish_installs(self, p, r=None, since=None): return installaware.finish_staged(p, r, prod.find_download, self._busy)
    def after_install(self, p, r=None): prod.register_all_libraries(p, r)
    def removal_plan(self, p, name):
        plan = prod.removal_plan(p, name)
        return plan if (plan["dirs"] or plan["files"] or plan["regkey"] or plan["record"]) else None
    def remove_product(self, p, name, r=None): return prod.remove(p, name, r)

    # -- health -------------------------------------------------------------------------------------
    def checks(self, p) -> list[Check]:
        from ... import prefixes, urlschemes
        c = []
        loc, ok = na.download_location_status(p)
        c.append(Check("NA download location writable", ok, loc if ok else (f"{loc}: not writable from here" if loc else "unset: every download fails"),
                       fix="vstenv manager ni launch (re-applies) or vstenv setup"))
        s = na.status(p)
        c.append(Check("Native Access installed", s["installed"], s["version"] or "", fix=f"download from {na.NA_DOWNLOAD_PAGE}, then: vstenv manager ni install <file>"))
        if s["installed"]:
            c.append(Check("NTK Daemon installed", s["ntk_daemon"], s["ntk_version"] or "", fix="vstenv setup"))
            dep = na.dependency_status(p)
            c.append(Check("NA dependency-check patch", dep != "missing",
                           "built into Native Access 3.26+" if dep == "native" else ("" if dep == "patched" else "NA picks an owned product over the installed Player: libraries show 'Requires Kontakt'"),
                           fix="vstenv setup"))
            c.append(Check("NA runs on NI's own files", s["files"] != "edited", "it updates itself, as on Windows", fix="close Native Access, then: vstenv setup"))
            c.append(Check("NA draws without DirectComposition", s["composition_off"], "smooth with its GPU on, however it is started", fix="vstenv setup"))
        missing_unmanaged = [e for e in MENU_POPUP_EXES if not unmanaged.applied(p, e)]
        if not missing_unmanaged:
            c.append(Check("Komplete Kontrol menus stay open", True, "the window manager is kept away from its fullscreen menu popups"))
        elif any(pr.name.lower().startswith("komplete kontrol") for pr in self.programs(p)):
            c.append(Check("Komplete Kontrol menus stay open", False,
                           "its dropdowns are fullscreen popups; the window manager activates them and Komplete Kontrol closes its own menu",
                           fix="vstenv setup"))
        if s["installed"]:           # whatever else is installed: a known-bad Native Access is always said
            v = na.version_notice(p)
            if v["installed_known_bad"]:
                c.append(Check("Native Access version", False, f"{v['installed']} does not work on this stack: {v['installed_known_bad']}",
                               fix="install a validated version (" + ", ".join(sorted(na.KNOWN_GOOD)) + "): vstenv manager ni install <installer>"))
            elif v["newer"]:
                c.append(Check("Native Access version", True, f"{v['installed']} installed; {v['latest']} available "
                               + ("(validated)" if v["latest_known_good"] else ("(does not work on this stack: " + v["latest_known_bad"] + ")" if v["latest_known_bad"] else "(not yet validated on this stack)"))))
        # The NTK daemon binds fixed localhost ports, one daemon per machine. A daemon
        # from another prefix holding them means plugins bridged from *this* prefix talk
        # to the wrong daemon and hang in every DAW.
        owner = prefixes.port_owner(na.NTK_PORTS)
        if not owner["busy"]:
            c.append(Check("NTK Daemon ports free or ours", True, "daemon not running (starts with Native Access or the first plugin)"))
        elif owner["prefix"] and Path(owner["prefix"]).resolve() == p.path.resolve():
            c.append(Check("NTK Daemon ports free or ours", True, f"{owner['exe'] or 'daemon'} running in this prefix"))
        elif owner["prefix"]:
            c.append(Check("NTK Daemon ports free or ours", False,
                           f"ports {owner['busy']} held by {owner['exe']} (pid {owner['pid']}) of another prefix: {prefixes.short(owner['prefix'])} -- plugins bridged from this prefix will hang",
                           fix="quit the Native Access / DAW using that prefix"))
        else:
            ours = p.is_running("NTKDaemon.exe") or p.wineserver_running()
            c.append(Check("NTK Daemon ports free or ours", ours,
                           "daemon running (holder not visible from this sandbox)" if ours else f"ports {owner['busy']} held by a process this sandbox cannot see (another prefix's daemon?)",
                           fix="stop the other Native Access / NTKDaemon, then start Native Access from here"))
        for s_ in self.url_schemes(p):
            u = urlschemes.status(s_)
            c.append(Check("browser sign-in returns to Native Access", u["ok"],
                           ("" if u["ok"] else (f"native-access:// links open {u['default']} instead" if u["foreign"] else "nothing handles native-access:// links, so a browser login never comes back")),
                           fix="vstenv url-handlers register"))
        staged = self.staged_installs(p)
        c.append(Check("no interrupted Native Access installs", not staged,
                       "" if not staged else "left half-done: " + ", ".join(f"{x.name}" + (" (download kept)" if x.download else "") for x in staged),
                       fix="vstenv finish-installs"))
        unreg = [x.name for x in prod.installed(p) if x.type == "Content" and not x.registered]
        c.append(Check("libraries registered for Kontakt", not unreg, ", ".join(unreg), fix="vstenv sync"))
        return c

    def status(self, p): return na.status(p)

VENDOR = NativeInstruments()
