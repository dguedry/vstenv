"""The windows for copying the environment to another computer (transfer.py):
what to take, where to, the licence warning; and on the new computer, where
the libraries go."""
import threading
from pathlib import Path

from gi.repository import Adw, GLib, Gtk, Gio

from . import paths, transfer, wine


def ui(fn, *a):
    GLib.idle_add(lambda: (fn(*a), False)[1])

def _esc(s): return GLib.markup_escape_text(str(s))

def _pick_folder(win, title, cb, initial=None):
    d = Gtk.FileDialog(title=title)
    if initial and Path(initial).is_dir(): d.set_initial_folder(Gio.File.new_for_path(str(initial)))
    def on(dlg, res):
        try: f = dlg.select_folder_finish(res)
        except GLib.Error: return
        if f and f.get_path(): cb(Path(f.get_path()))
    d.select_folder(win, None, on)


class CopyDialog(Adw.Dialog):
    """Copy to another computer: libraries, file or SSH, the licence warning."""
    def __init__(self, win):
        super().__init__(title="Copy to another computer", content_width=620, content_height=700)
        self.win = win; self.libs = None; self.switches = {}; self.dest_dir = None; self.env_size = None
        tv = Adw.ToolbarView(); tv.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()

        g = Adw.PreferencesGroup(title="Before you copy", description=_esc(
            "Everything in the environment comes along: programs, plugins, the libraries inside it, sign-ins and "
            "activations. The new computer needs this app installed (the same version or newer).\n\n" + transfer.LICENCE_WARNING))
        self.understood = Adw.SwitchRow(title="I’ll use my plugins only on the new computer",
                                        subtitle="This computer shows a reminder afterwards, with a button to remove the environment here.")
        self.understood.connect("notify::active", lambda *_: self.update())
        g.add(self.understood); page.add(g)

        self.libgroup = Adw.PreferencesGroup(title="Sample libraries outside the environment")
        self.scan_row = Adw.ActionRow(title="Looking for libraries outside the environment…")
        self.scan_row.add_suffix(Gtk.Spinner(spinning=True, valign=Gtk.Align.CENTER))
        self.libgroup.add(self.scan_row); page.add(self.libgroup)

        g = Adw.PreferencesGroup(title="How to copy")
        self.to_file = Gtk.CheckButton(active=True); self.to_ssh = Gtk.CheckButton(group=self.to_file)
        self.file_row = Adw.ActionRow(title="Save to a file", subtitle="On a USB disk or another drive. Choose a folder.",
                                      activatable_widget=self.to_file)
        self.file_row.add_prefix(self.to_file)
        choose = Gtk.Button(label="Choose folder…", valign=Gtk.Align.CENTER); choose.connect("clicked", lambda *_: self.choose_folder())
        self.file_row.add_suffix(choose)
        ssh_row = Adw.ActionRow(title="Send over the network (SSH)",
                                subtitle="The new computer needs SSH turned on and rsync installed. If the copy is interrupted, "
                                         "sending again picks up where it stopped.", activatable_widget=self.to_ssh)
        ssh_row.add_prefix(self.to_ssh)
        self.host = Adw.EntryRow(title="User and computer on the new machine, like alex@studio-pc.local")
        self.pw = Adw.PasswordEntryRow(title="That user’s password (empty: use your SSH key)")
        for w in (self.to_file, self.to_ssh): w.connect("toggled", lambda *_: self.update())
        self.host.connect("changed", lambda *_: self.update())
        for row in (self.file_row, ssh_row, self.host, self.pw): g.add(row)
        page.add(g)
        tv.set_content(page)

        bar = Gtk.Box(spacing=12, margin_top=6, margin_bottom=12, margin_start=12, margin_end=12)
        self.size_label = Gtk.Label(label="Measuring…", hexpand=True, xalign=0, css_classes=["dim-label"])
        self.button = Gtk.Button(label="Copy", css_classes=["suggested-action"]); self.button.connect("clicked", lambda *_: self.go())
        bar.append(self.size_label); bar.append(self.button); tv.add_bottom_bar(bar)
        self.set_child(tv)
        self.update()
        threading.Thread(target=self.scan, daemon=True).start()

    def scan(self):
        try:
            libs = transfer.find_libraries(self.win.prefix.path)
            env = transfer.estimate([], set())
        except Exception as e:
            libs, env = [], None
            ui(lambda e=e: self.win.toast(f"Could not look for libraries: {e}"))      # e is unbound once the except block ends
        def show():
            self.libs = libs; self.env_size = env
            self.libgroup.remove(self.scan_row)
            if not libs:
                self.libgroup.set_description("None: every library is inside the environment and comes along.")
            else:
                self.libgroup.set_description("Libraries inside the environment always come along. These are elsewhere on this "
                                              "computer: turn on the ones to take. One left behind can be pointed at on the new computer.")
            for l in libs:
                row = Adw.SwitchRow(title=_esc(l.path), subtitle=_esc(f"{transfer.human(l.size)} · {l.via}"), active=True)
                row.connect("notify::active", lambda *_: self.update())
                self.switches[l.id] = row; self.libgroup.add(row)
            self.update()
        ui(show)

    def chosen(self) -> set[str]:
        return {lid for lid, row in self.switches.items() if row.get_active()}

    def total(self) -> int | None:
        if self.env_size is None or self.libs is None: return None
        return self.env_size + sum(l.size for l in self.libs if l.id in self.chosen())

    def choose_folder(self):
        def got(p):
            self.dest_dir = p; self.to_file.set_active(True)
            self.file_row.set_subtitle(_esc(f"Into {p}")); self.update()
        _pick_folder(self.win, "Where to save the copy", got, Path("/run/media") if Path("/run/media").is_dir() else Path.home())

    def update(self):
        ssh = self.to_ssh.get_active()
        self.host.set_visible(ssh); self.pw.set_visible(ssh)
        t = self.total()
        self.size_label.set_text("Measuring…" if t is None else f"About {transfer.human(t)} to copy")
        where = bool(self.host.get_text().strip()) if ssh else self.dest_dir is not None
        self.button.set_sensitive(self.understood.get_active() and t is not None and where)

    def go(self):
        libs, chosen = self.libs, self.chosen()
        p, win = self.win.prefix, self.win
        if self.to_ssh.get_active():
            rm = transfer.Remote(self.host.get_text().strip(), self.pw.get_text())
            title = f"Sending the environment to {rm.target}"
            work = lambda r: transfer.send_ssh(p, rm, libs, chosen, r)
            def said(res):
                return ("The copy is on the new computer.",
                        "Open the app there: it offers to finish bringing the copy in.")
        else:
            dest = self.dest_dir
            title = f"Copying the environment to {dest}"
            work = lambda r: transfer.export_archive(p, dest, libs, chosen, r)
            def said(parts):
                more = f" and {len(parts) - 1} more part(s) next to it (bring them all)" if len(parts) > 1 else ""
                return ("The copy is saved.",
                        f"{parts[0]}{more}.\n\nOn the new computer, install this app, then open the copy with it: "
                        "menu → Copy from another computer…")
        self.close()
        def done(res, err):
            win.update_copied_banner()
            if err or res is None: return
            head, body = said(res)
            d = Adw.AlertDialog(heading=head, body=body + "\n\nFrom now on use your plugins only on the new computer. "
                                "When it works, remove the environment here (menu → Remove the environment…).")
            d.add_response("ok", "OK"); d.present(win)
        win.run_bg(title, work, done)


class ImportDialog(Adw.Dialog):
    """On the new computer: where the libraries go, then bring the copy in."""
    def __init__(self, win, source: Path, man: transfer.Manifest, on_cancel=None):
        super().__init__(title="Copy from another computer", content_width=620, content_height=620)
        self.win, self.source, self.man, self.on_cancel, self.started = win, Path(source), man, on_cancel, False
        self.dest = {l["id"]: transfer.default_destination(l, man) for l in man.copied()}
        self.found = {}
        tv = Adw.ToolbarView(); tv.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        here = paths.PREFIX.exists()
        g = Adw.PreferencesGroup(title=_esc(f"From {man.source_host}"), description=_esc(
            f"Made {man.created} with version {man.app_version} of the app: {transfer.human(man.size)}.\n\n"
            "It brings every program, plugin, sign-in and activation along, and fits them to this computer "
            "(user name, folders, drive letters), then prepares Wine here and bridges the plugins to your DAWs. "
            "Use your plugins only here from now on, not on the old computer."
            + ("\n\nThe environment already on this computer is set aside (renamed), not deleted." if here else "")))
        page.add(g)
        if man.libraries:
            g = Adw.PreferencesGroup(title="Sample libraries")
            for l in man.libraries:
                row = Adw.ActionRow(title=_esc(l["path"]))
                b = Gtk.Button(valign=Gtk.Align.CENTER)
                if l.get("copied"):
                    row.set_subtitle(_esc(f"In the copy ({transfer.human(l.get('size', 0))}) · goes to {self.dest[l['id']]}"))
                    b.set_label("Change…")
                    b.connect("clicked", lambda _b, l=l, row=row: _pick_folder(self.win, "Where this library goes", lambda p, l=l, row=row: self.set_dest(l, row, p)))
                else:
                    row.set_subtitle("Not in the copy. If it is on this computer, show where; if not, its program asks later.")
                    b.set_label("Find…")
                    b.connect("clicked", lambda _b, l=l, row=row: _pick_folder(self.win, "Where this library is on this computer", lambda p, l=l, row=row: self.set_found(l, row, p)))
                row.add_suffix(b); g.add(row)
            page.add(g)
        tv.set_content(page)
        bar = Gtk.Box(spacing=8, margin_top=6, margin_bottom=12, margin_start=12, margin_end=12, halign=Gtk.Align.END)
        cancel = Gtk.Button(label="Not now"); cancel.connect("clicked", lambda *_: self.close())
        go = Gtk.Button(label="Bring it in", css_classes=["suggested-action"]); go.connect("clicked", lambda *_: self.go())
        bar.append(cancel); bar.append(go); tv.add_bottom_bar(bar)
        self.set_child(tv)
        self.connect("closed", lambda *_: (not self.started and self.on_cancel) and self.on_cancel())

    def set_dest(self, l, row, p: Path):
        d = p / Path(l["path"]).name if any(p.iterdir()) else p      # into an empty folder, or a new one inside
        self.dest[l["id"]] = str(d)
        row.set_subtitle(_esc(f"In the copy ({transfer.human(l.get('size', 0))}) · goes to {d}"))

    def set_found(self, l, row, p: Path):
        self.found[l["id"]] = str(p); row.set_subtitle(_esc(f"Not in the copy · found at {p}"))

    def go(self):
        self.started = True
        src, dest, found, win = self.source, dict(self.dest), dict(self.found), self.win
        self.close()
        def done(res, err):
            if err or res is None:
                win.update_copied_banner(); return
            b = wine.installed_build()
            if b: win.prefix = wine.Prefix(paths.PREFIX, b)
            body = "Everything is set up for this computer. A vendor that also checks the hardware may ask you to sign in once."
            if res.get("aside"): body += f"\n\nThe environment that was here is in {res['aside']}. Delete it when you no longer need it."
            if res.get("missing"): body += "\n\nNot on this computer: drive " + ", ".join(res["missing"]) + "."
            d = Adw.AlertDialog(heading="The copy is in", body=body); d.add_response("ok", "OK"); d.present(win)
            win.stack.set_visible_child_name("plugins")
        win.run_bg(f"Bringing in the copy from {self.man.source_host}", lambda r: transfer.import_copy(src, dest, found, r), done)


def open_import(win, source: Path | None = None, on_cancel=None):
    """Read a copy's manifest off the main thread, then ask."""
    if source is None and (transfer.INCOMING / transfer.MANIFEST).is_file(): source = transfer.INCOMING
    if source is None:
        d = Gtk.FileDialog(title="Open the copy (.vstenv)")
        f = Gtk.FileFilter(); f.set_name("Environment copies"); f.add_pattern("*.vstenv"); f.add_pattern("*.vstenv.*")
        store = Gio.ListStore.new(Gtk.FileFilter); store.append(f); d.set_filters(store)
        def on(dlg, res):
            try: g = dlg.open_finish(res)
            except GLib.Error: return
            if g and g.get_path(): open_import(win, Path(g.get_path()), on_cancel)
        d.open(win, None, on); return
    def work():
        try: man = transfer.read_manifest(source)
        except Exception as e:
            ui(lambda e=e: win.toast(str(e), 8)); return
        ui(lambda: ImportDialog(win, transfer._first_part(source) if not Path(source).is_dir() else source, man, on_cancel).present(win))
    threading.Thread(target=work, daemon=True).start()
