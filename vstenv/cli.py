"""Command-line front end. Every subcommand is a thin call into the package."""
import argparse, sys, time
from pathlib import Path
from . import __version__, APP_NAME, paths, wine, yabridge, doctor, prefixes, programs, setup, vendors, menu, unmanaged, recipes, library
from .progress import ConsoleReporter

def _prefix(create=False) -> wine.Prefix:
    b = wine.installed_build()
    if b is None:
        if not create: sys.exit(f"wine not provisioned yet — run: {APP_NAME} setup")
        b = wine.provision(ConsoleReporter())
    return wine.Prefix(paths.PREFIX, b)

def _fail_if(r, what="finished with failures"):
    if r.failed: sys.exit(f"{what}: {[s.name for s in r.failed]}")

def cmd_setup(a):
    r = ConsoleReporter(); b = wine.provision(r); p = wine.Prefix(paths.PREFIX, b)
    setup.setup(p, r, Path(a.installer) if a.installer else None)
    _fail_if(r, "setup finished with failures")
    print()
    for v in vendors.with_manager():
        if v.manager_installed(p):
            n = v.manager_notice(p)
            print(f"{v.manager_name}: installed{' — ' + n if n else ''}. Start it with: {APP_NAME} manager {v.id} launch")
        else:
            print(f"{v.manager_name} is not installed. Get it from {v.download_page} ({v.installer_hint}), then: {APP_NAME} manager {v.id} install <file>")

def cmd_vendors(a):
    p = _prefix() if wine.installed_build() else None
    for v in vendors.all():
        line = f"  {v.id:<6} {v.name}"
        if v.manager_name:
            st = "not installed"
            if p is not None and p.exists and v.manager_installed(p): st = f"installed {v.manager_version(p) or ''}".strip()
            line += f"  — {v.manager_name}: {st}"
        print(line)

def cmd_manager(a):
    v = vendors.get(a.vendor); r = ConsoleReporter()
    if not v.manager_name: sys.exit(f"{v.name} has no manager application")
    if a.action == "install":
        if not a.file: sys.exit(f"usage: {APP_NAME} manager {v.id} install <installer>")
        p = _prefix(create=True); v.install_manager(p, Path(a.file), r); _fail_if(r)
        setup.after_change(p, r); print(f"\n{v.manager_name} installed. Start it with: {APP_NAME} manager {v.id} launch")
    elif a.action == "launch":
        from . import launchwait
        p = _prefix(); t0 = time.time(); before = launchwait.running_pids(p, v.manager_exe_names())
        proc = v.launch_manager(p, r, args=a.args)
        proc.vstenv_window_watch = launchwait.watch_and_resync(p, v.manager_exe_names(), before=before)
        print(f"{v.manager_name} started (pid {proc.pid})")
        if a.wait:
            from . import inuse
            w = inuse.notify_while_running(p, v, proc) if v.helper_exe_names() else None
            proc.wait(); print(f"{v.manager_name} exited; finishing installs and bridging")
            v.finish_installs(p, r, since=t0); setup.after_change(p, r)
            if w is not None: w.join(3600)
        else: _join_window_watch(proc)       # stay until the window is up, for the resync
    elif a.action == "apply-pending-update":
        # A fallback: the manager downloaded an update for itself and its own
        # updater did not get it installed. No manager's updater is disabled now
        # (Native Access's was until 2026-11).
        p = _prefix()
        f = v.pending_manager_update(p)
        if f is None:
            print(f"{v.manager_name} has no pending update of its own"); return
        print(f"Installing the update {v.manager_name} downloaded: {Path(f).name}")
        if not v.apply_pending_manager_update(p, r): sys.exit("nothing was installed")
        _fail_if(r); setup.after_change(p, r)
        print(f"{v.manager_name} updated and patched")
    elif a.action == "repair":
        p = _prefix(); v.repair_manager(p, r); _fail_if(r)
    else:
        p = _prefix()
        print(f"{v.manager_name}: {'installed ' + (v.manager_version(p) or '') if v.manager_installed(p) else 'not installed'}")
        n = v.manager_notice(p)
        if n: print(n)
        for k, val in v.status(p).items(): print(f"  {k:<22} {val}")

def cmd_ntsync(a):
    """The kernel's ntsync driver: Wine's fast path for thread waits."""
    from . import ntsync
    if a.action == "enable":
        ok, msg = ntsync.enable(); print(msg)
        if not ok: sys.exit(1)
        return
    s = ntsync.status(); ok, why = ntsync.summary(s); print(why)
    if ntsync.can_enable(s): print(f"Turn it on: {APP_NAME} ntsync enable (asks for your password once)")

def cmd_size(a):
    """How large Windows programs and plugins are drawn: the desktop's scale, or a percentage."""
    from . import scaling
    p = _prefix()
    if a.size:
        size = a.size.rstrip("%").lower()
        if size != scaling.AUTO and not (size.isdigit() and 100 <= int(size) <= 400): sys.exit("a size is auto, or a percentage from 100 to 400")
        r = ConsoleReporter(); changed = scaling.apply(p, r, size); _fail_if(r)
        if changed: print("Close and reopen programs and plugins to see the new size.")
    print(scaling.words(p))

def cmd_wineasio(a):
    """WineASIO: an ASIO driver over JACK/PipeWire, off until asked for."""
    from . import wineasio, winefixes
    p = _prefix()
    if a.action == "status":
        have = winefixes.has(p.build, wineasio.DLL) and winefixes.has(p.build, "x86_64-unix/wineasio.dll.so")
        on = wineasio.registered(p) if p.exists else False
        print("WineASIO: " + ("on (ASIO programs list it as WineASIO)" if on else "off" if have else "not in this Wine build (vstenv wine-fixes install)"))
        d, _ = wineasio.pipewire_jack_dir()
        print("JACK library: " + (f"PipeWire's ({d})" if d else "the system's libjack.so.0 (a JACK server must be running, or install pipewire-jack)"))
        if p.exists:
            vals = wineasio.settings(p)
            for name, (_, default, _, _, what) in wineasio.SETTINGS.items():
                print(f"  {name:<17} {vals[name]:<5} {what}" + ("" if vals[name] == default else f" (default {default})"))
            print(f"Change one: {APP_NAME} wineasio set <name> <value>   or the window: {APP_NAME} wineasio settings")
        if have and not on: print(f"Turn it on: {APP_NAME} wineasio enable")
        return
    if a.action == "set":
        if not a.name or a.value is None: sys.exit(f"usage: {APP_NAME} wineasio set <{'|'.join(wineasio.SETTINGS)}> <value>")
        try: v = wineasio.set_setting(p, a.name, a.value)
        except (ValueError, RuntimeError) as e: sys.exit(str(e))
        print(f"{a.name} = {v} (used the next time a program opens the driver)"); return
    if a.action == "settings":
        from . import wineasio_gui
        sys.exit(wineasio_gui.run(p))
    r = ConsoleReporter()
    if a.action == "enable": wineasio.register(p, r)
    else: wineasio.unregister(p, r)
    _fail_if(r)

def cmd_helpers(a):
    """Vendor helpers and loaded plugins that keep a vendor's files in use, so its
    update fails ("access denied", "files in use"); `close` stops the helpers."""
    from . import inuse
    p = _prefix(); r = ConsoleReporter(); any_ = False
    for v in vendors.all():
        h = inuse.holders(p, v)
        if not h: continue
        any_ = True
        if a.action == "close" and h.helpers: inuse.close_helpers(p, h, r)
        elif h.helpers: print(f"{v.name}: helper running: {', '.join(h.helper_names())}")
        if h.plugins: print(f"{v.name}: loaded in a DAW (close it there): {', '.join(Path(x).stem for x in h.plugins)}")
    if not any_: print("Nothing holds a vendor's files: no vendor helper is running and no vendor plugin is loaded.")
    elif a.action != "close": print(f"Stop the helpers with: {APP_NAME} helpers close (plugins in a DAW are left alone)")

def cmd_device_access(a):
    """USB devices (NI controllers, the eLicenser key) whose device files this user cannot open."""
    from . import devaccess
    kinds = [devaccess.kind(a.kind)] if a.kind else list(devaccess.KINDS)
    if a.action == "enable":
        if not a.kind:
            st = devaccess.status(); kinds = [k for k in kinds if devaccess.blocked(k, st[k.id])]
            if not kinds: print("Every plugged-in device can be opened already."); return
        failed = False
        for k in kinds:
            ok, msg = devaccess.enable(k); print(f"{k.who}: {msg}"); failed |= not ok
        if failed: raise SystemExit(1)
        return
    st = devaccess.status()
    for k in kinds:
        s = st[k.id]
        for n in s["nodes"]: print(f"  {n.path:<22} {'ok' if n.usable else 'NO ACCESS'}  {n.name}")
        ok, line = devaccess.summary(k, s); print(f"{k.who}: {line}")
        if not ok and not s["rule"]: print(f"  Allow it with: {APP_NAME} device-access enable {k.id} (asks for your password once)")

def cmd_flatpak_daw(a):
    """DAWs installed as Flatpaks: which there are, allow one to use the bridged plugins, take it back."""
    from . import flatpakdaws
    daws = flatpakdaws.found(a.id or "")       # an id names any Flatpak, also one the app does not take for a DAW
    if a.action == "list":
        if not daws: print("No DAW installed as a Flatpak was found.")
        for d in daws: print(f"  {d.id:<32} {d.name}: {flatpakdaws.summary(d)[1]}")
        return
    d = next((x for x in daws if x.id == a.id), None)
    if d is None: raise SystemExit(f"Name one of these: {', '.join(x.id for x in daws) or '(no Flatpak DAW found)'}")
    if a.action == "allow": print(flatpakdaws.EXPLAIN.format(name=d.name) + "\n")
    ok, msg = (flatpakdaws.allow if a.action == "allow" else flatpakdaws.undo)(d); print(msg)
    if not ok: raise SystemExit(1)

def cmd_ni_access(a):
    """The 0.1.302 name of `device-access ... ni`."""
    a.kind = "ni"; cmd_device_access(a)

def cmd_winid(a):
    """This setup's own Windows install date: XLN Audio's computer code is made from it."""
    from . import winid
    p = _prefix()
    if a.action == "new":
        if not winid.shared(p): print("This setup already has its own Windows install date."); return
        rc = winid.set_own(p)
        if rc != 0: raise SystemExit(f"regedit exit {rc}")
        print("Done. Open the XLN Online Installer, sign in and authorize this computer again."); return
    ok, detail, _ = winid.status(p)
    print("shared with every Wine setup" if winid.shared(p) else "its own")
    if detail: print(detail)

def cmd_wedge(a):
    """The DirectComposition wedge: every dcomp GUI hangs until Wine restarts."""
    from . import wedge
    p = _prefix(); r = ConsoleReporter()
    if a.action == "clear":
        wedge.clear(p, r); return
    if wedge.probe_session(p) is False:
        print("The Wine session is wedged: no new program can open a window (a probe hung")
        print("waiting for the session's desktop). Run `vstenv wedge clear` (this closes")
        print("running Windows programs, a DAW's plugins included)."); return
    stuck = wedge.stuck_processes(p)
    if not stuck:
        print("No DirectComposition program is hung, and a new window can open."); return
    conclusive = wedge.detect(p)
    for pid in stuck:
        print(f"  pid {pid}: windowless, no CPU, dcomp.dll loaded")
    if conclusive:
        print("\nThis is the session wedge: every DirectComposition program stays hung")
        print("until the Wine session restarts. Run `vstenv wedge clear` (this closes")
        print("running Windows programs, a DAW's plugins included).")
    else:
        print("\nToo early to call it the session wedge -- a program that is still")
        print("starting looks the same. Re-run in a minute if it has not drawn a window.")

def cmd_products(a):
    p = _prefix()
    for v in vendors.all():
        if a.vendor and v.id != a.vendor: continue
        rows = v.products(p)
        if not rows: continue
        print(f"{v.name}:")
        w = max(len(x.name) for x in rows)
        for x in rows:
            flags = [x.kind or "?", "registered" if x.registered else "NOT REGISTERED"]
            if x.licensed is not None: flags.append("licensed" if x.licensed else "no license")
            print(f"  {x.name.ljust(w)}  {x.version:8}  {', '.join(flags)}")

def _install_plugin_files(p, src, r) -> Path | None:
    """Plugins without an installer (an archive, a .vst3/.clap/.dll, a folder):
    copy them in. Returns an installer found in an archive instead, else None."""
    from . import plugfiles
    res = plugfiles.install(p, src, r)
    for n, why in res.skipped: print(f"  left out {n}: {why}")
    if res.installed:
        for fmt, t in res.installed: print(f"  {fmt}: {t}")
        return None
    if len(res.installers) == 1:
        print(f"  {src.name} holds no plugins but an installer: running {res.installers[0].name}")
        return res.installers[0]
    if res.installers:
        sys.exit(f"{src.name} holds several installers; run the one you want:\n" + "\n".join(f"  {APP_NAME} install '{x}'" for x in res.installers))
    sys.exit(f"no 64-bit Windows plugin (.vst3, .clap or VST2 .dll) or installer found in {src.name}")

def cmd_install(a):
    p = _prefix(); r = ConsoleReporter(); src = Path(a.installer)
    kind, v = ("program", None) if a.generic else vendors.classify_installer(src)
    # A vendor's package before plugin files: a Steinberg product is a zip too
    # (Cubase 16's was unpacked as a plugin archive and offered three installers)
    if not a.generic and kind == "program":
        from . import plugfiles
        if plugfiles.handles(src):
            src = _install_plugin_files(p, src, r)
            if src is None:
                if not a.no_sync: setup.after_change(p, r)
                return
            kind, v = vendors.classify_installer(src)
    if kind == "manager":
        print(f"  recognized: the {v.manager_name} installer")
        v.install_manager(p, src, r)
    elif kind == "product":
        print(f"  recognized: a {v.name} product installer")
        res = v.install_product(p, src, r, keep_trace=a.keep_trace)
        if res.get("failed"): sys.exit(f"  {res['name']}: not installed: {', '.join(res['failed'])} failed (see above)")   # a failure is a non-zero exit
        else: print(f"  {res['name']}: installed via {res['method']}")
    else:
        remedy = None
        if a.remedy:
            from . import remedies
            remedy = {}
            for kv in a.remedy:
                if "=" not in kv: sys.exit(f"--remedy takes key=value (have: {', '.join(remedies.KNOBS)})")
                k, v = kv.split("=", 1)
                if k not in remedies.KNOBS or v not in remedies.KNOBS[k]:
                    sys.exit(f"{k} can be {', '.join(remedies.KNOBS.get(k, ()))}; see: {APP_NAME} recipe --help")
                remedy[k] = v
        try:
            programs.install(p, src, r, remedy=remedy)
        except programs.InstallFailed as e:
            # Nothing was installed, so there is nothing to bridge or sync; the
            # environment pass would only make a failure look like a success.
            from . import remedies
            print(f"  {e}")
            for line in e.diagnosis: print(f"  {line}")
            if e.log: print(f"  its output: {e.log}")
            print("  Things to try (each re-runs it with one change):")
            for rid, lab, when, settings, suggested in remedies.options(e.tech, e.exit_code, e.log_tail()):
                print(f"    --remedy {' '.join(f'{k}={v}' for k, v in settings.items()):<24} {lab}{'  (fits this failure)' if suggested else ''}")
            print(f"  Share it: {APP_NAME} recipe share install {src.name} --failed --symptom \"...\"")
            raise SystemExit(1)
        if remedy:
            recipes.set_choice(p, "installs", src.name, **remedy)
            print(f"  kept for {src.name}: {remedies.label(remedy)}. Share it: {APP_NAME} recipe share install {src.name}")
    if not a.no_sync: setup.after_change(p, r)
    else: programs.reopen_stopped(p, r)

def cmd_sync(a):
    p = _prefix(); r = ConsoleReporter()
    res = yabridge.sync(p, r, extras=a.dirs); menu.sync(p, r)
    print(res["summary"])

def cmd_programs(a):
    p = _prefix(); rows = programs.installed(p)
    if not rows: print("no programs found in the prefix"); return
    w = max(len(x.name) for x in rows)
    for x in rows:
        print(f"  {x.name.ljust(w)}  {x.version:10}  {x.exe or '(uninstall only)'}")

def cmd_unmanaged(a):
    p = _prefix(); prog = programs.find(p, a.name)
    if not unmanaged.supported(prog):
        sys.exit(f"{prog.name} has no launcher, so there is no program to set this for")
    if a.state is None:
        print(f"{prog.name} ({unmanaged.exe_name(prog)}): "
              f"{'the window manager is kept away' if unmanaged.is_on(p, prog) else 'managed by the window manager'}")
        return
    on = a.state == "on"
    changed = unmanaged.set_for(p, prog, on)
    print(f"{prog.name}: {'the window manager is kept away' if on else 'handed back to the window manager'}"
          f"{'' if changed else ' (already)'}")
    if changed: print("Restart the program to see the change.")

def _recipe_target(p, kind: str, name: str):
    """(key the recipe is stored under, display name, program or None, exe path or None)."""
    if kind == "program":
        prog = programs.find(p, name)
        if not prog.exe: sys.exit(f"{prog.name} has no launcher, so there is nothing to set this for")
        exe = prog.exe.rsplit("\\", 1)[-1]
        return exe, prog.name, prog, p.to_host(prog.exe)
    if kind == "install":
        return Path(name).name, Path(name).name, None, None      # an installer file: its name is the key
    names = [b["name"] for b in yabridge.bridged(p)]
    hits = [n for n in names if n.lower() == name.lower()] or [n for n in names if name.lower() in n.lower()]
    if not hits: sys.exit(f"no bridged plugin matches '{name}' (see: {APP_NAME} plugins)")
    if len(hits) > 1: sys.exit(f"'{name}' matches several plugins: {', '.join(hits)}")
    return hits[0], hits[0], None, None

def cmd_recipe(a):
    p = _prefix()
    kind = {"program": "programs", "plugin": "plugins", "install": "installs"}.get(a.kind, a.kind)
    if a.action == "list":
        lines = recipes.in_effect(p)
        print("\n".join(lines) if lines else "no recipes in effect: everything runs with what the app detected")
        return
    if a.action == "update":
        recipes.update(ConsoleReporter()); return
    if a.action == "signin":
        try:
            if a.email:
                r = library.email_start(a.email, a.as_name or "")
                print(f"A six-digit code is on its way to {a.email}. It works once, for {r.get('minutes', 15)} minutes.")
                who = library.email_finish(r["request"], r.get("devCode") or input("The code: "))
            else:
                if library.sign_in_ways()["email"]: print(f"(no Google account? {APP_NAME} recipe signin --email you@example.org)")
                who = library.sign_in()
        except library.LibraryError as e: sys.exit(str(e))
        print(f"signed in to the library as {who.get('name', '?')}"); return
    if a.action == "signout":
        library.sign_out(); print("signed out of the library"); return
    if not a.kind or not a.name: sys.exit(f"usage: {APP_NAME} recipe {a.action} program|plugin <name> ...")
    key, label, prog, exe_path = _recipe_target(p, a.kind, a.name)
    if a.action == "show":
        for knob, (v, who) in recipes.effective(p, kind, key).items():
            print(f"{label}: {knob} = {v} ({'your choice' if who == 'you' else 'from a recipe' if who == 'recipe' else 'detected'})")
        entry = recipes.offered_for(kind, key)
        if entry:
            print(f"shared by {entry.get('by', 'a player')}: {recipes.settings_text(recipes.offered_settings(kind, key))} ({recipes.tally_text(entry.get('helped', 0), entry.get('failed', 0))})"
                  + ("; in use" if recipes.using_offered(p, kind, key) else f"; not used unless you run: {APP_NAME} recipe use {a.kind} \"{a.name}\""))
        lines = recipes.tried_lines(p, kind, key) if kind != "installs" else []
        if lines: print("tried so far:\n" + "\n".join("  " + l for l in lines))
        return
    if a.action == "use":
        try: cur = recipes.use_offered(p, kind, key)
        except ValueError as e: sys.exit(f"{label}: {e}")
        said = recipes.settings_text({k: v for k, v in cur.items() if k in recipes.KNOBS[kind]})
        if kind == "programs": recipes.apply_program(p, key, cur, ConsoleReporter(), exe_path); print(f"{label}: {said}. Restart it to see the change.")
        elif kind == "installs": print(f"{label}: {said}. Used the next time this file is installed.")
        else: setup.after_change(p, ConsoleReporter(), force=True); print(f"{label}: {said}. Reload the plugin in your DAW to see the change.")
        return
    if a.action in ("helped", "undo"):
        if kind == "installs" or not recipes.tried(p, kind, key): sys.exit(f"{label}: nothing has been tried yet")
        last = recipes.change_text(recipes.tried(p, kind, key)[-1])
        if a.action == "helped":
            recipes.set_verdict(p, kind, key, -1, "helped"); print(f"{label}: noted that this helped: {last}"); return
        cur = recipes.undo_try(p, kind, key)
        if kind == "programs": recipes.apply_program(p, key, cur, ConsoleReporter(), exe_path)
        else: setup.after_change(p, ConsoleReporter(), force=True)
        print(f"{label}: put back and noted as not helping: {last}"); return
    if a.action == "reset":
        changed = recipes.reset(p, kind, key)
        if kind == "programs": recipes.apply_program(p, key, {}, ConsoleReporter(), exe_path)
        elif kind == "plugins": setup.after_change(p, ConsoleReporter(), force=True)
        print(f"{label}: back to what the app detects{'' if changed else ' (nothing was set)'}"); return
    if a.action == "set":
        settings = {}
        for kv in a.settings:
            if "=" not in kv: sys.exit(f"settings look like rendering=wine (have: {', '.join(recipes.KNOBS[kind])})")
            k, v = kv.split("=", 1); settings[k] = v
        try: cur = recipes.set_choice(p, kind, key, **settings)
        except ValueError as e: sys.exit(str(e))
        said = ", ".join(f"{k}={v}" for k, v in cur.items()) or "back to detected"
        if kind == "programs":
            recipes.apply_program(p, key, cur, ConsoleReporter(), exe_path)
            print(f"{label}: {said}. Restart it to see the change.")
        elif kind == "installs":
            print(f"{label}: {said}. Used the next time this file is installed.")
        else:
            setup.after_change(p, ConsoleReporter(), force=True)
            print(f"{label}: {said}. Reload the plugin in your DAW to see the change.")
        return
    if a.action == "share":
        settings = {k: v for k, (v, who) in recipes.effective(p, kind, key).items() if who == "you"}
        if a.failed:
            # Nothing worked: that is a report for a person, on GitHub, not a recipe
            url = recipes.share_url(p, kind, key, settings, a.symptom or "", prog.version if prog else None, worked=False,
                                    history=(recipes.tried_lines(p, kind, key)[-10:] if kind != "installs" else None))
            print("Open this link to send the report in (nothing is sent until you press Submit there):\n" + url)
            return
        if not settings: sys.exit(f"{label}: nothing to share -- every setting is still what the app detected")
        if not a.symptom: sys.exit("say what was wrong: --symptom \"...\"")
        if not library.signed_in(): print("your browser is opening Google's sign-in page; choose an account there and come back")
        try: r = library.share(kind, key, settings, a.symptom, prog.version if prog else None, recipes.environment(p))
        except library.LibraryError as e: sys.exit(str(e))
        print(f"{label}: " + ("the library already had this recipe, and now knows it helped you too" if r.get("same")
                              else "shared; within a day it is offered to everyone who has it"))
        recipes.update()
        return
    if a.action == "vote":
        entry = recipes.offered_for(kind, key)
        if not entry: sys.exit(f"{label}: the library has no recipe for it")
        if not a.settings or a.settings[0] not in ("helped", "failed"): sys.exit(f"usage: {APP_NAME} recipe vote {a.kind} \"{a.name}\" helped|failed")
        try: r = library.vote(entry["id"], a.settings[0] == "helped", recipes.environment(p))
        except library.LibraryError as e: sys.exit(str(e))
        print(f"{label}: noted; " + recipes.tally_text(r.get("helped", 0), r.get("failed", 0)))
        return

def cmd_run(a):
    p = _prefix(); r = ConsoleReporter()
    prog = programs.find(p, a.name)
    if _wine_needs_restart(p, prog.name): sys.exit(1)
    try: proc = programs.run(p, prog, r)
    except RuntimeError as e:
        if not sys.stdin.isatty():             # a desktop-menu launch: nobody reads stderr
            from . import host
            host.notify(f"{prog.name} was not opened", str(e))
        sys.exit(str(e))
    if a.wait:
        proc.wait(); setup.after_change(p, r)           # the program may have installed plugins
    elif getattr(proc, "vstenv_watch", None) is not None:
        proc.vstenv_watch.join()     # the vendor is observing the program (e.g. rescuing
                                     # its installs); exiting now would kill that thread
        setup.after_change(p, r)     # it may have installed something: bridge and sync
    else:
        # A desktop-menu launch. Stay with the program, quietly: it may install
        # plugins through a service of its own while it is open (Softube
        # Central), and they are bridged as they appear, then once more at exit.
        from . import storenotice, host
        if storenotice.is_store(prog) and storenotice.wanted(prog.name):
            host.notify(storenotice.heading(prog.name), storenotice.body(prog.name, from_menu=True))
        _join_window_watch(proc)
        programs.watch_plugins(p, proc, lambda: setup.after_change(p, r))
        setup.after_change(p, r)
        setup.catch_up_logged(p, f"{prog.name} closed")     # updated, window not opened since: its Wine fixes
    w = getattr(proc, "vstenv_inuse_watch", None)
    if w is not None: w.join(3600)   # a manager that closed to update itself: its installer may still be blocked

def _wine_needs_restart(p, name: str, trouble=None, notify=None, open_app=None) -> bool:
    """Before a launch: a Wine session on another screen, or one that opens no new
    windows, would show the program cut off or not at all (wedge.trouble). Then say
    so, open the app (its banner has the Restart Wine button) and do not launch."""
    from . import wedge, host
    msg = (trouble or wedge.trouble)(p)
    if not msg: return False
    print(msg, file=sys.stderr)
    (notify or host.notify)(f"{name} was not opened: Wine needs a restart",
                            f"{msg} Click Restart Wine at the top of VST Environment, then open {name} again.")
    (open_app or _open_app)()
    return True

def _open_app():
    import subprocess
    from . import host, APP_ID
    cmd = ["flatpak", "run", APP_ID] if Path("/.flatpak-info").exists() else [sys.executable, "-m", "vstenv.gui"]
    try: subprocess.Popen(host.wrap(cmd) if host.in_flatpak() else cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError: pass

def _join_window_watch(proc, seconds=300.0):
    """Wait for the window watcher programs.run attached (it fixes a window the WM
    maximized on sight, then hands a link scheme the program registers on its
    first run to the desktop, launchwait.SCHEME_CHECKS); the thread is a daemon,
    so exiting would kill it. It ends early when the program closes."""
    w = getattr(proc, "vstenv_window_watch", None)
    if w is not None: w.join(seconds)

def cmd_uninstall(a):
    """A program's own uninstaller; for a vendor product without one (an NI
    application or library), the vendor module's removal. Both, in that order,
    when a product has an uninstaller but leaves things its manager still sees."""
    p = _prefix(); r = ConsoleReporter()
    try: prog = programs.find(p, a.name)
    except LookupError: prog = None
    plans = []
    for v in vendors.all():
        if not vendors.can_remove(v): continue
        names = [x.name for x in v.products(p)] + ([prog.name] if prog else [])
        hit = next((n for n in names if n.lower() == a.name.lower()), None) or (prog.name if prog else None)
        if hit and (plan := v.removal_plan(p, hit)) is not None: plans.append((v, hit, plan))
    if prog is None and not plans: sys.exit(f"nothing installed matches '{a.name}' (vstenv programs and vstenv products list them)")
    # Part of a name is enough to find a program, so say which one before it is gone.
    # Asked only at a terminal: a script (no terminal) or --yes goes straight on.
    what = prog.name if prog is not None else plans[0][1]
    if not a.yes and sys.stdin.isatty():
        if input(f"Uninstall {what}? Type 'yes' to go ahead: ").strip().lower() != "yes": sys.exit("nothing was changed")
    if prog is not None and prog.uninstall: programs.uninstall(p, prog, r)
    for v, n, _plan in plans:
        if v.removal_plan(p, n) is not None: v.remove_product(p, n, r)
    if prog is not None and not prog.uninstall and not plans:
        sys.exit(f"{prog.name} did not register an uninstaller; delete its folder from the prefix by hand")
    if not a.no_sync: setup.after_change(p, r)

def cmd_remove_environment(a):
    from . import teardown
    b = wine.installed_build()
    p = wine.Prefix(paths.PREFIX, b) if b else None
    if not a.yes:
        print(f"This deletes {paths.DATA} (the Windows prefix with every program, plugin, library and sign-in in it,")
        print("and the app's Wine), its bridged plugins in your DAWs' folders, its menu and file manager entries.")
        if input("Type 'remove' to go ahead: ").strip() != "remove": sys.exit("nothing was changed")
    teardown.remove_environment(p, ConsoleReporter(), downloads=a.downloads)
    print(f"\nRemoved. Licences stay on your vendor accounts. Run {APP_NAME} setup (or open the app) to start fresh.")

def _pick_libraries(libs, a) -> set[str]:
    if a.all_libraries: return {l.id for l in libs}
    want = {str(Path(x).resolve()) for x in (a.library or [])}
    return {l.id for l in libs if l.path in want or l.id in (a.library or [])}

def cmd_copy(a):
    """Copy the environment to another computer: a file, or straight over SSH."""
    from . import transfer
    import getpass
    p = _prefix()
    libs = transfer.find_libraries(p.path, sizes=a.action == "libraries" or a.all_libraries or bool(a.library))
    if a.action == "libraries":
        if not libs: print("No sample libraries outside the environment: everything is inside it.")
        for l in libs: print(f"  {l.id}  {transfer.human(l.size):>9}  {l.path}  ({l.via})")
        if libs: print(f"\nTake them along with --library <id or path> (repeatable) or --all-libraries.")
        return
    chosen = _pick_libraries(libs, a)
    left = [l for l in libs if l.id not in chosen]
    print(transfer.LICENCE_WARNING)
    if left: print("\nNot taken along (point the vendor's app at them on the new computer): " + ", ".join(l.path for l in left))
    if not a.yes and input("\nType 'copy' to go ahead: ").strip() != "copy": sys.exit("nothing was copied")
    r = ConsoleReporter()
    if a.action == "file":
        if not a.dest: sys.exit("say where to write the copy: vstenv copy file <folder>")
        parts = transfer.export_archive(p, Path(a.dest), libs, chosen, r)
        print(f"\nWrote {parts[0]}" + (f" and {len(parts) - 1} more part(s) beside it: take them all" if len(parts) > 1 else ""))
        print(f"On the new computer: install the app, then {APP_NAME} import {parts[0].name} (or open the app: menu → Copy from another computer).")
    else:
        if not a.dest: sys.exit("say where to send the copy: vstenv copy ssh <user@computer>")
        pw = getpass.getpass(f"Password for {a.dest} (empty: use your SSH key): ") if a.ask_password else ""
        rm = transfer.Remote(a.dest, pw, a.port)
        transfer.send_ssh(p, rm, libs, chosen, r)
        print(f"\nSent. On the new computer, open the app (it offers to finish) or run: {APP_NAME} import")
    print("Do not use the plugins on this computer any more; remove the environment here once the new one works.")

def cmd_import(a):
    from . import transfer
    src = Path(a.source) if a.source else transfer.INCOMING
    man = transfer.read_manifest(src)
    print(f"Copy from {man.source_host}, {man.created}: {transfer.human(man.size)}, made by version {man.app_version}")
    dest = dict(x.split("=", 1) for x in a.library_dest or [])
    found = dict(x.split("=", 1) for x in a.library_found or [])
    for l in man.libraries:
        if l.get("copied"): print(f"  {l['id']}: {l['path']} → {dest.get(l['id']) or transfer.default_destination(l, man)}")
        else: print(f"  {l['id']}: {l['path']} (not in the copy){' → found at ' + found[l['id']] if l['id'] in found else ''}")
    if paths.PREFIX.exists(): print(f"The environment already here is set aside (renamed), not deleted.")
    if not a.yes and input("Type 'import' to go ahead: ").strip() != "import": sys.exit("nothing was changed")
    r = ConsoleReporter()
    res = transfer.import_copy(src, dest, found, r)
    _fail_if(r, "the import finished with failures")
    print("\nDone. Open the app; a vendor that checks the hardware may ask you to sign in once.")
    if res.get("aside"): print(f"The environment that was here is in {res['aside']}: delete it when you no longer need it.")
    for m in res.get("missing") or []: print(f"Drive {m}: that folder is not on this computer.")

def cmd_menu(a):
    p = _prefix(); r = ConsoleReporter()
    if a.action == "remove":
        from . import filemanager
        menu.remove_all(r); filemanager.remove(r)
    else:
        from . import filemanager
        menu.sync(p, r); filemanager.apply(r)

def cmd_doctor(a):
    p = _prefix() if wine.installed_build() else None
    bad = 0
    for c in doctor.run(p):
        mark = "✓" if c.ok else "✗"; bad += not c.ok
        line = f"  {mark} {c.name}" + (f"  ({c.detail})" if c.detail else "")
        if not c.ok and c.fix: line += f"\n      fix: {c.fix}"
        print(line)
    sys.exit(1 if bad else 0)

def cmd_status(a):
    p = _prefix(); print(yabridge.status(p))

def cmd_webview2(a):
    from . import webview2
    if a.action == "software-gl":
        p = _prefix()
        if a.value is None:
            print("on" if webview2.software_gl(p) else "off"); return
        r = ConsoleReporter(); done = webview2.set_software_gl(p, a.value == "on", r); _fail_if(r)
        if done: print(webview2.restart_note(done))
        return
    p = _prefix()
    if a.action == "status":
        st = webview2.status(p)
        print(f"WebView2 runtime: {'installed' if st['installed'] else 'not installed'}")
        if st["apps"]: print(f"  apps using it: {', '.join(st['apps'])}")
        return
    r = ConsoleReporter(); webview2.install(p, r); _fail_if(r)

def cmd_mono(a):
    from . import mono
    p = _prefix()
    if a.action == "status":
        st = mono.status(p); print(f"wine mono: {'installed' if st['installed'] else 'not installed'} (this wine wants {st['required']})"); return
    r = ConsoleReporter(); mono.install(p, r); _fail_if(r)

def cmd_wine_fixes(a):
    from . import winefixes
    b = wine.installed_build()
    if b is None: print("no wine build: run setup first"); sys.exit(1)
    if a.action == "status":
        st = winefixes.status(b); m = st["marker"] or {}
        print(f"patched DLLs: {', '.join(st['files']) if st['files'] else 'none'}" + (f" (from {m.get('source', '?')}, {m.get('installed', '?')})" if st["files"] else ""))
        if st["missing"]: print(f"missing: {', '.join(st['missing'])} -- vstenv wine-fixes install")
        return
    r = ConsoleReporter()
    from . import wineasio
    if a.action == "remove":
        winefixes.remove(b, r); wineasio.unregister(wine.Prefix(paths.PREFIX, b), r)
    elif wineasio.DLL in winefixes.install(b, r, force=a.force):
        wineasio.refresh(wine.Prefix(paths.PREFIX, b), r)    # new files: an existing registration gets them
    _fail_if(r)

def cmd_dxvk(a):
    from . import dxvk
    p = _prefix()
    if a.action == "status":
        st = dxvk.status(p)
        print(f"vulkan: {'yes' if st['vulkan_ok'] else 'no'} — {st['vulkan']}")
        print(f"dxvk:   {st['version'] + ' installed' if st['installed'] else 'not installed'} (wanted {st['wanted']})")
        return
    r = ConsoleReporter()
    if a.action == "remove": dxvk.uninstall(p, r)
    else: dxvk.install(p, r, force=a.force)

def cmd_prefixes(a):
    p = _prefix()
    ports = tuple(x for v in vendors.all() for x in v.daemon_ports)
    print(prefixes.report(p, ports, yabridge.status(p)))

def cmd_url_handlers(a):
    from . import urlschemes
    p = _prefix(); r = ConsoleReporter()
    pairs = urlschemes.all_schemes(p)
    if not pairs: print("no vendor module declares a URL scheme"); return
    for v, s in pairs:
        if a.action == "status":
            st = urlschemes.status(s)
            print(f"{s.scheme}:// ({v.name}): {'ok' if st['ok'] else ('handled by ' + st['default'] if st['foreign'] else 'not registered')}")
        elif a.action == "unregister": urlschemes.unregister(s, r)
        else: urlschemes.register(p, s, r)

def cmd_report(a):
    from . import report
    b = wine.installed_build(); p = wine.Prefix(paths.PREFIX, b) if b else None
    if a.summary_only: print(report.summary(p)); return
    dest = report.write_bundle(Path(a.output) if a.output else None, p)
    print(f"wrote {dest}\nIt contains a summary and this app's logs, with serials, licence tokens and your home directory removed.")

def cmd_rescue(a):
    p = _prefix(); r = ConsoleReporter(); res = []
    for v in vendors.all(): res += v.rescue_installs(p, r)
    if not res: print("nothing to finish (no stalled or staged install found)")
    else:
        for x in res: print(f"  {x.get('name')}: {x.get('method')}")
        setup.after_change(p, r)

def cmd_finish_installs(a):
    p = _prefix(); r = ConsoleReporter(); res = []
    if not any(v.staged_installs(p) for v in vendors.all()): print("no interrupted installs found"); return
    for v in vendors.all(): res += v.finish_installs(p, r)
    for x in res: print(f"  {x['name']}: finished via {x['method']}")
    if not a.no_sync: setup.after_change(p, r)
    _fail_if(r)

def cmd_changelog(a):
    from . import changelog
    rels = changelog.releases()
    print(changelog.as_text(rels[:a.n] if a.n else rels), end="")

def cmd_after_daw(a):
    from . import afterdaw
    if wine.installed_build() is None: return
    p = _prefix()
    if not p.exists: return
    try: print(afterdaw.run(p, a.since, a.by))
    finally: print(setup.catch_up_logged(p, f"{a.by or 'the DAW'} closed"))   # updated, window not opened since: its Wine fixes

def cmd_snapshot(a):
    """Started by the plugin load watcher (diag.py): the plugin's next start is traced, and while
    its host is still there, what it waits on is kept for the failure report."""
    from . import compat, diag
    if wine.installed_build() is None: return
    p = _prefix()
    if not p.exists: return
    if a.plugin:
        diag.arm_trace(a.plugin)
        name = compat._name(a.plugin, a.format) if a.format in ("VST2", "VST3", "CLAP") else Path(a.plugin).stem
        if not a.gone and a.pid:
            f = diag.save_snapshot(p, a.format, name, {a.pid}, f"{a.format} still not loaded {diag.STUCK_AFTER} s after its host started")
            print(f or "could not be kept")
    elif a.pid:
        print(diag.snapshot(p, {a.pid}), end="")

def cmd_updates(a):
    from . import checkin, selfupdate, __version__
    state = getattr(a, "state", None)
    if state in ("on", "off"): checkin.set_enabled(state == "on")
    if state in ("check", "install"):
        if not checkin.enabled(): sys.exit(f"the update check is off: {APP_NAME} updates on")
        st = checkin._state(); st.pop("day", None)       # ask now, not tomorrow
        try: paths.write_atomic(checkin.STATE, __import__("json").dumps(st))
        except OSError: pass
        checkin.check_in()
        latest, url = checkin.latest()
        if not checkin.update_available(): print(f"{__version__} is the newest" + (f" ({latest} is the newest known)" if latest else "")); return
        print(f"{latest} is out (this is {__version__}): {url}")
        if state == "check": return
        if not selfupdate.can_install(): sys.exit("not a Flatpak install: get it from the release page above")
        ok, out = selfupdate.install(); print(out)
        on_disk = selfupdate.installed_version()
        if not (ok and on_disk and not checkin.is_newer(latest, on_disk)): sys.exit(f"{latest} was not installed")
        print(f"{latest} is installed; it is used once {APP_NAME} starts again"); return
    if checkin.enabled(): print("on: once a day the app asks the community library whether a newer version is out (it sends its version, "
                                f"your distribution's name '{checkin.distro()}', and a random number made once here, which also counts this computer)")
    else: print("off: the app does not look for updates, and this computer is not counted"
                + (f" ({checkin.ENV_OFF} or {checkin.OLD_ENV_OFF} is set)" if not (checkin.OFF.exists() or checkin.OLD_OFF.exists()) else ""))

def cmd_scripts(a):
    from . import checkin, psscripts
    if a.action in ("on", "off"):
        if a.action == "on" and not checkin.enabled(): sys.exit(f"the update check is off, and sending rides on it: {APP_NAME} updates on")
        psscripts.set_enabled(a.action == "on")
        print("on: new ones are sent when the app starts" if psscripts.enabled() else "off: nothing is sent unless you send it"); return
    p = _prefix(); items = psscripts.unsent(p)[:psscripts.MAX_SEND]
    print(psscripts.preview(items))
    if a.action == "send" and items:
        try: print(f"\nsent: {psscripts.send(p, items)}")
        except RuntimeError as e: sys.exit(f"not sent: {e}")
    elif items: print(f"\nnot sent; to send them: {APP_NAME} scripts send")

def cmd_questions(a):
    from . import checkin, questions
    if a.action in ("on", "off"):
        if a.action == "on" and not checkin.enabled(): sys.exit(f"the update check is off, and questions ride on it: {APP_NAME} updates on")
        questions.set_enabled(a.action == "on")
        print("on: a question about a problem reported from here is shown in the window" if questions.enabled() else "off: nothing is asked"); return
    qs = questions.fetch(force=True)
    if a.action == "show":
        if not questions.enabled(): print(f"off: nothing is asked ({APP_NAME} questions on)"); return
        print("\n\n".join(f"{i}. {q['name']} ({q['format']}):\n{q['question']}" for i, q in enumerate(qs, 1)) or "no question is waiting")
        if qs: print(f"\nTo answer the first: {APP_NAME} questions answer \"your words\"   or, to say no: {APP_NAME} questions decline")
        return
    if not qs: sys.exit("no question is waiting")
    try: questions.answer(qs[0]["id"], " ".join(a.text), declined=a.action == "decline")
    except RuntimeError as e: sys.exit(f"not sent: {e}")
    print("sent, thank you" if a.action == "answer" else "all right, it will not come back")

def cmd_compat(a):
    from . import checkin, compat
    if a.action in ("on", "off"):
        if a.action == "on" and not checkin.enabled(): sys.exit(f"the update check is off, and the report rides on it: {APP_NAME} updates on")
        compat.set_enabled(a.action == "on")
    if a.action in ("logs-on", "logs-off"):
        if a.action == "logs-on" and not checkin.enabled(): sys.exit(f"the update check is off, and sending rides on it: {APP_NAME} updates on")
        compat.set_logs_enabled(a.action == "logs-on")
    if a.action == "show": print(compat.preview(_prefix())); return
    if a.action == "send":
        if not compat.enabled(): sys.exit(f"the report is off: {APP_NAME} compat on")
        p = _prefix(); checkin.check_in()
        print("sent" if compat.report(p) else "nothing sent: already sent today, unchanged this week, or the library did not answer"); return
    print("on: once a day, which of your plugins and vendor apps work is shared (see it: " + f"{APP_NAME} compat show)" if compat.enabled()
          else f"off: nothing about your plugins or apps is shared (see what would be: {APP_NAME} compat show)")
    print("logs: the log of what crashes or will not open is sent to us" if compat.logs_enabled() else f"logs: not sent by themselves (to turn that on: {APP_NAME} compat logs-on)")

def main(argv=None):
    ap = argparse.ArgumentParser(prog=APP_NAME, description="A managed environment for Windows audio plugins on Linux: vendor managers, their products, and VST bridging — without touching Wine yourself.")
    ap.add_argument("--version", action="version", version=__version__)
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("setup", help="create the prefix, install every prerequisite and vendor fix (idempotent)")
    s.add_argument("--installer", help="a vendor manager's installer (e.g. Native-Access-latest.exe) to install as part of setup"); s.set_defaults(f=cmd_setup)
    sp.add_parser("vendors", help="list the vendor modules and their managers").set_defaults(f=cmd_vendors)
    s = sp.add_parser("manager", help="a vendor's manager application: install <file> | launch | repair | status | apply-pending-update")
    s.add_argument("vendor"); s.add_argument("action", choices=["install", "launch", "repair", "status", "apply-pending-update"]); s.add_argument("file", nargs="?")
    s.add_argument("--wait", action="store_true", help="launch: wait for it to exit, then finish installs and bridge"); s.add_argument("args", nargs="*"); s.set_defaults(f=cmd_manager)
    s = sp.add_parser("products", help="list what the vendors' managers installed"); s.add_argument("--vendor"); s.set_defaults(f=cmd_products)
    s = sp.add_parser("install", help="install any downloaded Windows installer, or plugins without one (a .zip, .vst3, .clap or VST2 .dll): a vendor's manager or product is recognized and installed with its fixes, anything else runs as a plain installer")
    s.add_argument("installer"); s.add_argument("--generic", action="store_true", help="run it interactively even if a vendor module recognises it")
    s.add_argument("--remedy", nargs="+", metavar="KEY=VALUE", help="run it with a remedy: silent=on, winver=win8, rendering=wine|gdi, disable_dll=netprofm, as_program=on")
    s.add_argument("--keep-trace", action="store_true"); s.add_argument("--no-sync", action="store_true"); s.set_defaults(f=cmd_install)
    s = sp.add_parser("sync", help="bridge the prefix's plugins to Linux DAWs with yabridge and refresh the menu"); s.add_argument("dirs", nargs="*", help="extra plugin directories"); s.set_defaults(f=cmd_sync)
    sp.add_parser("programs", help="list Windows programs installed in the prefix").set_defaults(f=cmd_programs)
    s = sp.add_parser("recipe", help="try, keep and share the settings a program or plugin can be given (rendering, window manager, browser)",
                      description=f"{recipes.UNNECESSARY}\n\nSettings: " + "; ".join(f"{k}: {', '.join(v)}" for k, v in recipes.KNOBS['programs'].items())
                                  + "\n\n" + "\n".join(f"rendering={k}: {v}" for k, v in recipes.RENDERING_TEXT.items()),
                      formatter_class=argparse.RawDescriptionHelpFormatter)
    s.add_argument("action", choices=["list", "show", "set", "reset", "helped", "undo", "use", "share", "vote", "update", "signin", "signout"])
    s.add_argument("kind", nargs="?", choices=["program", "plugin", "install"])
    s.add_argument("name", nargs="?", help="program name (or part of it), a bridged plugin's file name, or an installer's file name")
    s.add_argument("settings", nargs="*", help="for set: rendering=wine wm_away=on hide_wine=on winver=win11 audio_helpers=on (a plugin: dpi_aware=on); for an install: silent=on winver=win8 ...")
    s.add_argument("--symptom", help="for share: what was wrong, in a sentence")
    s.add_argument("--email", help="for signin: sign in with a code mailed to this address, without a Google account")
    s.add_argument("--as-name", help="for signin --email, the first time: the name shown on what you share (as a first name and an initial)")
    s.add_argument("--failed", action="store_true", help="for share: nothing helped; opens a report on GitHub instead of sharing a recipe")
    s.set_defaults(f=cmd_recipe)
    s = sp.add_parser("changelog", help="what changed in each version, newest first (the app's ☰ → Change Log)")
    s.add_argument("-n", type=int, default=0, help="only the newest N versions"); s.set_defaults(f=cmd_changelog)
    s = sp.add_parser("updates", help="the once-a-day check for a newer version (on unless turned off; it also counts this computer): on | off | check | install")
    s.add_argument("state", nargs="?", choices=["on", "off", "check", "install"], help="omit to show the current setting"); s.set_defaults(f=cmd_updates)
    s = sp.add_parser("after-daw", help="(started by the plugin host launcher when the program that loaded plugins closes) ask once whether they worked")
    s.add_argument("--since", type=float, required=True); s.add_argument("--by", default=""); s.set_defaults(f=cmd_after_daw)
    s = sp.add_parser("snapshot", help="(started by the plugin load watcher) what a stuck plugin host or program waits on: its windows, threads, DLLs, connections")
    s.add_argument("--pid", type=int, default=0); s.add_argument("--format", default="VST3", choices=["VST2", "VST3", "CLAP", "App"])
    s.add_argument("--plugin", default="", help="the plugin's path: keep the snapshot for its failure report and trace its next start")
    s.add_argument("--gone", action="store_true", help="its host has ended: only trace the next start"); s.set_defaults(f=cmd_snapshot)
    s = sp.add_parser("count", help="the old name of `updates`")
    s.add_argument("state", nargs="?", choices=["on", "off"]); s.set_defaults(f=cmd_updates)
    s = sp.add_parser("scripts", help="PowerShell scripts of Windows programs that this app did not understand: show | send | on | off (send new ones by itself)")
    s.add_argument("action", nargs="?", default="show", choices=["show", "send", "on", "off"]); s.set_defaults(f=cmd_scripts)
    s = sp.add_parser("questions", help="questions about a problem reported from here, and your answers: show | answer <text> | decline | on | off")
    s.add_argument("action", nargs="?", default="show", choices=["show", "answer", "decline", "on", "off"]); s.add_argument("text", nargs="*"); s.set_defaults(f=cmd_questions)
    s = sp.add_parser("compat", help="share which of your Windows plugins and vendor apps work, so others can see (off unless turned on)")
    s.add_argument("action", nargs="?", choices=["on", "off", "show", "send", "logs-on", "logs-off"],
                   help="omit to show the current setting; show: exactly what is sent; logs-on: also send the log of what crashes or will not open"); s.set_defaults(f=cmd_compat)
    s = sp.add_parser("unmanaged", help=f"{unmanaged.LABEL.lower()} for one program (menus that flash and close)",
                      description=unmanaged.EXPLAIN)
    s.add_argument("name", help="program name, or part of it")
    s.add_argument("state", nargs="?", choices=["on", "off"], help="omit to show the current setting")
    s.set_defaults(f=cmd_unmanaged)
    s = sp.add_parser("run", help="start an installed program (name or part of it)"); s.add_argument("name"); s.add_argument("--wait", action="store_true"); s.set_defaults(f=cmd_run)
    s = sp.add_parser("uninstall", help="uninstall a program (its own uninstaller) or a vendor product without one (an NI application or library)"); s.add_argument("name"); s.add_argument("--no-sync", action="store_true"); s.add_argument("--yes", action="store_true", help="do not ask"); s.set_defaults(f=cmd_uninstall)
    s = sp.add_parser("remove-environment", help="delete the prefix and everything setup made (bridged plugins, menu and file manager entries, URL handlers), so the next start sets up fresh")
    s.add_argument("--downloads", action="store_true", help="also delete the cached downloads (~/.cache/vstenv)"); s.add_argument("--yes", action="store_true", help="do not ask"); s.set_defaults(f=cmd_remove_environment)
    s = sp.add_parser("copy", help="copy the environment to another computer: libraries (list sample libraries outside it) | file <folder> | ssh <user@computer>")
    s.add_argument("action", choices=["libraries", "file", "ssh"]); s.add_argument("dest", nargs="?")
    s.add_argument("--library", action="append", help="take this library along (id or path from 'copy libraries'); repeatable")
    s.add_argument("--all-libraries", action="store_true"); s.add_argument("--port", type=int)
    s.add_argument("--ask-password", action="store_true", help="ask for the other computer's password instead of using an SSH key")
    s.add_argument("--yes", action="store_true", help="skip the licence confirmation"); s.set_defaults(f=cmd_copy)
    s = sp.add_parser("import", help="bring in a copy from another computer (an archive, or the copy sent over SSH when no file is given)")
    s.add_argument("source", nargs="?"); s.add_argument("--library-dest", action="append", metavar="ID=PATH", help="where a library taken along goes")
    s.add_argument("--library-found", action="append", metavar="ID=PATH", help="where a library not in the copy is on this computer")
    s.add_argument("--yes", action="store_true"); s.set_defaults(f=cmd_import)
    s = sp.add_parser("menu", help="desktop menu entries for the prefix's programs, and the file manager's \"Install with VST Environment\""); s.add_argument("action", nargs="?", default="update", choices=["update", "remove"]); s.set_defaults(f=cmd_menu)
    sp.add_parser("doctor", help="check every fix and prerequisite").set_defaults(f=cmd_doctor)
    sp.add_parser("status", help="yabridge status").set_defaults(f=cmd_status)
    s = sp.add_parser("mono", help=".NET runtime (Wine Mono) for programs that need it: install | status")
    s.add_argument("action", nargs="?", default="install", choices=["install", "status"]); s.set_defaults(f=cmd_mono)
    s = sp.add_parser("webview2", help="Microsoft WebView2 runtime for embedded-Edge apps (SINE, Audio Modeling): install | status")
    s.add_argument("action", nargs="?", default="install", choices=["install", "status", "software-gl"])
    s.add_argument("value", nargs="?", choices=["on", "off"], help="for software-gl: switch it (omit to show)")
    s.set_defaults(f=cmd_webview2)
    s = sp.add_parser("wine-fixes", help="patched Wine DLLs this app ships (DirectComposition for Steinberg): install | status | remove")
    s.add_argument("action", nargs="?", default="install", choices=["install", "status", "remove"]); s.add_argument("--force", action="store_true"); s.set_defaults(f=cmd_wine_fixes)
    s = sp.add_parser("wineasio", help="an ASIO driver over JACK/PipeWire for ASIO-only programs that need low latency (Cubase): status | enable | disable | set <name> <value> | settings (a window)")
    s.add_argument("action", nargs="?", default="status", choices=["status", "enable", "disable", "set", "settings"])
    s.add_argument("name", nargs="?", help="for set: inputs, outputs, buffer, fixed-buffer, connect-hardware, autostart-jack"); s.add_argument("value", nargs="?")
    s.set_defaults(f=cmd_wineasio)
    s = sp.add_parser("dxvk", help="Direct3D on Vulkan for plugin GUIs that Wine draws wrong")
    s.add_argument("action", nargs="?", default="install", choices=["install", "remove", "status"]); s.add_argument("--force", action="store_true"); s.set_defaults(f=cmd_dxvk)
    sp.add_parser("prefixes", help="which vstenv prefixes exist, who owns a vendor daemon, what yabridge points at").set_defaults(f=cmd_prefixes)
    s = sp.add_parser("url-handlers", help="desktop handlers for the vendors' sign-in callback links"); s.add_argument("action", nargs="?", default="register", choices=["register", "unregister", "status"]); s.set_defaults(f=cmd_url_handlers)
    s = sp.add_parser("report", help="write a diagnostic bundle to send with a bug report"); s.add_argument("-o", "--output"); s.add_argument("--summary-only", action="store_true"); s.set_defaults(f=cmd_report)
    s = sp.add_parser("size", help="how large Windows programs and plugins are drawn: auto (the desktop's scale) or a percentage"); s.add_argument("size", nargs="?"); s.set_defaults(f=cmd_size)
    s = sp.add_parser("ntsync", help="Wine's fast thread synchronization (kernel ntsync driver): show it, or turn it on"); s.add_argument("action", nargs="?", default="status", choices=["status", "enable"]); s.set_defaults(f=cmd_ntsync)
    s = sp.add_parser("helpers", help="what keeps a vendor's update from replacing its files: its helpers and loaded plugins; close stops the helpers"); s.add_argument("action", nargs="?", default="status", choices=["status", "close"]); s.set_defaults(f=cmd_helpers)
    s = sp.add_parser("flatpak-daw", help="DAWs installed as Flatpaks: list them, allow one to use your Windows plugins (experimental), or undo it"); s.add_argument("action", nargs="?", default="list", choices=["list", "allow", "undo"]); s.add_argument("id", nargs="?"); s.set_defaults(f=cmd_flatpak_daw)
    s = sp.add_parser("device-access", help="USB devices Wine cannot open (NI controllers, the eLicenser key): show them, or allow them (udev rule, asks for the password)"); s.add_argument("action", nargs="?", default="status", choices=["status", "enable"]); s.add_argument("kind", nargs="?", choices=["ni", "elicenser"]); s.set_defaults(f=cmd_device_access)
    s = sp.add_parser("ni-access", help="the same as device-access ... ni"); s.add_argument("action", nargs="?", default="status", choices=["status", "enable"]); s.set_defaults(f=cmd_ni_access)
    s = sp.add_parser("winid", help="this setup's own Windows install date (XLN Audio computer code): show it, or give it one"); s.add_argument("action", nargs="?", default="status", choices=["status", "new"]); s.set_defaults(f=cmd_winid)
    s = sp.add_parser("wedge", help="DirectComposition programs all hang windowless: show it, or restart the Wine session"); s.add_argument("action", nargs="?", default="status", choices=["status", "clear"]); s.set_defaults(f=cmd_wedge)
    sp.add_parser("rescue-install", help="an installer has stopped responding: stop it and finish the install from its payload").set_defaults(f=cmd_rescue)
    s = sp.add_parser("finish-installs", help="complete installs a vendor's manager started but did not finish"); s.add_argument("--no-sync", action="store_true"); s.set_defaults(f=cmd_finish_installs)
    a = ap.parse_args(argv); a.f(a)

if __name__ == "__main__": main()
