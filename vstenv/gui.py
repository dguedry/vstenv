"""GTK4 / libadwaita front end. Thin: every action calls the package."""
import os
import os, re, subprocess, sys, threading, time, traceback
from pathlib import Path
from . import gldriver
gldriver.prepare()          # before GTK opens the display
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Gio, Gdk, Pango
from . import __version__, APP_ID, APP_NAME, selfupdate, paths, wine, yabridge, doctor, programs, setup, vendors, menu, runtime, dcomp, unmanaged, recipes, webview2, plugfiles, library, downloadslib, checkin, compat, storenotice, psscripts, questions, winid, devaccess, winefixes, tellothers, flatpakdaws
from .progress import Reporter, OK, FAIL, SKIP, RUN
from .filtering import Filter

TITLE = "VST Environment"

def ui(fn, *a):
    """Run fn(*a) on the main loop."""
    GLib.idle_add(lambda: (fn(*a), False)[1])

class GuiReporter(Reporter):
    """Feeds a step list + log view on the main loop."""
    ICON = {OK: "emblem-ok-symbolic", FAIL: "dialog-error-symbolic", SKIP: "radio-symbolic", RUN: "content-loading-symbolic"}
    def __init__(self, group: Adw.PreferencesGroup, log: Gtk.TextBuffer, progress: Gtk.ProgressBar | None = None):
        super().__init__(); self.group, self.logbuf, self.bar = group, log, progress; self.rows = {}
        self._downloading = False
        self.on_log_line = None
    def on_step(self, s):
        def go():
            row = self.rows.get(id(s))
            if row is None:
                row = Adw.ActionRow(title=GLib.markup_escape_text(s.name)); img = Gtk.Image(); spin = Gtk.Spinner()
                row.add_suffix(spin); row.add_suffix(img); row.img, row.spin = img, spin
                self.group.add(row); self.rows[id(s)] = row
            # A running step spins (a long step must visibly be alive); a finished one shows its outcome.
            running = s.status == RUN
            row.spin.set_visible(running); row.spin.set_spinning(running); row.img.set_visible(not running)
            row.img.set_from_icon_name(self.ICON[s.status]); row.set_subtitle(GLib.markup_escape_text(s.detail or ""))
            if s.status == FAIL: row.add_css_class("error")
            # Only downloads report bytes; pulse otherwise and name the running step.
            if self.bar is not None and not self._downloading:
                if s.status == RUN: self.bar.set_text(s.name); self.bar.pulse()
                else:
                    done = sum(1 for x in self.steps if x.status != RUN)
                    self.bar.set_text(f"{done} step{'s' if done != 1 else ''} done")
        ui(go)
    def on_log(self, line):
        def go():
            self.logbuf.insert(self.logbuf.get_end_iter(), line + "\n")
            if self.on_log_line is not None: self.on_log_line()
        ui(go)
    def on_progress(self, done, total, label):
        if not self.bar or not total: return
        self._downloading = done < total
        ui(lambda: (self.bar.set_fraction(done / total), self.bar.set_text(f"{label} {done/1e6:.0f}/{total/1e6:.0f} MB")))

class TaskPage(Gtk.Box):
    """Step list + progress bar + collapsible log; used by setup and installs."""
    def __init__(self, title):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=18, margin_bottom=18, margin_start=24, margin_end=24)
        # The step list scrolls: a long pass adds a row per step, and without a
        # scroller each row raised the window's MINIMUM height until it ran off
        # the bottom of the screen and could not be resized back.
        self.group = Adw.PreferencesGroup(title=title)
        self.search = GroupSearch("Search the steps")
        self.search.bar.set_margin_top(0); self.search.watch(self.group)
        self.append(self.search.bar); self.append(self.search.empty)
        self.append(Gtk.ScrolledWindow(child=self.group, vexpand=True, min_content_height=220,
                                       hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.bar = Gtk.ProgressBar(show_text=True); self.append(self.bar)
        self.logbuf = Gtk.TextBuffer(); tv = Gtk.TextView(buffer=self.logbuf, editable=False, monospace=True)
        sw = Gtk.ScrolledWindow(min_content_height=140, child=tv)
        self.details = Gtk.Expander(label="Details", child=sw, visible=False); self.append(self.details)
        self.reporter = GuiReporter(self.group, self.logbuf, self.bar)
        self.reporter.on_log_line = lambda: self.details.set_visible(True)
        self._pulse = None
    def start(self):
        """Keep the bar moving for as long as the task runs: steps can take minutes
        without an event, and a still bar reads as a hang."""
        if self._pulse is None:
            self._pulse = GLib.timeout_add(150, lambda: (not self.reporter._downloading and self.bar.pulse(), True)[1])
    def stop(self):
        if self._pulse is not None: GLib.source_remove(self._pulse); self._pulse = None
    def reset(self, title=None):
        for r in list(self.reporter.rows.values()): self.group.remove(r)
        self.reporter.rows.clear(); self.reporter.steps.clear(); self.bar.set_fraction(0); self.bar.set_text("")
        self.reporter._downloading = False
        self.logbuf.set_text(""); self.details.set_visible(False)
        if title: self.group.set_title(title)

RESTART_WINE = "Restart Wine"     # Health → Repair; launchguard and doctor name it
WORKS_URL = "https://stagerig.org/works.html"   # what other users share and say (compat.py sends it)
CLOSE_HELPERS = "Close vendor helpers"   # Health → Repair; the notification and doctor name it

def _row(title, subtitle, icon, cb, tooltip=None):
    r = Adw.ActionRow(title=title, subtitle=subtitle, activatable=True)
    if tooltip: r.set_tooltip_text(tooltip)
    r.add_suffix(Gtk.Image(icon_name=icon)); r.connect("activated", lambda *_: cb()); return r

def _search_bar(on_change, placeholder="Search by name, vendor or format"):
    """A search entry across the top of a page. Every keystroke re-draws the
    list from a Filter. Returns (widget, entry)."""
    entry = Gtk.SearchEntry(placeholder_text=placeholder, hexpand=True)
    entry.connect("search-changed", lambda *_: on_change())
    box = Gtk.Box(margin_top=12, margin_start=12, margin_end=12)
    box.append(entry)
    return Adw.Clamp(child=box), entry

def _listbox_of(group):
    """The Gtk.ListBox inside an Adw.PreferencesGroup (Adwaita does not expose it)."""
    todo = [group]
    while todo:
        w = todo.pop()
        if isinstance(w, Gtk.ListBox): return w
        c = w.get_first_child()
        while c is not None: todo.append(c); c = c.get_next_sibling()
    return None

def _row_text(row) -> str:
    """What a search matches in a row: its title, subtitle and any extra words
    (the actions behind a row's "…" button)."""
    import html
    parts = []
    for name in ("get_title", "get_subtitle"):
        f = getattr(row, name, None)
        if f is None: continue
        try: parts.append(f() or "")
        except Exception: pass
    parts.append(getattr(row, "vstenv_keywords", ""))
    return html.unescape(" ".join(parts)).lower()

def _words_in(words, text) -> bool: return all(w in text for w in words)

class GroupSearch:
    """A search box over pages built from Adw.PreferencesGroups (Install, Health,
    Progress). A row shows when every word typed is in its title, subtitle or
    extra words; a group whose title or description matches shows all its rows;
    a group with nothing to show is hidden. It filters through each group's list,
    so rows the page itself shows or hides, or adds later (Health's checks as
    they finish), keep their own visibility."""
    def __init__(self, placeholder):
        self.groups = []; self.words = []
        self.bar, self.entry = _search_bar(self.apply, placeholder)
        self.empty = Gtk.Label(label="Nothing here matches.", css_classes=["dim-label"], visible=False, margin_top=24)
    def watch(self, *groups):
        for g in groups:
            lb = _listbox_of(g)
            if lb is None: continue
            self.groups.append((g, lb))
            lb.set_filter_func(lambda row, g=g: self._keep(g, row))
        return groups[0] if len(groups) == 1 else groups
    def _group_hit(self, g) -> bool:
        return _words_in(self.words, " ".join((g.get_title() or "", g.get_description() or "")).lower())
    def _keep(self, g, row) -> bool:
        if not self.words or self._group_hit(g): return True
        hit = _words_in(self.words, _row_text(row))
        if hit and row.get_visible() and not g.get_visible():   # a row added while searching (a Health check)
            GLib.idle_add(lambda: (g.set_visible(True), self.empty.set_visible(False), False)[-1])
        return hit
    def apply(self):
        self.words = self.entry.get_text().lower().split()
        shown = 0
        for g, lb in self.groups:
            lb.invalidate_filter()
            if not self.words: g.set_visible(True); shown += 1; continue
            vis = self._group_hit(g)
            i = 0
            while not vis and (row := lb.get_row_at_index(i)) is not None:
                vis = row.get_visible() and _words_in(self.words, _row_text(row)); i += 1
            g.set_visible(vis); shown += vis
        self.empty.set_visible(bool(self.words) and not shown)

PILL_CLASS = {"works": "success", "patched": "warning", "limited": "warning", "cannot": "error"}
def _pill(level):
    """A small coloured word on the right of a row: works / patched / limited / cannot run."""
    return Gtk.Label(label=vendors.LEVEL_LABELS.get(level, level), valign=Gtk.Align.CENTER,
                     css_classes=["caption", "pill", PILL_CLASS.get(level, "dim-label")], tooltip_text="Compatibility under Wine: click the row for the note")

_RENDERING_LABELS = {"auto": "Auto (detected)", "dxvk": "DXVK", "wine": "Wine's Direct3D", "gdi": "No Direct3D 11"}
_TRI_LABELS = {"auto": "Auto (detected)", "on": "On", "off": "Off"}
_WM_TEXT = {"auto": "Off unless a vendor module asks for it (Komplete Kontrol's menus need it).",
            "on": unmanaged.EXPLAIN.split("\n\n", 1)[-1], "off": "The window manager handles its windows, as for any program."}
_HIDE_WINE_TEXT = {"auto": "What the app detected: on for Minimal Audio's plugins, off for the rest.",
                   "on": "Try it for a JUCE 8.0.13 or later plugin whose panels or artwork stay empty. Never for iLok-protected plugins: they stop working.",
                   "off": "The plugin can see it runs under Wine."}
_DND_TEXT = {"auto": "Off. Dropping files onto plugins, and dragging sounds or MIDI out of them, already works in most DAWs.",
             "on": "Try it when files you drop onto the plugin never arrive. Known in REAPER: its own window catches the drop, and this hands it to the plugin instead.",
             "off": "The DAW's window keeps its own drag and drop."}
_GL_TEXT = {"auto": "Drawn by the graphics card, unless the switch for every store app under Health \u25b8 Repair is on.",
            "on": "The embedded browser draws in software. Try it when its window stays blank or black.",
            "off": "Drawn by the graphics card, whatever the switch under Health says."}
_HIDE_WINE_PROGRAM_TEXT = {"auto": "Off.",
                           "on": "Try it for a program whose panels or artwork stay empty (JUCE 8.0.13 or later). Never for iLok-protected programs: they stop working.",
                           "off": "The program can see it runs under Wine."}
_WINVER_LABELS = {"auto": "Auto", "win7": "Windows 7", "win8": "Windows 8", "win10": "Windows 10", "win11": "Windows 11"}
_WINVER_TEXT = {"auto": "The version the whole Wine setup reports (Windows 10).",
                "win7": "Try it when the program wants an older Windows.", "win8": "Try it when the program wants an older Windows.",
                "win10": "Windows 10, whatever the rest of the setup reports.",
                "win11": "Try it when the program says this Windows is too old or not supported."}
_DPI_TEXT = {"auto": "What the app detected: on for Jamstix 4, off for the rest.",
             "on": "Try it when the plugin's window never opens, or opens empty: some plugins wait for a DAW that handles high-resolution screens.",
             "off": "The plugin is not told anything about high-resolution screens."}
_DPI_PROGRAM_TEXT = {"auto": "What the program itself declares.",
                     "on": "Tell the program it handles high-resolution screens. Try it when its window never opens, or opens empty.",
                     "off": "Treat the program as not handling high-resolution screens, so Wine scales its windows. Try it when its text and controls are tiny."}
_AUDIO_TEXT = {"auto": "Off.",
               "on": "For a DAW that runs in vstenv and crackles or drops out at small ASIO buffer sizes. Its main audio thread already has priority; this gives the same to the helper threads the DAW splits its work across. Works only where your user is allowed realtime priority, as low-latency audio setups are.",
               "off": "The helper threads run like the program's other threads."}
_VERDICT = {"helped": "helped", "no": "did not help", "": "no verdict yet"}
_WHO = {"you": "your choice", "recipe": "a shared recipe", "auto": "what the app detected"}

def remedies_label(settings):
    from . import remedies
    return remedies.label(settings)


class TroubleshootDialog(Adw.Dialog):
    """The few settings one program or plugin can be given: try one, keep what
    worked, share it. Thin over recipes.py; the window does the work."""
    def __init__(self, win, kind, key, label, version=None, exe_path=None, is_browser=False):
        super().__init__(title=f"Troubleshoot {label}", content_width=580)
        self.win, self.kind, self.key, self.label, self.version, self.exe_path = win, kind, key, label, version, exe_path
        eff = recipes.effective(win.prefix, kind, key)
        tv = Adw.ToolbarView(); tv.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        g = Adw.PreferencesGroup(description=recipes.UNNECESSARY + (" Changes apply the next time the program starts."
                                                                     if kind == "programs" else " Changes apply the next time your DAW loads the plugin."))
        self.rows = {}
        rendering = dict(_RENDERING_LABELS)
        if (recipes.needs_d3d11(exe_path) if kind == "programs" else recipes.plugin_needs_d3d11(win.prefix, key)):
            rendering.pop("gdi")                      # it would not start (exit 53), or not load in the DAW
        self.rows["rendering"] = self._combo(g, "Direct3D", rendering, recipes.RENDERING_TEXT, eff["rendering"])
        if kind == "plugins":
            self.rows["hide_wine"] = self._combo(g, "Hide Wine from the plugin", _TRI_LABELS, _HIDE_WINE_TEXT, eff["hide_wine"])
            self.rows["force_dnd"] = self._combo(g, "Fix dropping files onto the plugin", _TRI_LABELS, _DND_TEXT, eff["force_dnd"])
            self.rows["dpi_aware"] = self._combo(g, "High-resolution screen support", _TRI_LABELS, _DPI_TEXT, eff["dpi_aware"])
        if kind == "programs":
            self.rows["wm_away"] = self._combo(g, unmanaged.LABEL, _TRI_LABELS, _WM_TEXT, eff["wm_away"])
            self.rows["hide_wine"] = self._combo(g, "Hide Wine from the program", _TRI_LABELS, _HIDE_WINE_PROGRAM_TEXT, eff["hide_wine"])
            self.rows["winver"] = self._combo(g, "Windows version it sees", _WINVER_LABELS, _WINVER_TEXT, eff["winver"])
            self.rows["dpi_aware"] = self._combo(g, "High-resolution screen support", _TRI_LABELS, _DPI_PROGRAM_TEXT, eff["dpi_aware"])
            self.rows["audio_helpers"] = self._combo(g, "Give its audio helper threads priority", _TRI_LABELS, _AUDIO_TEXT, eff["audio_helpers"])
            if is_browser:
                self.rows["browser_software_gl"] = self._combo(g, "Software rendering for its browser window", _TRI_LABELS, _GL_TEXT,
                                                               eff["browser_software_gl"])
        page.add(g)
        page.add(self._tried_group())
        shared = self._shared_group()
        if shared is not None: page.add(shared)
        g2 = Adw.PreferencesGroup(title="Share what you found",
                                  description="A setting that fixed something here can help the next person. Share sends it to the "
                                              "community library, where it is offered to everyone who has the same program or plugin: the settings "
                                              "above, your sentence, and this machine's graphics, desktop and versions. Nothing about "
                                              "you but your first name. The first time, your browser asks you to sign in with Google.")
        self.symptom = Adw.EntryRow(title="What was wrong, in a sentence"); g2.add(self.symptom)
        share = Adw.ActionRow(title="Share this recipe…", subtitle="With the settings chosen above", activatable=True)
        share.add_suffix(Gtk.Image(icon_name="go-next-symbolic")); share.connect("activated", lambda *_: self.share())
        g2.add(share); page.add(g2)
        tv.set_content(page)
        bar = Gtk.Box(spacing=8, margin_top=6, margin_bottom=12, margin_start=12, margin_end=12, halign=Gtk.Align.END)
        reset = Gtk.Button(label="Reset to detected"); reset.connect("clicked", lambda *_: self.reset()); bar.append(reset)
        apply = Gtk.Button(label="Apply", css_classes=["suggested-action"]); apply.connect("clicked", lambda *_: self.apply()); bar.append(apply)
        tv.add_bottom_bar(bar)
        self.set_child(tv)

    def _combo(self, group, title, labels, texts, current):
        """A row with the choices of one knob; its subtitle explains the one selected."""
        keys = list(labels)
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new([labels[k] for k in keys]))
        value, who = current
        row.set_selected(keys.index(value) if value in keys else 0)
        row.set_use_markup(False)          # the texts quote names; no escaping games
        def explain(*_):
            k = keys[row.get_selected()]
            row.set_subtitle(texts.get(k, "") + (f"  (now: {_WHO[who]})" if k == value else ""))
        row.connect("notify::selected", explain); explain()
        row.vstenv_keys = keys
        group.add(row)
        return row

    def _tried_group(self):
        """What has been changed for this program or plugin, newest first, and whether
        it helped. The newest change without a verdict asks for one: 'No, undo it'
        puts the setting back, so settings that did nothing do not pile up."""
        entries = recipes.tried(self.win.prefix, self.kind, self.key)
        what = "program" if self.kind == "programs" else "plugin"
        g = Adw.PreferencesGroup(title="What you have tried",
                                 description="Change one setting at a time, press Apply, then start the " + what + " and look. "
                                             + ("Nothing has been tried yet." if not entries else "Newest first."))
        last = len(entries) - 1
        for i in range(last, max(last - 8, -1), -1):
            e = entries[i]
            row = Adw.ActionRow(title=GLib.markup_escape_text(recipes.change_text(e)), title_lines=0, subtitle=f"{e['when']} · {_VERDICT[e['verdict']]}")
            if i == last and not e["verdict"]:
                row.set_subtitle(f"{e['when']} · did it help?")
                yes = Gtk.Button(label="It helped", valign=Gtk.Align.CENTER, css_classes=["flat"])
                no = Gtk.Button(label="No, undo it", valign=Gtk.Align.CENTER, css_classes=["flat"])
                def helped(_b, row=row, e=e, yes=yes, no=no):
                    recipes.set_verdict(self.win.prefix, self.kind, self.key, -1, "helped")
                    row.set_subtitle(f"{e['when']} · helped"); yes.set_visible(False); no.set_visible(False)
                yes.connect("clicked", helped); no.connect("clicked", lambda *_: self.undo_last())
                row.add_suffix(yes); row.add_suffix(no)
            g.add(row)
        return g

    def _shared_group(self):
        """The recipe other players settled on for this program or plugin, when
        the library has one: what it sets, who shared it, how many it helped; and
        the two buttons that keep the count honest."""
        entries = recipes.offered_all(self.kind, self.key)
        if not entries: return None
        g = Adw.PreferencesGroup(title="From other players",
                                 description="Recipes people shared for this, the most starred first: a star is one person it worked for. "
                                             "Nothing changes here unless you press Use it. Afterwards, give it a star if it worked for "
                                             "you, so the next person knows which one to trust.")
        for entry in entries[:5]:
            settings = {k: v for k, v in entry.items() if k in recipes.KNOBS[self.kind]}
            using = recipes.using_offered(self.win.prefix, self.kind, self.key, entry["id"])
            helped, failed = int(entry.get("helped", 0)), int(entry.get("failed", 0))
            # The same words and the same star as the library's page (stagerig.org/library.html#recipes)
            row = Adw.ActionRow(title=GLib.markup_escape_text(recipes.settings_text(settings)), title_lines=0,
                                subtitle=GLib.markup_escape_text((f"{entry['why']} · " if entry.get("why") else "") + f"shared by {entry.get('by', 'a player')} · "
                                                                 + recipes.tally_text(helped, failed)), subtitle_lines=0)
            use = Gtk.Button(label="In use" if using else "Use it", sensitive=not using, valign=Gtk.Align.CENTER, css_classes=["flat"] if using else ["suggested-action"])
            use.connect("clicked", lambda *_, rid=entry["id"]: self.use_shared(rid))
            yes = Gtk.Button(label="★ It worked", tooltip_text="Give it a star: it worked for me", valign=Gtk.Align.CENTER, css_classes=["flat"])
            no = Gtk.Button(label="It did not", tooltip_text="I tried it and it did not help", valign=Gtk.Align.CENTER, css_classes=["flat"])
            yes.connect("clicked", lambda *_, rid=entry["id"]: self.vote(rid, True)); no.connect("clicked", lambda *_, rid=entry["id"]: self.vote(rid, False))
            row.add_suffix(use); row.add_suffix(yes); row.add_suffix(no); g.add(row)
        return g

    def use_shared(self, recipe_id=None):
        """The person's decision: that shared recipe's settings become their own choices."""
        try: cur = recipes.use_offered(self.win.prefix, self.kind, self.key, recipe_id)
        except ValueError as e: self.win.toast(str(e)); return
        self.close(); self.win.apply_recipe(self.kind, self.key, self.label, cur, self.exe_path)

    def vote(self, recipe_id, helped):
        self.win.library_call(lambda: library.vote(recipe_id, helped, recipes.environment(self.win.prefix)),
                              lambda r: "Noted, thank you: " + recipes.tally_text(r.get("helped", 0), r.get("failed", 0)))

    def undo_last(self):
        cur = recipes.undo_try(self.win.prefix, self.kind, self.key)
        self.close(); self.win.apply_recipe(self.kind, self.key, self.label, cur, self.exe_path)

    def values(self) -> dict:
        return {knob: row.vstenv_keys[row.get_selected()] for knob, row in self.rows.items()}

    def apply(self):
        vals = self.values()
        try: cur = recipes.set_choice(self.win.prefix, self.kind, self.key, **vals)
        except ValueError as e: self.win.toast(str(e)); return
        self.close(); self.win.apply_recipe(self.kind, self.key, self.label, cur, self.exe_path)

    def reset(self):
        recipes.reset(self.win.prefix, self.kind, self.key)
        self.close(); self.win.apply_recipe(self.kind, self.key, self.label, {}, self.exe_path)

    def share(self):
        settings = {k: v for k, v in self.values().items() if v != "auto"}
        if not settings: self.win.toast("Nothing to share: every setting is still what the app detected"); return
        why = self.symptom.get_text().strip()
        if not why: self.win.toast("Say what was wrong, in a sentence: without it nobody can tell what the recipe fixes"); self.symptom.grab_focus(); return
        self.win.library_call(lambda: library.share(self.kind, self.key, settings, why, self.version, recipes.environment(self.win.prefix)),
                              lambda r: ("Thank you: the library already had this recipe, and now knows it helped you too" if r.get("same")
                                         else f"Shared, thank you: {self.label}'s recipe is offered to everyone who has it within a day"),
                              after=lambda: threading.Thread(target=lambda: recipes.update(), daemon=True).start())


class SignInDialog(Adw.Dialog):
    """Sharing and starring need to know who you are. Google in the browser, or,
    for people without a Google account, six digits the library mails to an
    address. `done(how)` is called once: "google", "email" (signed in) or None."""
    def __init__(self, win, done):
        super().__init__(title="Sign in to the library", content_width=520)
        self.win, self.done, self.request, self.answered = win, done, None, False
        tv = Adw.ToolbarView(); tv.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        g = Adw.PreferencesGroup(description="Sharing a recipe or giving one a star needs a sign-in, once. Only your first name and an initial are shown.")
        google = Adw.ActionRow(title="Sign in with Google", subtitle="Opens your browser", activatable=True)
        google.add_suffix(Gtk.Image(icon_name="go-next-symbolic")); google.connect("activated", lambda *_: self.answer("google"))
        g.add(google); page.add(g)
        self.mail = Adw.PreferencesGroup(title="Or with a code by email",
                                         description="No Google account needed. The library sends six digits to your address; type them here. "
                                                     "The address is used for that one mail and is not kept.")
        self.address = Adw.EntryRow(title="Your email address"); self.address.set_input_purpose(Gtk.InputPurpose.EMAIL)
        self.name = Adw.EntryRow(title="Name to show on what you share (the first time)")
        self.code = Adw.EntryRow(title="The six-digit code from the mail", visible=False); self.code.set_input_purpose(Gtk.InputPurpose.DIGITS)
        self.note = Adw.ActionRow(title="", title_lines=0, visible=False)
        for row in (self.address, self.name, self.note, self.code): self.mail.add(row)
        self.address.connect("entry-activated", lambda *_: self.go()); self.code.connect("entry-activated", lambda *_: self.go())
        page.add(self.mail)
        tv.set_content(page)
        bar = Gtk.Box(spacing=8, margin_top=6, margin_bottom=12, margin_start=12, margin_end=12, halign=Gtk.Align.END)
        self.button = Gtk.Button(label="Send me a code", css_classes=["suggested-action"]); self.button.connect("clicked", lambda *_: self.go()); bar.append(self.button)
        tv.add_bottom_bar(bar)
        self.set_child(tv)
        self.connect("closed", lambda *_: self.answer(None))

    def answer(self, how):
        if self.answered: return
        self.answered = True; self.done(how); self.close()

    def say(self, text):
        self.note.set_title(GLib.markup_escape_text(text)); self.note.set_visible(bool(text))

    def go(self):
        """Send the code, or, once it is sent, sign in with the digits typed."""
        self.button.set_sensitive(False)
        address, name, code, request = self.address.get_text().strip(), self.name.get_text().strip(), self.code.get_text(), self.request
        def work():
            try:
                if request is None:
                    if not address: raise library.LibraryError("Type your email address.")
                    r = library.email_start(address, name)
                    def sent():
                        self.request = r["request"]
                        self.say(f"A code is on its way to {address}. It works once, for {r.get('minutes', 15)} minutes. Look in the spam folder if it does not come.")
                        self.address.set_visible(False); self.name.set_visible(False); self.code.set_visible(True)
                        self.code.set_text(r.get("devCode") or ""); self.code.grab_focus(); self.button.set_label("Sign in")
                    ui(sent)
                else:
                    if not "".join(code.split()): raise library.LibraryError("Type the six digits from the mail.")
                    library.email_finish(request, code)
                    ui(lambda: self.answer("email")); return
            except library.LibraryError as e: ui(lambda e=e: self.say(str(e)))
            except Exception as e: ui(lambda e=e: self.say(f"That did not work: {e}"))
            ui(lambda: self.button.set_sensitive(True))
        threading.Thread(target=work, daemon=True).start()


class InstallFailedDialog(Adw.Dialog):
    """A failed install ends here: what the failure says, the remedies worth
    trying (the fitting ones first), and a way to send the failure in."""
    def __init__(self, win, path, err):
        super().__init__(title=f"{Path(path).name} did not install", content_width=600)
        self.win, self.path, self.err = win, Path(path), err
        tv = Adw.ToolbarView(); tv.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        from . import remedies
        tech = getattr(err, "tech", "unknown"); code = getattr(err, "exit_code", None)
        what = [f"Exit code {code}" if code is not None else "It did not finish",
                f"installer technology: {remedies.TECH_LABEL.get(tech, tech)}"]
        g = Adw.PreferencesGroup(title="What happened", description=" · ".join(what))
        for line in getattr(err, "diagnosis", []) or ["Nothing in its output that the app recognises. The remedies below are the usual suspects, in order."]:
            g.add(Adw.ActionRow(title=GLib.markup_escape_text(line), title_lines=0))
        page.add(g)
        g2 = Adw.PreferencesGroup(title="Try one", description="Each runs the installer again with one change. Pick the one whose description matches what you saw.")
        shared = recipes.offered_for("installs", self.path.name)      # what made this file install for someone else: offered first, never run unasked
        if shared:
            fix = recipes.offered_settings("installs", self.path.name)
            row = Adw.ActionRow(title=GLib.markup_escape_text("What worked for other people: " + recipes.settings_text(fix)), title_lines=0, activatable=True,
                                subtitle=GLib.markup_escape_text((f"{shared['why']} · " if shared.get("why") else "") + f"shared by {shared.get('by', 'a player')} · "
                                                                 + recipes.tally_text(shared.get("helped", 0), shared.get("failed", 0))), subtitle_lines=0)
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic")); row.connect("activated", lambda *_, s=fix: self.retry(s)); g2.add(row)
        for rid, lab, when, settings, suggested in remedies.options(tech, code, getattr(err, "log_tail", lambda: "")()):
            row = Adw.ActionRow(title=lab, subtitle=when, subtitle_lines=0, activatable=True)
            if suggested: row.add_suffix(_pill("patched")); row.set_title(lab + "  (fits this failure)")
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda *_, s=settings: self.retry(s))
            g2.add(row)
        page.add(g2)
        g3 = Adw.PreferencesGroup(title="Send it in", description="Opens a prefilled issue on the project's GitHub with the exit code, the "
                                                                    "installer's output (your user name removed) and this machine's facts; "
                                                                    "nothing is sent until you press Submit there.")
        self.symptom = Adw.EntryRow(title="What you saw, in a sentence"); g3.add(self.symptom)
        share = Adw.ActionRow(title="Share this failure…", activatable=True); share.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        share.connect("activated", lambda *_: self.share()); g3.add(share)
        log = getattr(err, "log", None)
        if log: g3.add(Adw.ActionRow(title="Its output was kept", subtitle=GLib.markup_escape_text(str(log)), subtitle_lines=0))
        page.add(g3)
        tv.set_content(page); self.set_child(tv)

    def retry(self, settings):
        self.close(); self.win.install_program(self.path, remedy=settings)

    def share(self):
        from . import report, remedies
        url = recipes.share_url(self.win.prefix, "installs", self.path.name, getattr(self.err, "remedy", {}) or {},
                                self.symptom.get_text().strip(), worked=False,
                                extra=report.scrub(getattr(self.err, "log_tail", lambda: "")()), diagnosis=getattr(self.err, "diagnosis", []),
                                facts=remedies.file_facts(self.path), history=programs.history(self.path.name))
        Gtk.UriLauncher(uri=url).launch(self.win, None, None)


def _noted_row(title, subtitle, note, suffixes=()):
    """An ActionRow, or, when there is a note, an ExpanderRow with the pill on the
    right and the sentence inside. Takes no more height until expanded."""
    if note is None:
        r = Adw.ActionRow(title=title, subtitle=subtitle)
        for w in suffixes: r.add_suffix(w)
        return r
    r = Adw.ExpanderRow(title=title, subtitle=subtitle)
    for w in suffixes: r.add_suffix(w)
    r.add_suffix(_pill(note.level))
    inner = Adw.ActionRow(title=GLib.markup_escape_text(note.text), title_lines=0); inner.add_css_class("property")
    r.add_row(inner)
    return r

def _popover(content):
    """A drop-down holding `content`, which scrolls when it is taller than the room there is.
    GTK 4.22 closes a drop-down at once when it fits neither above nor below its button, so a
    tall one seemed dead on every row near the middle of the screen. One that can shrink opens."""
    return Gtk.Popover(child=Gtk.ScrolledWindow(child=content, hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_width=True,
                                                propagate_natural_height=True, max_content_height=2000))

def _menu_row(title, subtitle, icon, cb, items):
    """A row with a "…" button opening a popover of the less common actions."""
    r = _row(title, subtitle, icon, cb)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
    pop = _popover(box)
    for label, fn in items:
        b = Gtk.Button(label=label, css_classes=["flat"], halign=Gtk.Align.FILL); b.get_child().set_halign(Gtk.Align.START)
        b.connect("clicked", lambda *_, fn=fn: (pop.popdown(), fn())); box.append(b)
    r.add_suffix(Gtk.MenuButton(icon_name="view-more-symbolic", popover=pop, valign=Gtk.Align.CENTER, css_classes=["flat"], tooltip_text="More"))
    r.vstenv_keywords = " ".join(label for label, _ in items)    # a search finds the actions behind "…" too
    return r

_CSS = b"""
label.pill { padding: 1px 8px; border-radius: 99px; background: alpha(currentColor, 0.12); font-weight: bold; }
box.copied { padding: 6px 12px; background: alpha(@accent_bg_color, 0.25); }
"""

class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=TITLE, default_width=880, default_height=660)
        css = Gtk.CssProvider(); css.load_from_data(_CSS)
        Gtk.StyleContext.add_provider_for_display(self.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.toasts = Adw.ToastOverlay(); self.set_content(self.toasts)
        # A store app opened from the menu or a sign-in link is counted by another
        # process: coming back to this window shows its Works? button once due.
        self.connect("notify::is-active", lambda w, _p: w.get_property("is-active") and getattr(w, "open_rows", None) and (w._draw_store_votes(), w.check_feedback()))
        self.busy = False; self._busy_title = None; self._rows = {}
        self.connect("close-request", self._on_close)
        tv = Adw.ToolbarView(); self.toasts.set_child(tv)
        self.stack = Adw.ViewStack()
        header = Adw.HeaderBar(); switcher = Adw.ViewSwitcherTitle(stack=self.stack, title=TITLE); header.set_title_widget(switcher)
        m = Gio.Menu(); m.append("Re-run setup / repair", "app.setup"); m.append("Update the app menu", "app.menu")
        m.append("Copy to another computer…", "app.copyto"); m.append("Copy from another computer…", "app.copyfrom")
        m.append("Remove the environment…", "app.teardown"); m.append("What works for other users", "app.works"); m.append("Tell others…", "app.tellothers"); m.append("Change Log", "app.changelog"); m.append("About", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=m))
        # Activity indicator: visible on every page while a task runs or a vendor
        # manager is open, so nothing the app does looks like a hang. Click → Progress.
        self._activity = {"task": None, "manager": None, "refresh": None}; self._refreshing = 0
        abox = Gtk.Box(spacing=6); self._activity_spin = Gtk.Spinner(); self._activity_label = Gtk.Label()
        abox.append(self._activity_spin); abox.append(self._activity_label)
        self._activity_btn = Gtk.Button(child=abox, has_frame=False, visible=False, tooltip_text="Show progress")
        self._activity_btn.connect("clicked", lambda *_: self.stack.set_visible_child_name("task" if self._activity["task"] else "install"))
        header.pack_start(self._activity_btn)
        tv.add_top_bar(header); tv.set_content(self.stack)
        # After the environment was copied to another computer (transfer.py): both
        # now carry the same activations, so this one should not be used any more.
        # Adw.Banner has room for one button; this needs two, Remove and Dismiss.
        self.copied_label = Gtk.Label(wrap=True, xalign=0, hexpand=True)
        remove = Gtk.Button(label="Remove…", valign=Gtk.Align.CENTER); remove.connect("clicked", lambda *_: self.remove_environment())
        dismiss = Gtk.Button(label="Dismiss", valign=Gtk.Align.CENTER, tooltip_text="Keep the environment on this computer and hide this message")
        dismiss.connect("clicked", lambda *_: self.dismiss_copied_banner())
        row = Gtk.Box(spacing=6, css_classes=["copied"])
        for w in (self.copied_label, remove, dismiss): row.append(w)
        self.copied_banner = Gtk.Revealer(child=row, reveal_child=False)
        tv.add_top_bar(self.copied_banner); self.update_copied_banner()
        # A newer version (checkin.py asks once a day): install it here, then restart (selfupdate.py)
        self._update = {"installing": False, "installed": False}
        self.update_banner = Adw.Banner()
        self.update_banner.connect("button-clicked", lambda *_: self.update_pressed())
        tv.add_top_bar(self.update_banner)
        # The Wine session is on another screen or opens no new windows (wedge.trouble): the
        # remedy on every page, not only at the bottom of Health, where it went unfound
        self.wine_banner = Adw.Banner(button_label=RESTART_WINE)
        self.wine_banner.connect("button-clicked", lambda *_: self.restart_wine())
        tv.add_top_bar(self.wine_banner)
        # Something would not open or load: offer to tell us, on whichever page the person is (compat.failures)
        self.fail_strip, self._fail_label = self._strip("Tell us…", self.tell_failure, self.drop_failure); self._failure = None
        tv.add_top_bar(self.fail_strip)
        # A question about something reported from here (questions.py), until it is answered or put off
        self.question_strip, self._question_label = self._strip("Answer…", self.show_question, self.put_off_question); self._question = None
        tv.add_top_bar(self.question_strip)
        # Tab icons ship with the app (vstenv/icons/README.md): a desktop theme could
        # replace a stock name with one that draws nothing, or lack it altogether.
        Gtk.IconTheme.get_for_display(self.get_display()).add_search_path(str(Path(__file__).parent / "icons"))
        self.stack.add_titled_with_icon(self.build_plugins(), "plugins", "Plugins", "vstenv-tab-plugins-symbolic")
        self.stack.add_titled_with_icon(self.build_programs(), "programs", "Programs", "vstenv-tab-programs-symbolic")
        self.stack.add_titled_with_icon(self.build_install(), "install", "Install", "vstenv-tab-install-symbolic")
        self.stack.add_titled_with_icon(self.build_health(), "health", "Health", "vstenv-tab-health-symbolic")
        self.task = TaskPage("Working")
        self.task_page = self.stack.add_titled_with_icon(self.task, "task", "Progress", "vstenv-tab-progress-symbolic")
        self.task_page.set_visible(False)
        self._stale = set()
        self.stack.connect("notify::visible-child-name", self._refresh_stale_page)
        b = wine.installed_build(); self.prefix = wine.Prefix(paths.PREFIX, b) if b else None
        programs.on_reopened = lambda prog, proc: ui(lambda: self._program_reopened(prog, proc))
        from . import transfer, gui_transfer
        incoming = transfer.incoming_ready()      # a copy sent here over SSH has arrived
        if incoming is not None:
            first = not self.is_ready()
            if not first: self.refresh_all()
            GLib.idle_add(lambda: (gui_transfer.open_import(self, transfer.INCOMING,
                                   on_cancel=(lambda: self.run_setup(first=True)) if first else None), False)[1])
        elif not self.is_ready(): self.run_setup(first=True)
        elif setup.needs_upgrade_pass():
            # first launch after an update: land the new fixes (patched DLLs,
            # launcher blocks, registry keys) without waiting for a manual repair
            self.run_bg("Applying this update's fixes", lambda r: setup.upgrade_pass(self.prefix, r))
        elif yabridge.outdated():
            # the update pass ran, but its yabridge download failed: try again rather than wait for the next version
            self.run_bg("Updating yabridge", lambda r: yabridge.install(r))
        else: self.refresh_all()
        # The recipe table, once a day: a recipe shared anywhere reaches this app by tomorrow
        if self.prefix is not None: threading.Thread(target=recipes.update_if_stale, daemon=True).start()
        # Is there a newer version: once a day, unless turned off under Health (checkin.py says what is sent);
        # then, when the person turned it on, which plugins load (compat.py)
        prefix = self.prefix
        first = checkin.first_time()
        if first:
            GLib.timeout_add_seconds(3, lambda: (self.toast("VST Environment looks for a newer version once a day. "
                                                            "Health → Check for updates turns it off.", timeout=8), False)[1])
        def counted(prefix=prefix):
            # the very first time, the notice comes before the check and leaves a minute
            # to turn it off; it used to be sent before the notice was even on screen
            if first:
                time.sleep(60)
                if not checkin.enabled(): return
            checkin.check_in(); self.show_update_banner(); compat.report(prefix); psscripts.auto_send(prefix); self.look_for_questions()
        threading.Thread(target=counted, daemon=True).start()
        # The one-time screen. Not over a copy that is being brought in; it comes at the next start then
        if compat.should_ask() and incoming is None: GLib.timeout_add(700, lambda: (self.ask_to_share(), False)[1])
        # Left open for days (a rig): ask again when the day turns over
        GLib.timeout_add_seconds(3600, lambda: (threading.Thread(target=lambda: (checkin.check_in(), self.show_update_banner(),
                                                                                 compat.report(self.prefix), psscripts.auto_send(self.prefix), self.check_feedback(), self.look_for_questions()),
                                                                 daemon=True).start(), True)[1])
        threading.Thread(target=self._watch_unbridged, daemon=True, name="unbridged").start()
        self.check_wine_session()
        if os.environ.get("VSTENV_PAGE"): self.stack.set_visible_child_name(os.environ["VSTENV_PAGE"])
        act = os.environ.get("VSTENV_ACTION")   # test hook: run an action at startup
        if act: GLib.timeout_add(500, lambda: ({"sync": self.sync, "setup": self.run_setup}[act](), False)[1])

    # ---- state ------------------------------------------------------------------
    def is_ready(self): return self.prefix is not None and self.prefix.exists and runtime.status(self.prefix)["prepared"]
    def update_copied_banner(self):
        from . import transfer
        c = transfer.copied_away()
        def go():
            if c: self.copied_label.set_text(
                f"Copied to another computer on {c.get('when', '?')}. Use your plugins only there now: "
                "both copies carry the same licences.")
            self.copied_banner.set_reveal_child(bool(c) and not c.get("dismissed"))
        ui(go)
    def dismiss_copied_banner(self):
        from . import transfer
        try: transfer.dismiss_copied_away()
        except OSError as e: self.toast(f"Could not save that: {e}"); return
        self.update_copied_banner()
        self.toast("Message hidden. To remove the environment later, use the ☰ menu.", timeout=8)
    def show_changelog(self):
        """Every release's notes, newest first, from the app's metainfo file (changelog.py)."""
        from . import changelog
        rels = changelog.releases()
        page = Adw.PreferencesPage()
        if not rels:
            g = Adw.PreferencesGroup(description="The change log could not be found in this copy of the app.")
            page.add(g)
        for r in rels:
            current = r.version == __version__
            g = Adw.PreferencesGroup(title=GLib.markup_escape_text(r.version + ("  (this version)" if current else "")),
                                     description=GLib.markup_escape_text(r.date))
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            for n in r.notes or ["—"]:
                lab = Gtk.Label(label=n, wrap=True, xalign=0)
                lab.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                box.append(lab)
            g.add(box); page.add(g)
        tv = Adw.ToolbarView(); tv.add_top_bar(Adw.HeaderBar()); tv.set_content(page)
        d = Adw.Dialog(title="Change Log", content_width=560, content_height=640, child=tv)
        d.present(self)
    def show_update_banner(self):
        """From any thread. Out → Install; installed (here, or by the desktop's
        updater while the app ran) → Restart; nothing newer → hidden."""
        latest, _url = checkin.latest()
        show = checkin.update_available()
        if show and not self._update["installed"] and selfupdate.can_install():
            on_disk = selfupdate.installed_version()           # the desktop's updater may have done it already
            if on_disk and not checkin.is_newer(latest, on_disk): self._update["installed"] = True
        def go():
            b = self.update_banner
            if not show: b.set_revealed(False); return
            if self._update["installed"]:
                b.set_title(f"VST Environment {latest} is installed. This window is still the old version until it starts again.")
                b.set_button_label("Restart…")
            elif self._update["installing"]:
                b.set_title(f"Installing VST Environment {latest}…"); b.set_button_label(None)
            else:
                behind = checkin.releases_behind(latest)
                b.set_title(f"VST Environment {latest} is out. This one is {behind} releases behind: it misses fixes for plugins and programs that crash or will not open."
                            if behind >= checkin.FAR_BEHIND else f"VST Environment {latest} is out.")
                b.set_button_label("Install…" if selfupdate.can_install() else "Download…")
                # far behind: the banner alone goes unnoticed (some computers sat 30 releases back), so now and then it asks
                if (behind >= checkin.FAR_BEHIND and selfupdate.can_install() and not self.busy and not compat.should_ask()
                        and not getattr(self, "_reminding", False) and checkin.remind_due()):
                    self._reminding = True; GLib.timeout_add_seconds(5, lambda: (self.update_pressed(), setattr(self, "_reminding", False), False)[-1])
            b.set_revealed(True)
        ui(go)
    def update_pressed(self):
        latest, url = checkin.latest()
        if self._update["installed"]: self.ask_restart(latest); return
        if self._update["installing"]: return
        if not selfupdate.can_install():
            Gtk.UriLauncher(uri=url).launch(self, None, None); return
        d = Adw.AlertDialog(heading=f"Install VST Environment {latest}?",
                            body="Flatpak brings it in, the same way your software updater would. Your plugins, programs and "
                                 "settings stay as they are, and anything already playing keeps playing.\n\n"
                                 "The new version is used once VST Environment starts again.")
        d.add_response("cancel", "Not now"); d.add_response("notes", "What’s new"); d.add_response("install", "Install")
        d.set_response_appearance("install", Adw.ResponseAppearance.SUGGESTED); d.set_default_response("install"); d.set_close_response("cancel")
        def picked(_d, r):
            if r == "notes": Gtk.UriLauncher(uri=url).launch(self, None, None)
            elif r == "install": self.install_update(latest, url)
        d.connect("response", picked); d.present(self)
    def install_update(self, latest, url):
        self._update["installing"] = True; self.show_update_banner()
        def work():
            ok, out = selfupdate.install()
            on_disk = selfupdate.installed_version() if ok else ""
            there = ok and bool(on_disk) and not checkin.is_newer(latest, on_disk)
            self._update.update(installing=False, installed=there)
            self.show_update_banner()
            def after():
                if there: self.ask_restart(latest); return
                why = ("Flatpak finished, but the new version is not there yet. Try again in a little while."
                       if ok else (out[-600:] or "flatpak update failed."))
                d = Adw.AlertDialog(heading=f"VST Environment {latest} was not installed",
                                    body=why + "\n\nNothing has changed: this version carries on as it is.")
                d.add_response("page", "Open the release page"); d.add_response("ok", "OK"); d.set_close_response("ok")
                d.connect("response", lambda _d, r: r == "page" and Gtk.UriLauncher(uri=url).launch(self, None, None))
                d.present(self)
            ui(after)
        threading.Thread(target=work, daemon=True).start()
    def ask_restart(self, latest):
        busy = f"\n\n{self._busy_title} is still running: it stops when the app closes." if self.busy and self._busy_title else ""
        d = Adw.AlertDialog(heading=f"VST Environment {latest} is installed",
                            body="Restart VST Environment now to use it? Your DAW, your plugins and programs opened from here "
                                 "keep running while it starts again.\n\nLater is fine: this one works on as it is until then." + busy)
        d.add_response("later", "Later"); d.add_response("restart", "Restart now")
        d.set_response_appearance("restart", Adw.ResponseAppearance.SUGGESTED); d.set_default_response("restart"); d.set_close_response("later")
        def picked(_d, r):
            if r != "restart": return
            if not selfupdate.restart(lambda: self.get_application().quit()):
                self.toast("Close VST Environment and open it again to use the new version.", timeout=8)
        d.connect("response", picked); d.present(self)
    def copy_to(self):
        from . import gui_transfer
        if not self.is_ready(): self.toast("There is no environment to copy yet"); return
        if self.busy: self.toast(f"Busy: {self._busy_title or 'a task is running'}"); return
        gui_transfer.CopyDialog(self).present(self)
    def copy_from(self, source=None):
        from . import gui_transfer
        if self.busy: self.toast(f"Busy: {self._busy_title or 'a task is running'}"); return
        gui_transfer.open_import(self, source)
    def _on_close(self, *_):
        """Closing ends the app, and with it whatever task is running: setup half done, a
        copy half brought in. Ask first; nothing is asked when the app is idle."""
        if not self.busy or getattr(self, "_close_anyway", False): return False
        d = Adw.AlertDialog(heading="A task is still running",
                            body=f"{self._busy_title or 'A task'} is not finished. Closing now stops it part-way; it may have to be run again.")
        d.add_response("stay", "Keep it running"); d.add_response("close", "Close anyway")
        d.set_response_appearance("close", Adw.ResponseAppearance.DESTRUCTIVE); d.set_default_response("stay"); d.set_close_response("stay")
        def on(_d, r):
            if r == "close": self._close_anyway = True; self.close()
        d.connect("response", on); d.present(self)
        return True
    def toast(self, text, timeout=4, button=None, cb=None):
        def go():
            t = Adw.Toast(title=text, timeout=timeout)
            if button: t.set_button_label(button); t.connect("button-clicked", lambda *_: cb())
            self.toasts.add_toast(t)
        ui(go)
    def activity(self, kind, text):
        """Set (or clear with None) what the header indicator says for 'task' or 'manager'."""
        def go():
            self._activity[kind] = text
            cur = self._activity["task"] or self._activity["manager"] or self._activity.get("refresh")
            self._activity_btn.set_visible(bool(cur)); self._activity_spin.set_spinning(bool(cur))
            if cur: self._activity_label.set_text(cur)
        ui(go)

    def _loading_row(self, subtitle="Loading…"):
        r = Adw.ActionRow(title="Loading…", subtitle=subtitle)
        r.add_suffix(Gtk.Spinner(spinning=True, valign=Gtk.Align.CENTER))
        return r

    def loading(self, *groups):
        """Show a spinner row in each group now, and light the header 'Loading…'
        indicator, until the matching refresh replaces the rows. Called on the main
        thread right before a refresh's worker starts."""
        for g in groups:
            self._fill(g, [self._loading_row()])
        self._refreshing = getattr(self, "_refreshing", 0) + 1
        self._refresh_activity()

    def _read_page(self, work, what, *groups):
        """Run a page's read in a thread. A read that fails says so in the page and ends
        the loading state: it used to die silently and leave the spinner for ever."""
        def run():
            try: work()
            except Exception as e:
                def show(e=e):
                    for i, g in enumerate(groups):
                        self._fill(g, [Adw.ActionRow(title=f"Could not read {what}", subtitle=GLib.markup_escape_text(f"{type(e).__name__}: {e}"[:300]))] if i == 0 else [])
                    self.done_loading()
                ui(show)
        threading.Thread(target=run, daemon=True).start()

    def done_loading(self):
        self._refreshing = max(0, getattr(self, "_refreshing", 0) - 1)
        self._refresh_activity()

    def starting(self, name, seconds=8):
        """Show a header 'Starting <name>…' indicator for a few seconds: a Wine app
        takes a moment to draw its first window, and a toast alone is easy to miss.
        started() ends it early, when the window is seen."""
        tag = f"Starting {name}…"
        def go():
            self._activity["manager"] = tag; self._refresh_activity_now()
            GLib.timeout_add_seconds(seconds, lambda: (self.started(name), False)[1])
        ui(go)

    def started(self, name):
        """Drop the 'Starting <name>…' indicator (main thread only)."""
        if self._activity.get("manager") == f"Starting {name}…":
            self._activity["manager"] = None; self._refresh_activity_now()

    def wait_cursor_until_window(self, exe_names, name):
        """A wait cursor over this window from the click until the launched
        program's first window maps (or it exits, or 30 s pass); the header's
        'Starting…' ends at the same moment. Watching happens off the main thread."""
        from . import launchwait, wedge
        exe_names = tuple(x for x in exe_names if x)
        if not exe_names: return
        self.set_cursor(Gdk.Cursor.new_from_name("wait"))
        def pids(): return {pid for x in exe_names for pid, _ in self.prefix.processes(x)}
        def work():
            try: launchwait.wait_for_window(pids, wedge.windowed_pids)   # programs.run's watcher does the resync
            except Exception: pass
            ui(lambda: (self.set_cursor(None), self.started(name)))
        threading.Thread(target=work, daemon=True).start()

    def _refresh_activity_now(self):
        """Recompute the header indicator from the current activity slots. Main thread only."""
        self._activity["refresh"] = "Loading…" if getattr(self, "_refreshing", 0) > 0 else None
        cur = self._activity.get("task") or self._activity.get("manager") or self._activity.get("refresh")
        self._activity_btn.set_visible(bool(cur)); self._activity_spin.set_spinning(bool(cur))
        if cur: self._activity_label.set_text(cur)

    def _refresh_activity(self):
        ui(self._refresh_activity_now)

    def run_bg(self, title, fn, done=None, later=None):
        """Run fn(reporter) in a thread on the Progress page. `later`: a key for work the app
        itself starts (bridging after a store app closed, finishing its installs): when
        another task is running it waits its turn, once per key. It used to be dropped,
        and the new plugins stayed unbridged until some later task."""
        if self.busy and later:
            self.__dict__.setdefault("_later", {})[later] = (title, fn, done); return
        if self.busy:
            # Name what is running and offer the page, so the refusal is not a dead end.
            t = Adw.Toast(title=f"Busy: {self._busy_title or 'a task is running'}", timeout=5,
                          button_label="Show")
            t.connect("button-clicked", lambda *_: self.stack.set_visible_child_name("task"))
            ui(lambda: self.toasts.add_toast(t)); return
        self.busy = True; self._busy_title = title; self.task.reset(title); self.task_page.set_visible(True); self.stack.set_visible_child_name("task")
        self.task.start(); self.activity("task", f"Working… {title}")
        # Kept on disk (logs/task-<title>.log, the one before as .1): "it was stuck" can be read afterwards
        slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-").lower()[:50] or "task"
        self.task.reporter.record_to(paths.LOGS / f"task-{slug}.log"); self.task.reporter._record(title)
        def worker():
            err = None
            try: result = fn(self.task.reporter)
            except Exception as e:
                err = e; result = None
                for line in traceback.format_exc().rstrip().splitlines(): self.task.reporter.log(line)
            self.task.reporter._record(f"error: {err}" if err else "done"); self.task.reporter.stop_recording()
            def finish():
                self.busy = False; self._busy_title = None; self.task.stop(); self.activity("task", None)
                if err:
                    # Our own errors already say what happened and what to do; only an
                    # unexpected exception needs the type spelled out.
                    known = isinstance(err, (RuntimeError, OSError)) and str(err)
                    self.task.reporter.step(str(err) if known else f"{type(err).__name__}: {err}")
                    self.task.reporter.fail()
                if done: done(result, err)
                self.refresh_all()
                if err is None: GLib.timeout_add_seconds(3, self._hide_task_page)
                waiting = getattr(self, "_later", None)
                if waiting and not self.busy:              # `done` may have started a task of its own
                    k = next(iter(waiting)); t, f2, d2 = waiting.pop(k); self.run_bg(t, f2, d2, later=k)
            ui(finish)
        threading.Thread(target=worker, daemon=True).start()
    def _hide_task_page(self):
        """Leave a finished task's page where the user can get back to it.

        It used to be hidden a few seconds after success, which threw away the
        only record of what happened: the toast is gone by the time anyone
        wonders. Move off the page so it is not in the way, but keep the tab,
        so "what did that actually do?" is still answerable until the next task
        replaces it."""
        if not self.busy and self.stack.get_visible_child_name() == "task": self.stack.set_visible_child_name("plugins")
        return False
    def _fill(self, group, rows):
        for r in self._rows.get(group, []): group.remove(r)
        self._rows[group] = []
        for r in rows: group.add(r); self._rows[group].append(r)

    # ---- setup ---------------------------------------------------------------------
    def run_setup(self, first=False):
        def fn(r):
            b = wine.provision(r); self.prefix = wine.Prefix(paths.PREFIX, b); setup.setup(self.prefix, r); return True
        def done(res, err):
            if err or self.task.reporter.failed: return
            setup.mark_version_ran()
            self.toast("Environment ready"); self.stack.set_visible_child_name("install")
        self.run_bg("Preparing the environment" if first else "Repairing setup", fn, done)
    def after_change(self, title="Finishing up", later=None):
        self.run_bg(title, lambda r: setup.after_change(self.prefix, r), later=later)

    def _watch_unbridged(self, interval=30.0, sleep=time.sleep, rounds=None):
        """While the app is open, bridge plugins nobody is watching for. A program started from
        here is followed (_program_started, _manager_started), but not one the installer left
        running, nor one open since before this app was: Waves Central installed L2 that way and
        no DAW saw it (2026-12-15). One look is 0.2 s; each state of the folders is tried once."""
        pending = tried = None
        while rounds is None or rounds > 0:
            if rounds is not None: rounds -= 1
            sleep(interval)
            try:
                if self.busy or not self.is_ready(): pending = None; continue
                now = yabridge.plugin_signature(self.prefix)
                if now == tried or not yabridge.unbridged(self.prefix, now): pending = None; continue
                if now != pending: pending = now; continue         # still being copied: wait until it holds still
                tried, pending = now, None
                ui(lambda: self.after_change("Bridging new plugins", later="bridge"))
            except Exception: pending = None

    # ---- plugins page ------------------------------------------------------------------
    def build_plugins(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.daw_banner = Adw.Banner(revealed=False); box.append(self.daw_banner)
        # A yabridge from a distribution package (or the AUR) beside ours: the DAW may load that one and run
        # the plugins with the system Wine. Health has said so since v0.1.142, where it was missed (#37).
        self.sysyab_banner = Adw.Banner(revealed=False, button_label="Details"); box.append(self.sysyab_banner)
        self.sysyab_banner.connect("button-clicked", lambda *_: self.stack.set_visible_child_name("health"))
        # Sample libraries in ~/Downloads (SINE's default folder): one clean-up and they are gone.
        self.dl_banner = Adw.Banner(revealed=False, button_label="Details"); box.append(self.dl_banner)
        self.dl_banner.connect("button-clicked", lambda *_: self.stack.set_visible_child_name("health"))
        # "Do these all work?", for what was used and has no answer yet (compat.confirm_due says how rarely)
        self.confirm_strip, self._confirm_label = self._strip("Answer…", self.show_confirm, self.refuse_confirm); self._to_confirm = []
        box.append(self.confirm_strip)
        bar, self.plugins_search = _search_bar(lambda: self.refresh_plugins(cached=True))
        box.append(bar)
        page = Adw.PreferencesPage(vexpand=True); box.append(page)
        self.compat_group = Adw.PreferencesGroup(title="Compatibility")
        self.compat_row = Adw.ExpanderRow(title="What needed help, and why", subtitle="Nothing installed yet")
        self.compat_group.add(self.compat_row); page.add(self.compat_group); self._compat_rows = []
        self.product_groups = {}
        for v in vendors.all():
            g = Adw.PreferencesGroup(title=f"{v.name} products", description=f"Installed through {v.manager_name}." if v.manager_name else "")
            page.add(g); self.product_groups[v.id] = g
        self.bridged_group = Adw.PreferencesGroup(title="Bridged plugins", description="Available to Linux DAWs through yabridge (~/.vst, ~/.vst3, ~/.clap).")
        self.bridged_sort = Gtk.DropDown.new_from_strings(["By name", "Best rated first"])
        self.bridged_sort.set_valign(Gtk.Align.CENTER)
        self.bridged_sort.set_tooltip_text("Best rated first: by the stars people gave in VST Environment and StageRig; "
                                           "a plugin rated by many counts for more than one rated once")
        self.bridged_sort.connect("notify::selected", lambda *_: self.refresh_plugins(cached=True))
        self.bridged_group.set_header_suffix(self.bridged_sort)
        page.add(self.bridged_group)
        return box
    def _plugin_filter(self) -> Filter:
        return Filter(self.plugins_search.get_text() if hasattr(self, "plugins_search") else "")

    def _draw_dl_banner(self, dl):
        """The Plugins-page warning for sample libraries in (or lost from) ~/Downloads (downloadslib)."""
        dl = dl or {}
        if dl.get("missing"):
            what = " and ".join(f"{n} {label}" for _v, label, n in dl["missing"])
            self.dl_banner.set_title(f"{what} were downloaded into your Downloads folder and are gone. "
                                     "Download them again to a folder outside Downloads.")
        elif dl.get("present"):
            self.dl_banner.set_title("Sample libraries are kept in your Downloads folder: clearing it would delete them. "
                                     "Move them in the vendor's app.")
        self.dl_banner.set_revealed(bool(dl.get("missing") or dl.get("present")))
    def _draw_plugins(self, prods, notes, progs, bridged, dc, state, sysyab=(), dl=None):
        """Draw the plugins page from data already fetched. Separate from the
        fetch so the search box can re-draw without touching the prefix."""
        self._plugins_data = dict(prods=prods, notes=notes, progs=progs, bridged=bridged, dc=dc, state=state, sysyab=sysyab, dl=dl)
        self._draw_dl_banner(dl)
        if sysyab: self.sysyab_banner.set_title(f"A second yabridge is installed on this system ({sysyab[0]}). Your DAW may use it and run "
                                                "plugins with the wrong Wine: uninstall your distribution's yabridge package.")
        self.sysyab_banner.set_revealed(bool(sysyab))
        if state == "missing": self.daw_banner.set_title("Plugins are not bridged: a DAW would run them with the host's wine and damage the prefix — run Re-run setup / repair.")
        self.daw_banner.set_revealed(state != "active")
        for vid, g in self.product_groups.items():
            rows = []
            for x in self._plugin_filter().apply(prods.get(vid, []), lambda y: (y.name, y.kind, y.version)):
                flags = [("registered" if x.registered else "not registered", x.registered)]
                if x.licensed is not None: flags.append(("licensed" if x.licensed else "no license", x.licensed))
                sfx = [Gtk.Label(label=txt, valign=Gtk.Align.CENTER, css_classes=["caption", "dim-label" if ok else "warning"]) for txt, ok in flags]
                v = next((y for y in vendors.all() if y.id == vid), None)
                if v is not None and vendors.can_remove(v):
                    b = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Uninstall", css_classes=["flat"])
                    b.connect("clicked", lambda *_, v=v, n=x.name: self.remove_product(v, n, progs)); sfx.append(b)
                note = vendors.note_for(x.name, notes.get(vid, []))
                if note is not None and note.level == "works": note = None      # a pill only where there is something to say
                rows.append(_noted_row(GLib.markup_escape_text(x.name), GLib.markup_escape_text(f"{x.kind or '?'} {x.version}".strip()), note, sfx))
            g.set_visible(bool(rows)); self._fill(g, rows)
        # the compatibility list: every installed product or program with a note that is not plain "works"
        seen, crows, levels = set(), [], []
        items = [(v.id, x.name) for v in vendors.all() for x in prods.get(v.id, [])]
        items += [(v.id, x.name) for x in progs for v in [vendors.for_program(x)] if v is not None]
        found = [(name, vendors.note_for(name, notes.get(vid, []))) for vid, name in items]
        # programs no vendor module claims, drawing through DirectComposition (JUCE 8: Spitfire Audio)
        found += [(x.name, dcomp.note()) for x in progs if vendors.for_program(x) is None and dcomp.is_dcomp_program(x, dc)]
        for name, n in found:
            if n is None or n.level == "works" or name in seen: continue
            seen.add(name); levels.append(n.level)
            r = Adw.ActionRow(title=GLib.markup_escape_text(name), subtitle=GLib.markup_escape_text(n.text), subtitle_lines=0); r.add_suffix(_pill(n.level)); crows.append(r)
        for r in self._compat_rows: self.compat_row.remove(r)
        self._compat_rows = crows
        for r in crows: self.compat_row.add_row(r)
        parts = [f"{levels.count(k)} {vendors.LEVEL_LABELS[k]}" for k in ("patched", "limited", "cannot") if levels.count(k)]
        self.compat_row.set_subtitle(", ".join(parts) if parts else "Everything installed runs as is")
        self.compat_row.set_enable_expansion(bool(crows))
        if not any(prods.values()):
            g = next(iter(self.product_groups.values()), None)
            if g: g.set_visible(True); self._fill(g, [Adw.ActionRow(title="Nothing installed yet", subtitle="Open a vendor's manager from the Install tab")])
        shown = self._plugin_filter().apply(bridged, lambda b: (b.get("name"), b.get("info")))
        if getattr(self, "bridged_sort", None) is not None and self.bridged_sort.get_selected() == 1:
            shown = compat.rated_order(shown, lambda b: compat.item_of(b["name"]))
        def brow(b):
            r = Adw.ActionRow(title=GLib.markup_escape_text(b["name"]), subtitle=GLib.markup_escape_text(b["info"]))
            t = Gtk.Button(icon_name="preferences-system-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                           tooltip_text=f"Troubleshoot… — {recipes.UNNECESSARY}")
            t.connect("clicked", lambda *_, name=b["name"]: self.troubleshoot_plugin(name))
            item = compat.item_of(b["name"])
            avg, count = compat.rating_of(*item) if item else (0.0, 0)
            if count:                                   # everyone's stars (compat.refresh_ratings)
                r.add_suffix(Gtk.Label(label=f"★ {avg:.1f}", css_classes=["dim-label"], valign=Gtk.Align.CENTER,
                                       tooltip_text=compat.stars_text(avg, count) + ", given by people using VST Environment or StageRig"))
            w = self._works_button(*item) if item else None
            if w: r.add_suffix(w)
            r.add_suffix(t)
            return r
        brows = [brow(b) for b in shown]
        if not brows:
            brows.append(Adw.ActionRow(title="Nothing matches this search", subtitle="Clear the search box to see everything")
                         if self._plugin_filter().active else
                         Adw.ActionRow(title="No bridged plugins yet", subtitle="Install a product, then Bridge plugins now"))
        self._fill(self.bridged_group, brows)

    def refresh_plugins(self, cached=False):
        """Re-read the prefix and draw. cached=True re-draws from the last fetch,
        which is what the search box needs: no Wine calls per keystroke."""
        if not self.is_ready(): return
        if cached and getattr(self, "_plugins_data", None):
            self._draw_plugins(**self._plugins_data); return
        self.loading(self.bridged_group, *self.product_groups.values())
        def work():
            prods = {}
            for v in vendors.all():
                try: prods[v.id] = v.products(self.prefix)
                except Exception: prods[v.id] = []       # one vendor's broken catalogue: its list is empty, the page still draws
            notes = {}
            for v in vendors.all():
                try: notes[v.id] = v.product_notes(self.prefix)
                except Exception: notes[v.id] = []
            progs = programs.installed(self.prefix)
            bridged = yabridge.bridged(self.prefix)
            state, detail = yabridge.plugin_wine_status(self.prefix)
            try: dc = dcomp.program_exes(self.prefix)
            except Exception: dc = []
            try: sysyab = tuple(yabridge.system_installs())
            except Exception: sysyab = ()
            try: dl = downloadslib.status(self.prefix)
            except Exception: dl = None
            try: self._use_counts = compat.use_counts()          # for the "Works?" buttons (compat.ask_after)
            except Exception: pass
            try: compat.refresh_ratings(timeout=8)               # everyone's stars, fetched again every few hours
            except Exception: pass
            ui(lambda: (self._draw_plugins(prods, notes, progs, bridged, dc, state, sysyab, dl), self._draw_store_votes(), self.done_loading(), self.check_feedback(force=True)))
        self._read_page(work, "the plugins", self.bridged_group, *self.product_groups.values())

    # ---- programs page ------------------------------------------------------------------
    def _program_filter(self) -> Filter:
        return Filter(self.programs_search.get_text() if hasattr(self, "programs_search") else "")

    def build_programs(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        bar, self.programs_search = _search_bar(lambda: self.refresh_programs(cached=True),
                                                "Search by name, version or publisher")
        box.append(bar)
        page = Adw.PreferencesPage(vexpand=True); box.append(page)
        self.programs_group = Adw.PreferencesGroup(title="Installed programs", description="Everything with an installer record or a Start Menu shortcut in the prefix, plus the vendors' managers. Each also appears in your desktop's application menu. Drivers and other background components are grouped at the end.")
        page.add(self.programs_group)
        g = Adw.PreferencesGroup(title="Install")
        g.add(_menu_row("Install Windows software…", "Pick any installer (.exe or .msi), or plugins that come without one (a .zip, .vst3, .clap or VST2 .dll). A vendor's manager or product is recognized and installed with its fixes; anything else runs as a plain installer. Same as the Install tab's installer.", "document-open-symbolic",
                        lambda: self.pick_file("Choose an installer (.exe or .msi)", self.install_any, downloads=True),
                        [("Refresh the list and the app menu", lambda: self.run_bg("Updating the app menu", lambda r: menu.sync(self.prefix, r)))]))
        self._rows_limits = _row("What runs here", "Click for the limits of this environment.", "dialog-information-symbolic", lambda: self.toast(programs.LIMITS, 12))
        g.add(self._rows_limits)
        page.add(g); return box
    def _draw_programs(self, progs, notes, dc, um=(), hosts=()):
        """Draw the programs page from data already fetched, so the search box
        re-draws without re-reading the prefix. `um` holds the exe paths that are
        kept away from the window manager and `hosts` the exe names whose window
        is an embedded browser (both read once, off the UI thread)."""
        self._programs_data = dict(progs=progs, notes=notes, dc=dc, um=um, hosts=hosts)
        def build_row(x):
            sub = " · ".join(s for s in (x.version, x.publisher) if s) or ("" if x.exe else "no launcher known (uninstall only)")
            um_on = x.exe in um
            if um_on: sub = " · ".join(s for s in (sub, "window manager kept away") if s)
            sfx = []
            if x.exe and not x.background:     # every program it can start: a Works? button once it opened (_draw_store_votes)
                mv = next((m for m in vendors.with_manager() if m.is_manager_program(x)), None)
                app = (mv.manager_name if mv is not None else
                       next((n for n, p in stores.items() if p is x), None) or compat.app_name(x.name))
                slot = Gtk.Box(valign=Gtk.Align.CENTER); self._prog_vote_slots[app] = slot; sfx.append(slot)
                self._prog_vote_exes[app] = x.exe.rsplit("\\", 1)[-1]
            if x.exe:
                b = Gtk.Button(icon_name="media-playback-start-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Run", css_classes=["flat"])
                b.connect("clicked", lambda *_, prog=x: self.run_program(prog)); sfx.append(b)
            if x.uninstall:
                b = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Uninstall", css_classes=["flat"])
                b.connect("clicked", lambda *_, prog=x: self.uninstall_program(prog)); sfx.append(b)
            elif (xv := vendors.for_program(x)) is not None and vendors.can_remove(xv):
                b = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Uninstall", css_classes=["flat"])
                b.connect("clicked", lambda *_, v=xv, n=x.name: self.remove_product(v, n, [])); sfx.append(b)
            if unmanaged.supported(x):
                b = Gtk.Button(icon_name="preferences-system-symbolic", valign=Gtk.Align.CENTER,     # crossed wrench and screwdriver
                               tooltip_text=f"Troubleshoot… — {recipes.UNNECESSARY}", css_classes=["flat"])
                b.connect("clicked", lambda *_, prog=x: self.troubleshoot_program(prog, hosts)); sfx.append(b)
            v = vendors.for_program(x)
            note = vendors.note_for(x.name, notes.get(v.id, [])) if v is not None else None
            if note is None and v is None and dcomp.is_dcomp_program(x, dc): note = dcomp.note()
            if note is not None and note.level == "works": note = None      # a pill only where there is something to say
            row = _noted_row(GLib.markup_escape_text(x.name), GLib.markup_escape_text(sub), note, sfx)
            if x.exe: row.set_tooltip_text(x.exe)
            return row

        self._prog_vote_slots = {}; self._prog_vote_exes = {}
        # the store apps without a vendor module (vendors.STORES), by the program that is each one
        stores = {name: next((x for x in progs if name.lower() in x.name.lower() and x.exe), None) for name, _v, _u in vendors.STORES}
        matched = self._program_filter().apply(progs, lambda y: (y.name, y.version, y.publisher))
        # Drivers, runtimes and licence services are not what anyone came to the
        # page for, and they are the rows where a stray uninstall does the most
        # damage. Keep them, one expander down.
        front = [x for x in matched if not x.background]
        back = [x for x in matched if x.background]
        rows = [build_row(x) for x in front]
        if not rows and not back:
            rows.append(Adw.ActionRow(title="Nothing matches this search", subtitle="Clear the search box to see everything")
                        if self._program_filter().active else
                        Adw.ActionRow(title="No programs found", subtitle="Install one below, or a vendor's manager from the Install tab"))
        if back:
            exp = Adw.ExpanderRow(title=f"Background components ({len(back)})",
                                  subtitle="Drivers, runtimes and licence services other programs rely on. Nothing to open; uninstall only if you know you want it gone.")
            for x in back: exp.add_row(build_row(x))
            rows.append(exp)
        self._fill(self.programs_group, rows)
        # the Install tab's store rows: Open when the store app is installed
        for name, _vend, _url in vendors.STORES:
            prog = stores[name]
            self._store_prog[name] = prog
            self.store_open[name].set_visible(prog is not None)
            self.store_get[name].set_visible(prog is None)
        self._draw_store_votes()

    def refresh_programs(self, cached=False):
        if not self.is_ready(): return
        if cached and getattr(self, "_programs_data", None):
            self._draw_programs(**self._programs_data); return
        self.loading(self.programs_group)
        def work():
            progs = programs.installed(self.prefix)
            notes = {}
            for v in vendors.all():
                try: notes[v.id] = v.product_notes(self.prefix)
                except Exception: notes[v.id] = []
            try: dc = dcomp.program_exes(self.prefix)
            except Exception: dc = []
            # one hive read for every program's switch, not a registry query each
            try: on = unmanaged.applied_all(self.prefix)
            except Exception: on = set()
            um = {x.exe for x in progs if unmanaged.supported(x) and unmanaged.exe_name(x) in on}
            try: hosts = set(webview2.host_exes(self.prefix))      # cached scan: a stat per exe
            except Exception: hosts = set()
            ui(lambda: (self._draw_programs(progs, notes, dc, um, hosts), self.done_loading()))
        self._read_page(work, "the programs", self.programs_group)
    def run_program(self, prog):
        v = vendors.for_program(prog)
        if v is not None and v.is_manager_program(prog): return self.open_manager(v)
        go = lambda: self._launch(prog.name, lambda: programs.run(self.prefix, prog), lambda proc: self._program_started(prog, proc))
        if storenotice.is_store(prog): self.store_notice(prog.name, go)
        else: go()
    def _program_reopened(self, prog, proc):
        """An installer had started this program before its fixes; vstenv opened it again."""
        v = vendors.for_program(prog)
        if v is not None and v.is_manager_program(prog): self._manager_started(v, proc, set())
        else: self._program_started(prog, proc)
    def _program_started(self, prog, proc):
        exe = (prog.exe or "").rsplit("\\", 1)[-1]
        self.wait_cursor_until_window((exe,), prog.name)
        self._guard_launch((exe,), prog.name, lambda: programs.run(self.prefix, prog))
        # The one moment the user is looking at the window: if this is a
        # WebView2 app and it comes up blank, say what to do. Nothing watches
        # the window (that needs a display and would misfire headless), so
        # this is offered, not triggered -- a user staring at a white window
        # has no reason to go and open Health.
        self._webview2_hint(prog)
        def watch():           # a program may install plugins while it runs: bridge them as they appear, and at exit
            programs.watch_plugins(self.prefix, proc, lambda: ui(lambda: self.after_change(f"Bridging new plugins from {prog.name}", later="bridge")))
            ui(lambda: self.after_change(f"Bridging plugins after {prog.name}", later="bridge"))
        threading.Thread(target=watch, daemon=True).start()
    def store_notice(self, name, go):
        """Before a store app opens (its window would cover this one): close it when done."""
        if not storenotice.wanted(name): go(); return
        d = Adw.AlertDialog(heading=storenotice.heading(name), body=storenotice.body(name))
        again = Gtk.CheckButton(label="Don't show this again", halign=Gtk.Align.CENTER); d.set_extra_child(again)
        d.add_response("cancel", "Cancel"); d.add_response("open", f"Open {name}")
        d.set_response_appearance("open", Adw.ResponseAppearance.SUGGESTED); d.set_default_response("open"); d.set_close_response("cancel")
        def picked(_d, r):
            if r != "open": return
            if again.get_active(): storenotice.hide()
            go()
        d.connect("response", picked); d.present(self)
    def _size_row(self):
        """Health ▸ Display: how large Windows programs and plugins are drawn (scaling.py)."""
        from . import scaling
        b = wine.installed_build(); p = wine.Prefix(paths.PREFIX, b) if b else None      # as the switch below: self.prefix comes later
        choice = scaling.state(p)[0] if p is not None and p.exists else scaling.AUTO
        keys = list(scaling.CHOICES)
        if choice not in keys: keys.append(choice)             # a size set with winecfg or the command line
        row = self.size_row = Adw.ComboRow(title="Size of programs and plugins",
                                           subtitle="Automatic follows your desktop. Reopen a program or plugin to see a change.",
                                           model=Gtk.StringList.new(["Automatic" if k == scaling.AUTO else f"{k}%" for k in keys]))
        row.set_selected(keys.index(choice)); row.vstenv_keys = keys
        row.connect("notify::selected", lambda w, *_: self.set_size(w.vstenv_keys[w.get_selected()]))
        return row

    def set_size(self, choice):
        from . import scaling
        if self.prefix is None or not self.prefix.exists:
            if choice != scaling.AUTO: self.toast("Run setup first"); self.size_row.set_selected(0)
            return
        if choice == scaling.state(self.prefix)[0]: return
        def work(r):
            if scaling.apply(self.prefix, r, choice): self.toast("Close and reopen programs and plugins to see the new size", 8)
        self.run_bg("Size of Windows programs and plugins", work)

    def set_software_gl(self, on):
        """Health ▸ Repair's switch: software GL for every WebView2 app, their
        flags rewritten now, so the next launch has them -- no setup run needed."""
        from . import webview2
        if on == webview2.software_gl(self.prefix): return            # the switch being put back, or shown
        if self.prefix is None: self.toast("Run setup first"); self.softgl_switch.set_active(False); return
        def work(r):
            done = webview2.set_software_gl(self.prefix, on, r)
            if done: self.toast(webview2.restart_note(done), 8)
        self.run_bg(f"{webview2.SOFTWARE_GL_LABEL}: {'on' if on else 'off'}", work)

    def startup_id(self, name: str) -> str | None:
        """A startup-notification id stamped with the X time of the user's last
        input to this GUI -- the click that launches the program. Wine puts
        that time on the new window, and the window manager then focuses it
        only if the user has not moved on since (see Prefix.wine_env)."""
        try:
            gi.require_version("GdkX11", "4.0")
            from gi.repository import GdkX11
            disp = Gdk.Display.get_default()
            if not isinstance(disp, GdkX11.X11Display): return None
            t = disp.get_user_time()
        except Exception: return None
        if not t: return None
        slug = "".join(c if c.isalnum() else "-" for c in name)[:32]
        return f"vstenv-{os.getpid()}-{slug}_TIME{t}"

    _sid_lock = threading.Lock()
    def with_startup_id(self, sid, launch):
        """Run `launch()` with DESKTOP_STARTUP_ID set to `sid` (from startup_id, taken on
        the window's thread) for it, then restore. One launch at a time holds the variable."""
        with self._sid_lock:
            prev = os.environ.get("DESKTOP_STARTUP_ID")
            if sid: os.environ["DESKTOP_STARTUP_ID"] = sid
            try: return launch()
            finally:
                if sid:
                    if prev is None: os.environ.pop("DESKTOP_STARTUP_ID", None)
                    else: os.environ["DESKTOP_STARTUP_ID"] = prev

    def _launch(self, name, launch, then):
        """Start a program without freezing the window: the id comes from the click (window's
        thread), the slow part -- checks in the prefix, Wine starts, a process scan -- runs
        in a thread, and `then(proc)` is back on the window's thread. The window used to
        stand still for seconds before even saying "is starting"."""
        sid = self.startup_id(name)
        self.toast(f"{name} is starting…"); self.starting(name, seconds=30)
        def go():
            try: proc = self.with_startup_id(sid, launch)
            except Exception as e:
                self.toast(str(e)); ui(lambda: self.started(name)); return
            ui(lambda: then(proc))
        threading.Thread(target=go, daemon=True, name="launch").start()

    def _guard_launch(self, exe_names, name, relaunch):
        """A launch that wedges the Wine session (nothing new gets a window) is
        healed by closing what was just launched and launching it again; do
        that in the background and say so. See launchguard."""
        from . import launchguard
        exe_names = tuple(x for x in exe_names if x)
        if not exe_names: return
        def work():
            try: result = launchguard.guard(self.prefix, exe_names, relaunch)
            except Exception: return
            msg = launchguard.message(result, name)
            if msg: self.toast(msg, 10)
            if result == "recovered": ui(self.refresh_health)
        threading.Thread(target=work, daemon=True).start()

    def _webview2_hint(self, prog):
        """Tell a user whose WebView2 window may come up blank what to try.

        Shown once per session, a few seconds after launch so it lands while
        the window is on screen, and only when the software-GL flag is not
        already on."""
        from . import webview2
        if webview2.software_gl(self.prefix): return
        if getattr(self, "_wv2_hinted", False): return
        exe = (prog.exe or "").rsplit("\\", 1)[-1]
        try:
            if exe not in set(webview2.host_exes(self.prefix)): return
        except Exception:
            return
        try:
            if recipes.effective(self.prefix, "programs", exe)["browser_software_gl"][0] == "on": return
        except Exception:
            pass
        self._wv2_hinted = True
        GLib.timeout_add_seconds(12, lambda: (self.toast(
            f"If its window stays blank, close it, press Troubleshoot beside it and set '{recipes.KNOB_LABEL['browser_software_gl']}' to On. "
            f"If several apps do it: Health \u25b8 Repair \u25b8 '{webview2.SOFTWARE_GL_LABEL}'.", 15), False)[1])

    def uninstall_program(self, prog):
        """Confirm first: the trash icon sits next to Run, and a mis-click here
        removes software the user paid for."""
        v = vendors.for_program(prog)
        extra = ""
        if v is not None and v.is_manager_program(prog):
            extra = (f"\n\n{prog.name} is {v.name}'s manager: without it you cannot install, update or "
                     f"authorise that vendor's products from here until you install it again.")
        d = Adw.AlertDialog(heading=f"Uninstall {prog.name}?",
                            body=f"This runs the program's own uninstaller in the prefix. Anything it has "
                                 f"downloaded or authorised may go with it, and reinstalling may mean "
                                 f"downloading and signing in again.{extra}")
        d.add_response("cancel", "Cancel")
        d.add_response("uninstall", "Uninstall")
        d.set_response_appearance("uninstall", Adw.ResponseAppearance.DESTRUCTIVE)
        d.set_default_response("cancel"); d.set_close_response("cancel")
        d.connect("response", lambda _d, resp: self._do_uninstall(prog) if resp == "uninstall" else None)
        d.present(self)

    def check_wine_session(self):
        """Show or hide the Restart Wine banner, checked off the UI thread."""
        from . import wedge
        def work():
            try: msg = wedge.trouble(self.prefix) if self.prefix else ""
            except Exception: msg = ""
            ui(lambda: (self.wine_banner.set_title(GLib.markup_escape_text(msg)), self.wine_banner.set_revealed(bool(msg))))
        threading.Thread(target=work, daemon=True, name="wine-session").start()

    def restart_wine(self):
        """Health → Restart Wine: what `vstenv wedge clear` does, confirmed first
        because it closes the plugins of a DAW that is playing."""
        from . import wedge
        d = Adw.AlertDialog(heading="Restart Wine?",
                            body="Every Windows program closes, and so do the Windows plugins in a DAW "
                                 "that is open: save your project first. Then Wine starts again and you "
                                 "can open the program again.")
        d.add_response("cancel", "Cancel")
        d.add_response("restart", "Restart Wine")
        d.set_response_appearance("restart", Adw.ResponseAppearance.DESTRUCTIVE)
        d.set_default_response("cancel"); d.set_close_response("cancel")
        def go(_d, resp):
            if resp != "restart": return
            def work(r):
                if not wedge.clear(self.prefix, r):
                    raise RuntimeError("Wine did not stop. Restart your computer, then open the program again.")
            self.run_bg("Restarting Wine", work,
                        lambda res, err: (not err) and (self.toast("Wine restarted: open the program again"), self.refresh_health(), self.check_wine_session()))
        d.connect("response", go)
        d.present(self)

    def files_in_use(self, h, updating=True, then=None):
        """A vendor's files are in use (inuse.py): say what to close, and offer to
        stop its helpers. Plugins in a DAW are only named. `then` (installing
        from this app) runs after the person chose to go on."""
        from . import inuse
        d = Adw.AlertDialog(heading=f"{h.vendor.name} can’t replace files that are in use" if updating
                            else f"Close {h.vendor.name}’s plugins first?",
                            body=inuse.message(h, updating))
        d.add_response("cancel", "Cancel" if then else "Not now")
        if then: d.add_response("anyway", "Install anyway")
        if h.helpers: d.add_response("close", "Close helpers" + (" and install" if then else ""))
        if h.helpers: d.set_response_appearance("close", Adw.ResponseAppearance.SUGGESTED)
        d.set_default_response("close" if h.helpers else "cancel"); d.set_close_response("cancel")
        def go(_d, resp):
            if resp == "anyway" and then: then(); return
            if resp != "close": return
            def done(res, err):
                if err: return
                self.toast(("Closed " + ", ".join(res) if res else "Nothing to close")
                           + ("" if then else (" — press Retry in the installer" if updating else "")), 8)
                if then: then()
            self.run_bg(f"Closing {h.vendor.name}’s helpers", lambda r: inuse.close_helpers(self.prefix, h, r), done)
        d.connect("response", go)
        d.present(self)

    def close_vendor_helpers(self):
        """Health → Close vendor helpers: for an update that says a file is in use
        and was not started from this app."""
        from . import inuse
        def work(r):
            hs = [inuse.holders(self.prefix, v) for v in vendors.all()]
            gone = []
            for h in hs:
                if h.helpers: gone += inuse.close_helpers(self.prefix, h, r)
            plugins = [x for h in hs for x in h.plugins]
            return gone, plugins
        def done(res, err):
            if err or res is None: return
            gone, plugins = res
            msg = ("Closed " + ", ".join(gone)) if gone else "No vendor helper was running"
            if plugins: msg += "; still loaded in a DAW: " + ", ".join(Path(x).stem for x in plugins)
            self.toast(msg, 10); self.refresh_health()
        self.run_bg("Closing vendor helpers", work, done)

    def remove_environment(self):
        """Delete the prefix and everything setup made, then close: the next start
        sets up fresh (teardown.py)."""
        from . import teardown
        d = Adw.AlertDialog(heading="Remove the environment?",
                            body=f"This deletes the Windows prefix with every program, plugin, library and sign-in in it, the app's Wine, "
                                 f"its bridged plugins in your DAWs' folders, and its menu and file manager entries ({paths.DATA}).\n\n"
                                 "Licences stay on your vendor accounts, and yabridge stays installed. The app closes afterwards; "
                                 "open it again to set up fresh. Close your DAW first.")
        d.add_response("cancel", "Cancel"); d.add_response("remove", "Remove everything")
        d.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE); d.set_default_response("cancel"); d.set_close_response("cancel")
        def done(_res, err):
            if err: return
            a = Adw.AlertDialog(heading="The environment was removed", body="Open the app again to set up fresh.")
            a.add_response("close", "Close the app"); a.connect("response", lambda *_: self.get_application().quit()); a.present(self)
        d.connect("response", lambda _d, resp: self.run_bg("Removing the environment",
                                                          lambda r: teardown.remove_environment(self.prefix, r), done) if resp == "remove" else None)
        d.present(self)
    def remove_product(self, v, name, progs):
        """Uninstall a product its vendor's manager installed: through its own
        uninstaller when it registered one, then whatever the vendor module knows
        is left (files, registry, the manager's record), so the manager offers a
        plain Install again rather than Repair."""
        plan = v.removal_plan(self.prefix, name)
        prog = next((x for x in progs if x.uninstall and name.lower() in x.name.lower()), None)
        if plan is None and prog is None: self.toast(f"Nothing of {name} left to remove"); return
        where = [str(d) for d in (plan or {}).get("dirs", [])] + [str(f) for f in (plan or {}).get("files", [])]
        lines = "\n".join("• " + w.split("/drive_c/", 1)[-1] for w in where[:8]) + ("\n• …" if len(where) > 8 else "")
        body = ((f"Runs {prog.name}'s own uninstaller, then deletes what is left:\n" if prog else "Deletes:\n") + (lines or "• its registry entries")
                + f"\n\nIts licence stays on your {v.name} account; {v.manager_name or 'the manager'} can install it again.")
        d = Adw.AlertDialog(heading=f"Uninstall {name}?", body=body)
        d.add_response("cancel", "Cancel"); d.add_response("remove", "Uninstall")
        d.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE); d.set_default_response("cancel"); d.set_close_response("cancel")
        def work(r):
            if prog is not None: programs.uninstall(self.prefix, prog, r)
            if v.removal_plan(self.prefix, name) is not None: v.remove_product(self.prefix, name, r)
            setup.after_change(self.prefix, r)
        d.connect("response", lambda _d, resp: self.run_bg(f"Uninstalling {name}", work,
                                                          lambda _res, err: None if err else self.toast(f"{name} removed — restart {v.manager_name or 'the manager'} to see it"))
                  if resp == "remove" else None)
        d.present(self)
    def _do_uninstall(self, prog):
        self.run_bg(f"Uninstalling {prog.name}", lambda r: (programs.uninstall(self.prefix, prog, r), setup.after_change(self.prefix, r)))
    def troubleshoot_program(self, prog, hosts=()):
        """The settings this program can be given (recipes.py), in a dialog."""
        exe = unmanaged.exe_name(prog)
        TroubleshootDialog(self, "programs", exe, prog.name, version=prog.version,
                           exe_path=self.prefix.to_host(prog.exe), is_browser=exe in set(hosts)).present(self)

    def troubleshoot_plugin(self, name):
        TroubleshootDialog(self, "plugins", name, name).present(self)

    def apply_recipe(self, kind, key, label, settings, exe_path=None):
        """Write a dialog's choice to the prefix. A program's settings are a few
        registry values; a plugin's go through the host launcher's override
        file, which the after-install pass rewrites."""
        said = ", ".join(f"{k}={v}" for k, v in settings.items()) or "back to what the app detected"
        if kind == "programs":
            def work():
                try: recipes.apply_program(self.prefix, key, settings, None, exe_path)
                except Exception as e: self.toast(f"Could not change {label}: {str(e)[:80]}"); return
                self.toast(f"{label}: {said} — restart it to see the change", 6)
                ui(lambda: self.refresh_programs())
            threading.Thread(target=work, daemon=True).start()
        else:
            def done(_r, err):
                if not err: self.toast(f"{label}: {said} — reload it in your DAW to see the change", 6)
            self.run_bg(f"Applying the recipe for {label}", lambda r: setup.after_change(self.prefix, r, force=True), done)
    def install_program(self, path, remedy=None):
        """Run an installer; with `remedy`, run it again the way a remedy says.
        A failure opens the remedies dialog; a success after a remedy keeps it
        for this file and offers to share it."""
        def work(r):
            # A tuple here would evaluate both halves: a failed install would
            # still run the environment pass, spending a minute bridging and
            # syncing menus for something that was not installed.
            programs.install(self.prefix, path, r, remedy=remedy)
            setup.after_change(self.prefix, r)
        def done(_result, err):
            if isinstance(err, programs.InstallCancelled):
                self.toast(f"{Path(path).name} was cancelled — nothing was changed")
            elif isinstance(err, programs.InstallFailed):
                self.toast(f"{Path(path).name} failed — the environment was left alone")
                ui(lambda: InstallFailedDialog(self, path, err).present(self))
            elif not err and remedy:
                self.remedy_worked(path, remedy)
        self.run_bg(f"Installing {Path(path).name}" + (f" ({remedies_label(remedy)})" if remedy else ""), work, done)

    def remedy_worked(self, path, remedy):
        """Keep the remedy for this installer file, and ask about sharing it."""
        name = Path(path).name
        try: recipes.set_choice(self.prefix, "installs", name, **remedy)
        except Exception: pass
        d = Adw.AlertDialog(heading=f"{name} installed",
                            body=f"It worked with: {remedies_label(remedy)}. That is kept for this file, so installing it again "
                                 "just works.\n\nShare it? It goes to the community library, and every VST Environment applies it to "
                                 "this installer by itself from tomorrow. It carries the file's name, your sentence, and this machine's "
                                 "graphics, desktop and versions; nothing about you but your first name. The first time, your browser "
                                 "asks you to sign in with Google.")
        # Without this the next person sees that something worked, and not what was wrong.
        symptom = Gtk.Entry(placeholder_text="What went wrong before, in a sentence"); d.set_extra_child(symptom)
        d.add_response("later", "Not now"); d.add_response("share", "Share this fix…")
        d.set_response_appearance("share", Adw.ResponseAppearance.SUGGESTED); d.set_default_response("share"); d.set_close_response("later")
        def resp(_d, r):
            if r == "share":
                self.library_call(lambda: library.share("installs", name, remedy, symptom.get_text().strip(), None, recipes.environment(self.prefix)),
                                  lambda res: ("Thank you: the library already had this fix, and now knows it worked for you too" if res.get("same")
                                               else f"Shared, thank you: {name}'s fix is offered to everyone who installs it within a day"))
        d.connect("response", resp); d.present(self)

    def ask_sign_in(self):
        """Called off the main thread: shows the sign-in dialog and waits for it.
        Returns "google" (the person chose it), "email" (they are signed in now) or None (they closed it)."""
        chosen = {}; done = threading.Event()
        def finish(how): chosen.setdefault("how", how); done.set()
        ui(lambda: SignInDialog(self, finish).present(self))
        done.wait()
        return chosen.get("how")

    def library_call(self, work, said, after=None):
        """Runs `work()` (a library call) off the main thread, signing in first
        when there is no session -- the browser opens, and the call waits for it
        -- and toasts `said(result)`, or what went wrong."""
        def go():
            try:
                if not library.signed_in():
                    # Google, or (where the library can send mail) a code by email for people without a Google account
                    how = self.ask_sign_in() if library.sign_in_ways()["email"] else "google"
                    if how is None: return
                    if how == "google":
                        self.toast("Your browser is opening Google's sign-in page. Choose an account there and come back.", timeout=8)
                        library.sign_in(lambda url: ui(lambda: Gtk.UriLauncher(uri=url).launch(self, None, None)))
                result = work()
            except library.LibraryError as e: self.toast(str(e), timeout=8); return
            except Exception as e: self.toast(f"The library call failed: {e}", timeout=8); return
            self.toast(said(result), timeout=8)
            if after: after()
        threading.Thread(target=go, daemon=True).start()

    # ---- install page -------------------------------------------------------------------
    def build_install(self):
        # One funnel: any downloaded installer goes through install_any, which
        # recognizes vendor managers and products and applies their fixes --
        # the user never has to know which kind of installer they picked.
        page = Adw.PreferencesPage(vexpand=True); self.open_rows = {}; self.get_rows = {}
        self.install_search = search = GroupSearch("Search installs and vendor stores")
        g = search.watch(Adw.PreferencesGroup(title="Install"))
        g.add(_menu_row("Install Windows software…",
                        "Pick any installer (.exe or .msi), or plugins that come without one (a .zip, .vst3, .clap or VST2 .dll). A vendor's manager or product is recognized and installed with its fixes; anything else runs as a plain installer. Plugins are bridged either way.",
                        "document-open-symbolic",
                        lambda: self.pick_file("Choose an installer or plugin (.exe, .msi, .zip, .vst3, .clap, .dll)", self.install_any, downloads=True),
                        [("Install plugins from a folder…", self.pick_plugin_folder),
                         ("Add a plugin folder", self.pick_folder),
                         ("Bridge plugins now", self.sync),
                         ("Rescue a stuck install", self.rescue_installs),
                         ("Finish interrupted installs", self.finish_installs),
                         ("Install the .NET runtime (Wine Mono)", self.install_mono)]))
        page.add(g)
        g = search.watch(Adw.PreferencesGroup(title="Vendor stores",
                                 description="Each vendor's own app: sign in, then install and update its products there. New plugins are bridged as they appear."))
        for v in vendors.with_manager():
            o = _row(f"Open {v.manager_name}", "Sign in, install or update products.", "go-next-symbolic", lambda v=v: self.open_manager(v))
            o.set_visible(False); self.open_rows[v.id] = o; g.add(o)
            gr = _row(f"Get {v.manager_name} from {v.name}", "Download it, then pick it under “Install Windows software…” above.",
                      "web-browser-symbolic", lambda v=v: self.open_url(v.download_page))
            self.get_rows[v.id] = gr; g.add(gr)
        # store-like apps without a manager module: ordinary programs, same listing
        self.store_open = {}; self.store_get = {}; self._store_prog = {}
        for name, vend, url in vendors.STORES:
            o = _row(f"Open {name}", f"{vend}'s store app.", "go-next-symbolic", lambda n=name: self.open_store(n))
            o.set_visible(False); self.store_open[name] = o; g.add(o)
            gr = _row(f"Get {name} from {vend}", "Download it, then pick its installer under “Install Windows software…” above.",
                      "web-browser-symbolic", lambda u=url: self.open_url(u))
            self.store_get[name] = gr; g.add(gr)
        page.add(g)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(search.bar); box.append(search.empty); box.append(page)
        return box
    def open_store(self, name):
        prog = self._store_prog.get(name)
        if prog is None: self.toast(f"{name} is not installed yet"); return
        self.run_program(prog)
    def open_url(self, url):
        if url: Gtk.UriLauncher(uri=url).launch(self, None, lambda l, res: l.launch_finish(res))
    def install_manager(self, v, path):
        def fn(r):
            b = wine.provision(r); self.prefix = self.prefix or wine.Prefix(paths.PREFIX, b)
            v.install_manager(self.prefix, path, r); setup.after_change(self.prefix, r); return True
        def done(res, err):
            if not err and not self.task.reporter.failed: self.toast(f"{v.manager_name} installed — open it to sign in"); self.stack.set_visible_child_name("install")
        self.run_bg(f"Installing {v.manager_name} from {path.name}", fn, done)
    def install_product(self, v, path):
        def fn(r):
            res = v.install_product(self.prefix, path, r); setup.after_change(self.prefix, r); return res
        self.run_bg(f"Installing {path.name}", fn, lambda res, err: self.toast(f"{res['name']} installed ({res['method']})") if res else None)
    def install_opened(self, path: Path):
        """Install a file the desktop handed us (a double-clicked .exe/.msi).

        The prefix may not exist yet on a first run, and setup may still be
        going, so this waits for the app to be ready instead of failing with
        "run setup first" at the moment someone just asked for an install."""
        if not path.exists():
            self.toast(f"{path.name} is gone"); return
        from . import transfer
        if transfer.SUFFIX in path.name.lower():
            self.copy_from(path); return
        if path.suffix.lower() not in (".exe", ".msi") and not plugfiles.handles(path):
            self.toast(f"{path.name} is not a Windows installer or plugin"); return
        self.stack.set_visible_child_name("install")

        def go():
            if self.is_ready() and not self.busy:
                self.toast(f"Installing {path.name}")
                self.install_any(path)          # a Path, as the file picker passes
                return False          # done, stop polling
            if not self.is_ready() and not self.busy:
                # Nothing is running and we are still not ready: setup has not
                # been done yet, and install_any would only fail.
                self.run_setup()
            return True               # keep waiting
        if go(): GLib.timeout_add_seconds(2, go)

    def install_any(self, path):
        """The one install funnel: recognize what the picked installer is and run
        the matching flow with its fixes, saying what was recognized.

        Takes a path as str or Path; the flows below want a Path."""
        path = Path(path)
        # A vendor's package before plugin files: a Steinberg product is a zip too
        # (Cubase 16's was unpacked as a plugin archive and offered three installers)
        kind, v = vendors.classify_installer(path)
        if kind == "program" and plugfiles.handles(path):
            self.install_plugin_files(path); return
        if kind == "manager":
            self.toast(f"Recognized the {v.manager_name} installer — installing it with {v.name}'s fixes")
            self._unless_in_use(v, lambda: self.install_manager(v, path))
        elif kind == "product":
            self.toast(f"Recognized a {v.name} product installer")
            self._unless_in_use(v, lambda: self.install_product(v, path))
        else:
            self.install_program(path)
    def _unless_in_use(self, v, go):
        """Before installing a vendor's file: if its plugins are loaded in a DAW or
        its helpers run, the installer would stop on "files in use" -- say so
        first (inuse.py). The process scan runs off the main loop."""
        from . import inuse
        def check():
            try: h = inuse.holders(self.prefix, v) if self.prefix is not None and self.prefix.exists else None
            except Exception: h = None
            ui(lambda: self.files_in_use(h, updating=False, then=go) if h else go())
        threading.Thread(target=check, daemon=True, name="in-use-check").start()
    def install_plugin_files(self, path: Path):
        """Plugins that come without an installer: a .zip (or .7z, .rar), a
        .vst3/.clap/.dll, or a folder. Copied into the standard plugin folders
        and bridged; an archive holding an installer instead runs that."""
        def work(r):
            res = plugfiles.install(self.prefix, path, r)
            if res.installed: setup.after_change(self.prefix, r)
            return res
        def done(res, err):
            if err or res is None: return
            left = "; left out " + ", ".join(f"{n} ({why})" for n, why in res.skipped) if res.skipped else ""
            if res.installed:
                names = ", ".join(sorted({t.name.rsplit(".", 1)[0] for _f, t in res.installed}))
                fmts = "/".join(sorted({f for f, _t in res.installed}))
                self.toast(f"Installed and bridged {names} ({fmts}){left}", 10)
            elif len(res.installers) == 1:
                self.toast(f"{path.name} holds an installer — running {res.installers[0].name}")
                self.install_any(res.installers[0])
            elif res.installers:
                self.toast(f"{path.name} holds several installers — pick the one to run")
                d = Gtk.FileDialog(title="Choose the installer to run", initial_folder=Gio.File.new_for_path(str(res.installers[0].parent)))
                def on(dlg, r_):
                    try: f = dlg.open_finish(r_)
                    except GLib.Error: return
                    self.install_any(Path(f.get_path()))
                d.open(self, None, on)
            else:
                self.toast(f"No 64-bit Windows plugin or installer in {path.name}{left}", 10)
        self.run_bg(f"Installing plugins from {path.name}", work, done)
    def pick_plugin_folder(self):
        d = Gtk.FileDialog(title="Choose a plugin folder (a .vst3 bundle or an unpacked download)")
        dl = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
        if dl: d.set_initial_folder(Gio.File.new_for_path(dl))
        def on(dlg, res):
            try: f = dlg.select_folder_finish(res)
            except GLib.Error: return
            path = Path(f.get_path())
            if plugfiles.handles(path): self.install_plugin_files(path)
            else: self.toast(f"No Windows plugin in {path.name}")
        d.select_folder(self, None, on)
    def open_manager(self, v):
        if not self.is_ready(): self.toast("Run setup first"); return
        from . import launchwait
        seen = {}
        def launch():
            if not v.manager_installed(self.prefix): raise RuntimeError(f"{v.manager_name} is not installed yet — get it from {v.name} and pick the installer here")
            seen["before"] = launchwait.running_pids(self.prefix, v.manager_exe_names())
            return v.launch_manager(self.prefix)
        self.store_notice(v.manager_name, lambda: self._launch(v.manager_name, launch, lambda proc: self._manager_started(v, proc, seen["before"])))
    def _manager_started(self, v, proc, before):
        from . import launchwait
        launchwait.watch_and_resync(self.prefix, v.manager_exe_names(), before=before, on_outcome=lambda _o: ui(self._draw_store_votes))
        t0 = time.time()
        self.wait_cursor_until_window(v.manager_exe_names(), v.manager_name)
        self._guard_launch(v.manager_exe_names(), v.manager_name, lambda: v.launch_manager(self.prefix))
        def in_use():
            # The manager updating itself or a product while the vendor's files are
            # held (a plugin in a DAW, its helper): say so the moment it starts.
            from . import inuse
            inuse.watch(self.prefix, v, lambda: proc.poll() is None, lambda h, _inst: ui(lambda: self.files_in_use(h)))
        threading.Thread(target=in_use, daemon=True, name="in-use-watch").start()
        def watch():
            # While the manager runs: rescue an install it drives that stopped making
            # progress, and bridge plugins as they appear (people install a product and
            # leave the manager open, then wonder why the DAW cannot see it).
            w = None; self.activity("manager", f"{v.manager_name} is open")
            try: seen = yabridge.plugin_signature(self.prefix)
            except Exception: seen = None
            while proc.poll() is None:
                try:
                    w, stalled, pids = v.watch_installs(self.prefix, w)
                    self.activity("manager", f"{v.manager_name} is installing… (watched, {w.quiet_for():.0f}s without progress)" if pids and w.quiet_for() >= 30
                                  else f"{v.manager_name} is installing…" if pids else f"{v.manager_name} is open")
                    if stalled and pids:
                        w = None
                        def rescued(res, err):
                            if err or not res: return
                            self.toast("Finished " + ", ".join(x.get("name", "?") for x in res) + " from its staged files; the manager may still say it failed", 10)
                        ui(lambda: self.run_bg("An installer stopped responding — finishing it",
                                               lambda r: (lambda res: (setup.after_change(self.prefix, r), res)[1])(v.rescue_installs(self.prefix, r)),
                                               rescued, later=f"rescue:{v.id}"))
                except Exception: pass
                try:
                    if seen is not None:
                        now = yabridge.plugin_signature(self.prefix)
                        if now != seen and now:
                            added = len(now - seen); seen = now
                            if added: ui(lambda n=added: self.after_change(f"Bridging {n} newly installed plugin{'s' if n != 1 else ''}", later="bridge"))
                except Exception: pass
                try: proc.wait(timeout=15)             # not a sleep: its end is seen when it happens
                except subprocess.TimeoutExpired: pass
            proc.wait(); ended = time.time(); self.activity("manager", None)
            # a second copy hands over to the one already open and exits within seconds
            if ended - t0 < 15: self.toast(f"{v.manager_name} is already open"); return
            ui(lambda: self.run_bg(f"Finishing up after {v.manager_name}", lambda r: (v.finish_installs(self.prefix, r, since=t0), setup.after_change(self.prefix, r)),
                                   lambda _res, err: err or self.after_store(v), later=f"finish:{v.id}"))
        threading.Thread(target=watch, daemon=True).start()
    def after_store(self, v):
        """A store app closed and its plugins are bridged: say what the person still has to do, if anything."""
        def look():
            try: said = v.closing_note(self.prefix)
            except Exception: said = None
            if not said: return
            def show():
                d = Adw.AlertDialog(heading=said[0], body=said[1]); d.add_response("ok", "OK"); d.present(self)
            ui(show)
        threading.Thread(target=look, daemon=True).start()
    def pick_file(self, title, cb, downloads=False):
        d = Gtk.FileDialog(title=title)
        dl = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
        if downloads and dl: d.set_initial_folder(Gio.File.new_for_path(dl))
        def on(dlg, res):
            try: f = dlg.open_finish(res)
            except GLib.Error: return
            cb(Path(f.get_path()))
        d.open(self, None, on)
    def install_mono(self):
        from . import mono
        if not self.is_ready(): self.toast("Run setup first"); return
        self.run_bg("Installing the .NET runtime (Wine Mono)", lambda r: mono.install(self.prefix, r))
    def pick_folder(self):
        d = Gtk.FileDialog(title="Choose plugin folder", initial_folder=Gio.File.new_for_path(str(self.prefix.drive_c / "Program Files")))
        def on(dlg, res):
            try: f = dlg.select_folder_finish(res)
            except GLib.Error: return
            self.run_bg("Bridging plugins", lambda r: yabridge.sync(self.prefix, r, extras=[f.get_path()]))
        d.select_folder(self, None, on)
    def sync(self): self.after_change("Bridging plugins")
    def rescue_installs(self):
        """Stop an installer that has stopped making progress and finish it from
        what it already downloaded.

        Different from "Finish interrupted installs", which completes an
        install whose payload is already unpacked and whose installer is gone.
        This one is for a setup still sitting there doing nothing -- a vendor's
        manager drives it, and may stay open throughout: the rescue kills the
        setup and finishes from what it staged whether or not the manager runs."""
        def fn(r):
            res = []
            for v in vendors.all(): res += v.rescue_installs(self.prefix, r)
            if not res:
                r.step("Stuck installs")
                r.skip("none found — an installer still downloading or genuinely working is left alone")
            else:
                setup.after_change(self.prefix, r)
            return res
        def done(res, err):
            if err: return
            if res: self.toast(f"Rescued {len(res)} install(s)")
            else: self.toast("No stuck installer found")
        self.run_bg("Rescuing a stuck install", fn, done)

    def finish_installs(self):
        def fn(r):
            res = []
            for v in vendors.all(): res += v.finish_installs(self.prefix, r)
            if not res: r.step("Interrupted installs"); r.skip("none found")
            setup.after_change(self.prefix, r); return res
        self.run_bg("Finishing interrupted installs", fn)

    # ---- health page --------------------------------------------------------------------
    def build_health(self):
        page = Adw.PreferencesPage(vexpand=True)
        self.health_search = search = GroupSearch("Search checks and repairs")
        self.health_group = Adw.PreferencesGroup(title="Checks"); page.add(search.watch(self.health_group))
        g = Adw.PreferencesGroup(title="Speed")
        g.add(_row("Speed up plugins", "Turns on the kernel's ntsync driver, so plugins with many threads (Kontakt) waste less CPU. Asks for your password once.",
                   "power-profile-performance-symbolic", lambda: self.enable_ntsync()))
        page.add(search.watch(g))
        g = Adw.PreferencesGroup(title="Display")
        g.add(self._size_row()); page.add(search.watch(g))
        g = Adw.PreferencesGroup(title="Repair")
        g.add(_row(RESTART_WINE, "When Windows programs no longer open, or open without a window. "
                   "Closes every Windows program and plugin, then starts Wine again.",
                   "view-refresh-symbolic", self.restart_wine))
        g.add(_row(CLOSE_HELPERS, "When a vendor’s update says a file is in use or access is denied. "
                   "Stops background helpers such as Arturia’s Software Center Agent; plugins in a DAW are left alone.",
                   "process-stop-symbolic", self.close_vendor_helpers))
        from . import webview2
        # For a computer whose graphics cannot paint any embedded browser window; one program alone has the same in its Troubleshoot window
        self.softgl_switch = Adw.SwitchRow(title=webview2.SOFTWARE_GL_LABEL,
                                           subtitle="Turn on when several vendor store apps open to a white or black window that takes no clicks. Their pages "
                                                    "are then drawn without the graphics card: a little slower, but it works where the fast way does not. "
                                                    "If only one app does it, use Troubleshoot beside it on the Programs page.")
        b = wine.installed_build()      # self.prefix is set after the pages are built: read the setting from the prefix on disk
        self.softgl_switch.set_active(webview2.software_gl(wine.Prefix(paths.PREFIX, b) if b else None))
        self.softgl_switch.connect("notify::active", lambda sw, *_: self.set_software_gl(sw.get_active())); g.add(self.softgl_switch)
        page.add(search.watch(g))
        g = Adw.PreferencesGroup(title="Audio", description="Programs already get sound through Wine's normal audio. WineASIO is an extra for programs "
                                 "that only use ASIO (Cubase) when you need less delay or more channels.")
        self.asio_switch = Adw.SwitchRow(title="WineASIO driver", subtitle="An ASIO driver over PipeWire or JACK. Programs then list it as WineASIO.")
        self.asio_switch.connect("notify::active", lambda *_: self.on_asio_switch()); g.add(self.asio_switch)
        g.add(_row("WineASIO settings", "Channels and buffer size. The driver's Control Panel button in a program opens the same window.",
                   "preferences-system-symbolic", self.open_asio_settings))
        page.add(search.watch(g))
        g = Adw.PreferencesGroup(title="Sign-in")
        g.add(_row("Fix browser sign-in", "A vendor's manager may sign in through your browser; this makes the link come back to it.", "system-users-symbolic",
                   lambda: self.run_bg("Registering the sign-in handlers", lambda rep: __import__(f"{APP_NAME}.urlschemes", fromlist=["x"]).register_all(self.prefix, rep))))
        page.add(search.watch(g))
        g = Adw.PreferencesGroup(title="Privacy")
        self.count_switch = Adw.SwitchRow(title="Check for updates",
                                          subtitle="Once a day the app asks the community library whether a newer version is out, and offers to install it. "
                                                   "It sends the app's version, your distribution's name and a random number made on this computer, "
                                                   "which also tells us how many people use it. Nothing about your plugins, programs, files or you.")
        self.count_switch.set_active(checkin.enabled())
        self.count_switch.connect("notify::active", lambda sw, *_: self.on_count_switch()); g.add(self.count_switch)
        self.compat_switch = Adw.SwitchRow(title="Share which plugins and apps work",
                                           subtitle="Helps others see which Windows plugins and vendor apps work with VST Environment, and tells us which "
                                                    "ones to look into and fix first. Sends each one's name, maker, version and whether it works, "
                                                    "never its folder.")
        self.compat_switch.set_active(compat.enabled()); self.compat_switch.set_sensitive(checkin.enabled())
        self.compat_switch.connect("notify::active", lambda sw, *_: self.on_compat_switch()); g.add(self.compat_switch)
        g.add(_row("See what is shared", "The exact list the switch above sends.", "document-properties-symbolic", self.show_compat_preview))
        self.logs_switch = Adw.SwitchRow(title="Send the log when something fails",
                                         subtitle="When a plugin or program crashes or will not open, its log is sent to us so we can fix it, with the versions of "
                                                  "Linux, Wine and your graphics. Your user name, folders and email addresses are taken out first. "
                                                  "Kept for 90 days, and never published.")
        self.logs_switch.set_active(compat.LOGS_ON.exists()); self.logs_switch.set_sensitive(checkin.enabled())
        self.logs_switch.connect("notify::active", lambda sw, *_: self.on_logs_switch()); g.add(self.logs_switch)
        self.questions_switch = Adw.SwitchRow(title="Ask me about problems I reported",
                                              subtitle="If we need to know more about a problem reported from this computer, the question is shown in this window. "
                                                       "You can answer it here or say no. We do not see who you are, and no email address is needed.")
        self.questions_switch.set_active(not questions.OFF.exists()); self.questions_switch.set_sensitive(checkin.enabled())
        self.questions_switch.connect("notify::active", lambda sw, *_: self.on_questions_switch()); g.add(self.questions_switch)
        self.scripts_switch = Adw.SwitchRow(title="Send unrecognised scripts to us",
                                            subtitle="Some Windows programs run small PowerShell scripts, and this app carries out the kinds it knows. "
                                                     "This sends us the ones it does not know, so we can add them. Your user name, serials and "
                                                     "passwords are taken out where the app recognises them. Off until you turn it on.")
        self.scripts_switch.set_active(psscripts.ON.exists()); self.scripts_switch.set_sensitive(checkin.enabled())
        self.scripts_switch.connect("notify::active", lambda sw, *_: self.on_scripts_switch()); g.add(self.scripts_switch)
        g.add(_row("See unrecognised scripts", "The exact text that would be sent. You can send it from there.", "document-properties-symbolic", self.show_scripts))
        g.add(_row("See what works for other users", "Opens the list on stagerig.org in your browser: the plugins and vendor apps other people run with "
                   "VST Environment, and what they say about each.", "adw-external-link-symbolic", self.open_works_page))
        page.add(search.watch(g))
        g = Adw.PreferencesGroup(title="Reporting a problem", description="If a check above cannot be fixed, send this with your report.")
        g.add(_row("Save a diagnostic report", "Writes a file to your home folder: this app's state and logs, with serials, licence tokens and your home path removed.", "document-save-symbolic", self.save_report))
        page.add(search.watch(g))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(search.bar); box.append(search.empty); box.append(page)
        return box
    def open_works_page(self):
        Gtk.UriLauncher(uri=WORKS_URL).launch(self, None, None)
    def on_count_switch(self):
        checkin.set_enabled(self.count_switch.get_active())
        self.compat_switch.set_sensitive(checkin.enabled())          # the plugin report rides on the check
        self.scripts_switch.set_sensitive(checkin.enabled()); self.logs_switch.set_sensitive(checkin.enabled())
        self.questions_switch.set_sensitive(checkin.enabled())
        threading.Thread(target=lambda: (checkin.check_in(), self.show_update_banner()), daemon=True).start()
    def on_compat_switch(self):
        compat.set_enabled(self.compat_switch.get_active())
        if compat.enabled() and self.prefix is not None:
            prefix = self.prefix
            threading.Thread(target=lambda: (checkin.check_in(), compat.report(prefix)), daemon=True).start()
    def on_logs_switch(self):
        compat.set_logs_enabled(self.logs_switch.get_active())
        if compat.logs_enabled(): self.drop_failure(); self.check_feedback(force=True)
    def on_scripts_switch(self):
        psscripts.set_enabled(self.scripts_switch.get_active())
        if psscripts.enabled() and self.prefix is not None:
            prefix = self.prefix
            threading.Thread(target=lambda: psscripts.auto_send(prefix), daemon=True).start()
    def show_scripts(self):
        """The scripts nobody has been sent yet, word for word, with a Send button (psscripts.py)."""
        if self.prefix is None: self.toast("Run setup first"); return
        prefix = self.prefix
        def fetch():
            try: items = psscripts.unsent(prefix)[:psscripts.MAX_SEND]; text = psscripts.preview(items)
            except Exception as e: items = []; text = f"Could not read the scripts: {e}"
            GLib.idle_add(lambda: (self._show_text("Unrecognised scripts", text, confirm=(lambda: self.send_scripts(items)) if items else None,
                                                   label="Send"), False)[1])
        threading.Thread(target=fetch, daemon=True).start()
    def send_scripts(self, items):
        """Sends what the window showed, nothing that turned up since."""
        prefix = self.prefix
        def work():
            try: n = psscripts.send(prefix, items); msg = f"Thank you: {n} script{'s' if n != 1 else ''} sent"
            except RuntimeError as e: msg = f"Not sent: {e}"
            GLib.idle_add(lambda: (self.toast(msg, 8), self.refresh_health(), False)[2])
        threading.Thread(target=work, daemon=True).start()
    # ---- "Works?": what the person says about a plugin or store app (compat.vote; no sign-in) ----
    def _works_label(self, fmt, name, uses=None):
        """What the Works? button for this plugin or program reads now; None when none is offered."""
        if not compat.can_vote(): return None
        mine = compat.my_vote(fmt, name)
        uses = (getattr(self, "_use_counts", {}) or {}).get((fmt, name.lower()), 0) if uses is None else uses
        if mine is None and uses < compat.ask_after(fmt): return None
        return ("Works?" if mine is None else "Works now?" if compat.ask_again(fmt, name) else "Works for you" if mine["verdict"] == "works"
                else compat.PROBLEMS.get(mine.get("problem"), "Doesn't work"))
    def _stars_row(self, fmt, name, pop):
        """'How good is it?': five stars, shared without a name; the same star again takes them back.
        Under it, everyone's average from the library."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=8)
        box.append(Gtk.Separator())
        box.append(Gtk.Label(label="How good is it? (optional)", xalign=0, css_classes=["dim-label"], margin_top=4))
        row = Gtk.Box(spacing=0); box.append(row)
        everyone = Gtk.Label(xalign=0, css_classes=["dim-label", "caption"]); box.append(everyone)
        mine = compat.my_rating(fmt, name)
        def show(avg, count):
            everyone.set_label(compat.stars_text(avg, count) or "Nobody has given it stars yet")
        show(*compat.rating_of(fmt, name))
        names = ("Poor", "Fair", "Good", "Very good", "Excellent")
        for n in range(1, 6):
            bt = Gtk.Button(label="★" if n <= mine else "☆", css_classes=["flat"],
                            tooltip_text=f"{n} star{'s' if n > 1 else ''}: {names[n - 1]}" + (" (click again to take back)" if n == mine else ""))
            bt.connect("clicked", lambda *_, n=n: give(0 if n == mine else n)); row.append(bt)
        def give(n):
            pop.popdown()
            def work():
                try: avg, count = compat.rate(fmt, name, n, vendor=self._plugin_vendor(fmt, name)); err = None
                except Exception as e: avg, count, err = 0.0, 0, str(e)
                def done():
                    self.toast(err if err else f"Thanks: your {n} star{'s' if n > 1 else ''} for {name} are shared, without your name." if n
                               else "Your stars are taken back.", **self._tell_button(fmt, name, not err and n >= tellothers.GOOD_STARS))
                    if not err: self.refresh_plugins(cached=True)
                ui(done)
            threading.Thread(target=work, daemon=True).start()
        return box
    def _plugin_vendor(self, fmt, name):
        """The maker of a plugin from the last read of the prefix, '' when not known."""
        try:
            for x in compat.plugins(self.prefix):
                if x["format"] == fmt and x["name"].lower() == name.lower(): return x["vendor"]
        except Exception: pass
        return ""
    def _tell_button(self, fmt, name, good):
        """The "Tell others…" button on the thank-you message, after a good answer only."""
        if not good or not tellothers.worth_telling(fmt, name): return {}
        return {"timeout": 8, "button": "Tell others…", "cb": lambda: self.tell_others(name)}
    def tell_others(self, name=None):
        """A short text to change, and the sites to post it on. The browser opens the site's own
        "new post" page; nothing is posted or sent from here (tellothers.py)."""
        d = Adw.Dialog(title="Tell others", content_width=480)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=18, margin_end=18, margin_top=6, margin_bottom=18)
        box.append(Gtk.Label(label="Change the text as you like, then choose a site. It opens in your browser, and nothing is posted until you post it there.",
                             xalign=0, wrap=True))
        tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=10, right_margin=10, top_margin=10, bottom_margin=10, accepts_tab=False)
        buf = tv.get_buffer(); buf.set_text(tellothers.text(name))
        box.append(Gtk.ScrolledWindow(child=tv, min_content_height=130, vexpand=True, css_classes=["card"]))
        message = lambda: buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        sites = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=3, min_children_per_line=2, homogeneous=True,
                            row_spacing=6, column_spacing=6)
        said = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label"])
        def opened(launcher, res):
            try: launcher.launch_finish(res)
            except GLib.Error: said.set_label("The browser did not open. Use Copy text, and paste it on the site.")
        def post(site, label):
            if site in tellothers.NO_TEXT:
                self.get_clipboard().set(message())
                said.set_label(f"{label} takes only a link from here. Your text is copied: paste it into the post.")
            else: said.set_label("")
            Gtk.UriLauncher(uri=tellothers.url(site, message())).launch(self, None, opened)
        def copy(): self.get_clipboard().set(message()); said.set_label("Copied. Paste it anywhere, such as a forum.")
        buttons = []
        for site, label in tellothers.SITES:
            b = Gtk.Button(label=label); b.connect("clicked", lambda *_, s=site, l=label: post(s, l)); sites.append(b); buttons.append(b)
        b = Gtk.Button(label="Copy text"); b.connect("clicked", lambda *_: copy()); sites.append(b); buttons.append(b)
        def changed(*_):
            said.set_label(tellothers.too_long(message()))
            for x in buttons: x.set_sensitive(bool(message().strip()))
        buf.connect("changed", changed)
        box.append(sites); box.append(said)
        view = Adw.ToolbarView(content=box); view.add_top_bar(Adw.HeaderBar()); d.set_child(view); d.present(self)
    def _works_button(self, fmt, name, uses=None):
        """A small button beside a plugin or store app that loaded (opened) a few times:
        "Works?" until answered, then the answer, to change or take back. None when not offered."""
        label = self._works_label(fmt, name, uses)
        if label is None: return None
        mine, again, fix = compat.my_vote(fmt, name), compat.ask_again(fmt, name), compat.fix_for(fmt, name)
        b = Gtk.MenuButton(label=label, valign=Gtk.Align.CENTER, css_classes=["flat"] + ([] if mine is None or again else ["dim-label"]),
                           tooltip_text=f"Does {name} work for you? Your answer helps others; it is shared without your name.")
        stack = Gtk.Stack(vhomogeneous=False, hhomogeneous=True, interpolate_size=True)
        pop = _popover(stack); b.set_popover(pop)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_start=10, margin_end=10, margin_top=10, margin_bottom=10)
        box.append(Gtk.Label(label=f"Does {name} work for you?" if not again else f"Does {name} work now?", xalign=0, css_classes=["heading"]))
        if fix is not None:
            said = (f"You said it did not work. A fix came in version {fix['fixed_in']}: " if again
                    else f"Fixed in version {fix['fixed_in']}: " if fix["status"] == "fixed" else "Known problem: ")
            box.append(Gtk.Label(label=said + fix["note"], xalign=0, wrap=True, max_width_chars=44, css_classes=[] if again else ["dim-label"]))
        mail = Gtk.Entry(placeholder_text="you@example.com", max_length=254, input_purpose=Gtk.InputPurpose.EMAIL,
                         text=compat.notify_email())
        def send(verdict, problem="", note="", log=""):
            email = mail.get_text().strip() if verdict == "broken" else ""
            if email and not compat.looks_like_email(email):
                stack.set_visible_child_name("log"); mail.add_css_class("error"); mail.grab_focus(); return
            pop.popdown(); stack.set_visible_child_name("ask")
            def work():
                try: compat.vote(self.prefix, fmt, name, verdict, problem, note, email=email, log=log); err = None
                except Exception as e: err = str(e)
                def done():
                    self.toast(err if err else "Thanks: your answer is shared, without your name. You will get one email when a fix is out." if email
                               else "Thanks: your answer is shared, without your name." if verdict != "none" else "Your answer is taken back.",
                               **self._tell_button(fmt, name, not err and verdict == "works"))
                    if not err: self.refresh_plugins(cached=True); self._draw_store_votes()
                ui(done)
            threading.Thread(target=work, daemon=True).start()
        yes = Gtk.Button(label="Yes, it works", css_classes=["suggested-action"]); yes.connect("clicked", lambda *_: send("works")); box.append(yes)
        box.append(Gtk.Label(label="No? What is wrong?", xalign=0, css_classes=["dim-label"], margin_top=6))
        for key, text in compat.PROBLEMS.items():
            if key == "other": continue
            bt = Gtk.Button(label=text, css_classes=["flat"]); box.append(bt)
            bt.connect("clicked", lambda *_, k=key: offer_log(k))
        entry = Gtk.Entry(placeholder_text="Something else? Type, then Enter", max_length=200)
        entry.connect("activate", lambda e: offer_log("other", e.get_text()) if e.get_text().strip() else None); box.append(entry)
        if mine is not None:
            back = Gtk.Button(label="Take back my answer", css_classes=["flat"], margin_top=6); back.connect("clicked", lambda *_: send("none")); box.append(back)
        if fmt in compat.RATED_FORMATS: box.append(self._stars_row(fmt, name, pop))
        if tellothers.worth_telling(fmt, name):
            tell = Gtk.Button(label="Tell others…", css_classes=["flat"], margin_top=6)
            tell.connect("clicked", lambda *_: (pop.popdown(), self.tell_others(name))); box.append(tell)
        # Any "does not work" for a plugin or program goes with its log: without it nobody can find the cause (a crash,
        # or a window that never opens: an OpenGL error, the plugin's own panic). A second step says so; the
        # person can read it first, or not answer, but not ask for help without it. Nothing is sent until they say.
        found = {"log": "", "problem": "", "note": ""}
        step = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_start=10, margin_end=10, margin_top=10, margin_bottom=10)
        # Between the reason and the log: one more question (compat.FOLLOW_UPS), a step of its own so that Send stays in sight
        more = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_start=10, margin_end=10, margin_top=10, margin_bottom=10)
        follow = {"picks": [], "entry": None}
        def ask_more(problem):
            """Fill that step; False when this problem has no question. Optional: what is picked or typed goes as the note."""
            while (w := more.get_first_child()) is not None: more.remove(w)
            follow.update(picks=[], entry=None)
            if problem not in compat.FOLLOW_UPS: return False
            question, picks, hint = compat.FOLLOW_UPS[problem]
            more.append(Gtk.Label(label=question, xalign=0, wrap=True, max_width_chars=44, css_classes=["heading"]))
            for t in picks:
                c = Gtk.CheckButton(label=t, group=follow["picks"][0] if follow["picks"] else None); follow["picks"].append(c); more.append(c)
            follow["entry"] = Gtk.Entry(placeholder_text=hint, max_length=140); more.append(follow["entry"])
            follow["entry"].connect("activate", lambda *_: stack.set_visible_child_name("log"))
            more.append(Gtk.Label(label="This often tells us where to look. You can skip it.", xalign=0, wrap=True, max_width_chars=44, css_classes=["dim-label", "caption"]))
            go = Gtk.Button(label="Next", css_classes=["suggested-action"], margin_top=6); go.connect("clicked", lambda *_: stack.set_visible_child_name("log")); more.append(go)
            return True
        def noted():
            if follow["entry"] is None: return found["note"]
            return compat.note_of(next((c.get_label() for c in follow["picks"] if c.get_active()), ""), follow["entry"].get_text())
        step.append(Gtk.Label(label=f"Your answer goes with {name}'s log", xalign=0, css_classes=["heading"]))
        why = Gtk.Label(xalign=0, wrap=True, max_width_chars=44); step.append(why)
        step.append(Gtk.Label(label="Your user name, folders, email addresses and serial numbers are taken out first.",
                              xalign=0, wrap=True, max_width_chars=44))
        # Optional: one mail when a fix for it is out, so the person can try again (asked here, where
        # they have just said what is wrong, not on the first page among the reasons)
        step.append(Gtk.Label(label="Want an email when a fix is out?", xalign=0, css_classes=["heading"], margin_top=6))
        mail.connect("changed", lambda e: e.remove_css_class("error")); step.append(mail)
        step.append(Gtk.Label(label="Optional. We write once, when there is something to try, then delete the address.",
                              xalign=0, wrap=True, max_width_chars=44, css_classes=["dim-label", "caption"]))
        with_log = Gtk.Button(label="Send with the log", css_classes=["suggested-action"])
        sent = lambda log="": send("broken", found["problem"], noted(), log=log)
        with_log.connect("clicked", lambda *_: sent(found["log"])); step.append(with_log)
        see = Gtk.Button(label="See the log first…", css_classes=["flat"])
        see.connect("clicked", lambda *_: (pop.popdown(), self._show_text(f"{name}: the log that would be sent", found["log"],
                                                                         confirm=lambda: sent(found["log"])))); step.append(see)
        cancel = Gtk.Button(label="Cancel", css_classes=["flat"]); cancel.connect("clicked", lambda *_: stack.set_visible_child_name("ask")); step.append(cancel)
        # not the newest version (or Wine fixes): update and try again first (compat.update_first)
        upd = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_start=10, margin_end=10, margin_top=10, margin_bottom=10)
        upd.append(Gtk.Label(label="Please update first", xalign=0, css_classes=["heading"]))
        upd_text = Gtk.Label(xalign=0, wrap=True, max_width_chars=44); upd.append(upd_text)
        upd_go = Gtk.Button(css_classes=["suggested-action"]); upd.append(upd_go)
        later = Gtk.Button(label="Not now", css_classes=["flat"]); later.connect("clicked", lambda *_: pop.popdown()); upd.append(later)
        behind_now = {}
        upd_go.connect("clicked", lambda *_: (pop.popdown(), self._do_update_first(behind_now)))
        def offer_log(problem, note=""):
            found.update(problem=problem, note=note); asked = ask_more(problem)
            exe = None
            if fmt == "App":                              # a program row's exe, or a store app's launcher
                exe = (getattr(self, "_prog_vote_exes", {}) or {}).get(name)
                sp = (getattr(self, "_store_prog", {}) or {}).get(name)
                if not exe and sp is not None: exe = sp.exe
            why.set_label(("It shows what happened just before the crash" if problem == "crash" else
                           f"It shows what the {'program' if fmt == 'App' else 'plugin'} did when it last ran")
                          + ", and the facts we need about this computer (versions of Linux, Wine, graphics and sound, screens, memory and disk space). Without it we cannot "
                          "find the cause, so it is sent with every \"does not work\".")
            with_log.set_sensitive(False); see.set_sensitive(False); with_log.set_label("Checking for updates…")
            stack.set_visible_child_name("more" if asked else "log")
            prefix = self.prefix
            def gather():                                 # off the main loop: it reads files and asks a few programs
                behind = compat.update_first(prefix, name, fresh=True)
                if behind is not None:
                    def to_update():
                        behind_now.clear(); behind_now.update(behind)
                        upd_text.set_label(behind["text"]); upd_go.set_label(self._update_first_label(behind))
                        stack.set_visible_child_name("update")
                    ui(to_update); return
                ui(lambda: with_log.set_label("Gathering the log…"))
                try: text = compat.problem_log(prefix, fmt, name, exe=exe)
                except Exception as e: text = f"(the log could not be gathered: {e})"
                def show():
                    found["log"] = text
                    if ": installs\n" in text:           # compat.install_story: a vendor's manager or one of its products
                        why.set_label(why.get_label().replace(", and the facts", ", how its installs went (the vendor's own logs), and the facts", 1))
                    with_log.set_label("Send with the log"); with_log.set_sensitive(True); see.set_sensitive(True)
                ui(show)
            threading.Thread(target=gather, daemon=True).start()
        stack.add_named(box, "ask"); stack.add_named(more, "more"); stack.add_named(step, "log"); stack.add_named(upd, "update")
        pop.connect("closed", lambda *_: stack.set_visible_child_name("ask"))
        return b
    def _draw_store_votes(self):
        """A "Works?" button on every program's row on the Programs page and on each store app's
        Open row on the Install page, once it has opened (compat.ask_after)."""
        if not hasattr(self, "_store_vote_btn"): self._store_vote_btn = {}
        try:
            exes = {n: (p.exe or "").rsplit("\\", 1)[-1] for n, p in (getattr(self, "_store_prog", {}) or {}).items() if p is not None}
            exes.update(getattr(self, "_prog_vote_exes", {}) or {})
            self._use_counts = {**(getattr(self, "_use_counts", {}) or {}), **compat.app_use_counts(), **compat.exe_use_counts(exes)}   # opened since the last page read
        except Exception: pass
        def place(old, name, add, remove):
            """The button to show now. The old one stays when its drop-down is open or it reads the
            same: opening the drop-down takes focus from the window and gives it back, and that
            refocus redraws (notify::is-active) -- replacing the button closed its menu at once."""
            if old is not None and old.get_active(): return old
            label = self._works_label("App", name)             # decided before any widget is built
            if old is not None and label is not None and old.get_label() == label: return old
            w = self._works_button("App", name) if label is not None else None
            if old is not None: remove(old)
            if w is not None: add(w)
            return w
        for name, slot in (getattr(self, "_prog_vote_slots", {}) or {}).items():
            place(slot.get_first_child(), name, slot.append, slot.remove)
        if not hasattr(self, "open_rows"): return
        rows = [(v.manager_name, self.open_rows.get(v.id)) for v in vendors.with_manager() if v.manager_name]
        rows += [(n, self.store_open.get(n)) for n, _v, _u in vendors.STORES]
        for name, row in rows:
            if row is None: continue
            w = place(self._store_vote_btn.pop(name, None), name, row.add_suffix, row.remove)
            if w is not None: self._store_vote_btn[name] = w
    # ---- asking at the right moment: what was used, and what just failed ----
    @staticmethod
    def _strip(yes, on_yes, on_no):
        """One line with two buttons, hidden until there is something to ask: (revealer, its label)."""
        rev = Gtk.Revealer(reveal_child=False)
        strip = Gtk.Box(spacing=12, margin_start=12, margin_end=12, margin_top=8, margin_bottom=8)
        label = Gtk.Label(wrap=True, xalign=0, hexpand=True); strip.append(label)
        b = Gtk.Button(label=yes, css_classes=["suggested-action"], valign=Gtk.Align.CENTER); b.connect("clicked", lambda *_: on_yes()); strip.append(b)
        b = Gtk.Button(label="Not now", css_classes=["flat"], valign=Gtk.Align.CENTER); b.connect("clicked", lambda *_: on_no()); strip.append(b)
        rev.set_child(strip); return rev, label
    def check_feedback(self, force=False):
        """Coming back to the window (people return from the DAW or the program that failed):
        is there a failure to offer help with, or enough used plugins to ask about?"""
        if self.prefix is None or not hasattr(self, "confirm_strip") or not compat.can_vote(): return
        if compat.should_ask(): return            # first the one-time screen: after a yes nothing here is asked
        if not force and time.monotonic() - getattr(self, "_feedback_at", -60) < 15: return
        self._feedback_at = time.monotonic(); prefix = self.prefix
        exes = {n: (x,) for n, x in (getattr(self, "_prog_vote_exes", {}) or {}).items()}
        def work():
            try:
                names = {**exes, **{v.manager_name: tuple(v.manager_exe_names()) for v in vendors.with_manager() if v.manager_name}}
                if compat.logs_enabled():               # said yes: it goes by itself, and nothing is asked
                    sent = compat.send_failures(prefix, names)
                    if sent: ui(lambda: self.toast(f"{sent[0]['what']}. Its log was sent, so we can look into it." if len(sent) == 1 else
                                                   f"{len(sent)} plugins or programs failed. Their logs were sent, so we can look into it.", 8))
                    return
                failed = compat.failures(prefix, names)
                items = [] if failed else compat.to_confirm(prefix)
                due = bool(items) and compat.confirm_due(items)
            except Exception: return
            ui(lambda: self._show_feedback(failed, items if due else []))
        threading.Thread(target=work, daemon=True, name="feedback").start()
    def _show_feedback(self, failed, items):
        if self._failure is None and failed:
            self._failure = failed[0]; self._failure_shown = True; compat.mark_offered(self._failure)      # offered once in this version, answered or not
            self._fail_label.set_label(f"{self._failure['what']}. Tell us, so we can fix it?"); self.fail_strip.set_reveal_child(True)
            return
        # never both in one sitting: somebody who just told us about a failure is not asked for more
        if not items or getattr(self, "_failure_shown", False) or self._to_confirm: return
        self._to_confirm = items; compat.mark_confirm(shown=True)
        self._confirm_label.set_label(f"You have used {len(items)} plugins and apps here that you have not told us about. Do they all work?")
        self.confirm_strip.set_reveal_child(True)
    def refuse_confirm(self):
        compat.mark_confirm(no=True); self._to_confirm = []; self.confirm_strip.set_reveal_child(False)
    def confirm_list(self, items):
        """The list a notification sent here (afterdaw.py)."""
        self._to_confirm = items; self.show_confirm()
    def show_confirm(self):
        """The list, ticked; what stays ticked is sent as "works"."""
        items = self._to_confirm; self.confirm_strip.set_reveal_child(False); self._to_confirm = []
        if not items: return
        d = Adw.AlertDialog(heading="Do these all work?",
                            body="Untick any you have not really tried, or that do not work well. Those are left out; the "
                                 "Works? button beside a plugin is where you can tell us what is wrong.")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        ticks = [(x, Gtk.CheckButton(label=f"{x['name']}  ({x['format']})", active=True)) for x in items]
        def count(*_): d.set_response_enabled("send", any(t.get_active() for _x, t in ticks))
        for _x, t in ticks: t.connect("toggled", count); box.append(t)
        d.set_extra_child(Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True, max_content_height=300))
        d.add_response("cancel", "Not now"); d.add_response("send", "They work")
        d.set_response_appearance("send", Adw.ResponseAppearance.SUGGESTED); d.set_default_response("send"); d.set_close_response("cancel")
        def picked(_d, r):
            if r != "send": compat.mark_confirm(no=True); return
            works = [x for x, t in ticks if t.get_active()]; rest = [x for x, t in ticks if not t.get_active()]; prefix = self.prefix
            def work():
                try: n = compat.confirm(prefix, works, rest); msg = f"Thanks: {n} answer{'s' if n != 1 else ''} shared, without your name."
                except Exception as e: msg = f"Not sent: {e}"
                ui(lambda: (self.toast(msg), self.refresh_plugins(cached=True), self._draw_store_votes()))
            threading.Thread(target=work, daemon=True).start()
        d.connect("response", picked); d.present(self)
    def look_for_questions(self):
        """Off the main loop: has somebody asked about a report from here? (questions.py says how rarely it looks)"""
        try: qs = questions.fetch()
        except Exception: return
        if qs: ui(lambda: self._offer_question(qs[0]))
    def _offer_question(self, q):
        if self._question is not None or compat.should_ask(): return
        self._question = q
        self._question_label.set_label(f"{q['name']}: we think it is fixed. Does it work now?" if q.get("fix") else
                                       f"We have a question about {q['name']}, which you told us about." if compat.my_vote(q["format"], q["name"])
                                       else f"We have a question about {q['name']}, which failed here.")
        self.question_strip.set_reveal_child(True)
    def _next_question(self):
        self._question = None; self.question_strip.set_reveal_child(False)
        qs = questions.waiting()
        if qs: self._offer_question(qs[0])
    def put_off_question(self):
        if self._question is not None: questions.later(self._question["id"])
        self._next_question()
    def show_question(self):
        """The question, and a box for the answer. Nothing goes until Send."""
        q = self._question
        if q is None: return
        d = Adw.AlertDialog(heading=f"About {q['name']}", body=q["question"], body_use_markup=False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=10, right_margin=10, top_margin=10, bottom_margin=10, accepts_tab=False)
        buf = tv.get_buffer(); text = lambda: buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        box.append(Gtk.ScrolledWindow(child=tv, min_content_height=60 if q.get("fix") else 110, css_classes=["card"]))
        box.append(Gtk.Label(label="We do not know who you are, and your name is not sent. Folders, email addresses and serial numbers are taken out of what you type.",
                             xalign=0, wrap=True, css_classes=["dim-label", "caption"]))
        d.set_extra_child(box); fix = q.get("fix"); found = {"log": ""}; with_log = None
        d.add_response("later", "Later"); d.add_response("no", "No thanks"); d.set_close_response("later")
        if fix:                                           # "does it work now?": yes or no, and words only if they want to
            if hasattr(d, "set_prefer_wide_layout"): d.set_prefer_wide_layout(True)      # the tick about the log must be in sight
            with_log = Gtk.CheckButton(label="If it still does not work, send its log too", active=True); box.append(with_log)
            see = Gtk.Button(label="Gathering the log…", css_classes=["flat"], sensitive=False); box.append(see)
            see.connect("clicked", lambda *_: self._show_text(f"{q['name']}: the log that would be sent", found["log"]))
            d.add_response("broken", "No, it does not"); d.add_response("works", "Yes, it works")
            d.set_response_appearance("works", Adw.ResponseAppearance.SUGGESTED); d.set_response_enabled("broken", False)
            exe = None
            if q["format"] == "App":
                exe = (getattr(self, "_prog_vote_exes", {}) or {}).get(q["name"]); sp = (getattr(self, "_store_prog", {}) or {}).get(q["name"])
                if not exe and sp is not None: exe = sp.exe
            prefix = self.prefix
            def gather():
                try: t = compat.problem_log(prefix, q["format"], q["name"], exe=exe)
                except Exception as e: t = f"(the log could not be gathered: {e})"
                ui(lambda: (found.update(log=t), see.set_label("See the log first…"), see.set_sensitive(True), d.set_response_enabled("broken", True)))
            threading.Thread(target=gather, daemon=True).start()
        else:
            d.set_focus(tv); d.add_response("send", "Send")
            d.set_response_appearance("send", Adw.ResponseAppearance.SUGGESTED); d.set_response_enabled("send", False)
            buf.connect("changed", lambda *_: d.set_response_enabled("send", bool(text().strip())))
        def picked(_d, r):
            if r == "later": self.put_off_question(); return
            said = text(); works = {"works": True, "broken": False}.get(r); log = found["log"] if with_log is not None and with_log.get_active() else ""
            def work():
                try:
                    questions.answer(q["id"], said, declined=r == "no", works=works, log=log)
                    msg = {"no": "All right. That question will not come back.", "works": "Thank you, good to know.", "broken": "Thank you: we will look at it again."}.get(r, "Thank you: your answer is sent.")
                except Exception as e: msg = f"Not sent: {e}" + ("" if r == "no" or not said.strip() else ". Your answer is copied, so you can paste it later.")
                def done():
                    if msg.startswith("Not sent") and said.strip() and r != "no": self.get_clipboard().set(said)
                    self.toast(msg, 8); self._next_question()
                ui(done)
            threading.Thread(target=work, daemon=True).start()
        d.connect("response", picked); d.present(self)
    def on_questions_switch(self):
        questions.set_enabled(self.questions_switch.get_active())
        if not questions.enabled(): self._question = None; self.question_strip.set_reveal_child(False)
        else: threading.Thread(target=self.look_for_questions, daemon=True).start()
    def drop_failure(self):
        self._failure = None; self.fail_strip.set_reveal_child(False)
    def _update_first_label(self, behind):
        return {"app": "Install the update…" if selfupdate.can_install() else "Download the update…",
                "restart": "Restart now…", "fixes": "Put in the Wine fixes"}[behind["what"]]
    def _do_update_first(self, behind):
        if not behind: return
        if behind["what"] == "app": self.update_pressed()
        elif behind["what"] == "restart": self.ask_restart(behind["version"])
        elif behind["what"] == "fixes" and self.prefix is not None:
            b = self.prefix.build
            self.run_bg("Putting in the newest Wine fixes", lambda r: winefixes.install(b, r),
                        done=lambda _res, err: None if err else self.toast("The newest Wine fixes are in. Close the program or the DAW and open it again, then try once more.", 10))
    def _ask_update_first(self, behind):
        d = Adw.AlertDialog(heading="Please update first", body=behind["text"])
        d.add_response("later", "Not now"); d.add_response("go", self._update_first_label(behind))
        d.set_response_appearance("go", Adw.ResponseAppearance.SUGGESTED); d.set_default_response("go"); d.set_close_response("later")
        d.connect("response", lambda _d, r: r == "go" and self._do_update_first(behind)); d.present(self)
    def tell_failure(self):
        """What failed, with its log: the same answer as Works? → "does not work". From the
        newest version only: otherwise it says what to update, then to try again."""
        x = self._failure; self.drop_failure()
        if x is None: return
        prefix = self.prefix
        def check():
            behind = compat.update_first(prefix, x["name"], fresh=True)
            ui(lambda: self._ask_update_first(behind) if behind is not None else self._tell_failure(x))
        threading.Thread(target=check, daemon=True).start()
    def _tell_failure(self, x):
        prefix = self.prefix; found = {"log": ""}
        d = Adw.AlertDialog(heading=f"Tell us about {x['name']}",
                            body=f"{x['what']}. Its log goes with your answer, with the facts we need about this computer: versions of Linux, Wine, graphics and sound, screens, memory and disk space. "
                                 "If it got stuck, also what it was doing: its windows, the other Windows programs running, and the internet addresses it was connecting to. "
                                 "Your user name, folders, email addresses and serial numbers are taken out first.")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        saw = Gtk.Entry(placeholder_text="What did you do, and what did you see? (optional)", max_length=140); box.append(saw)
        box.append(Gtk.Label(label="Want an email when a fix is out?", xalign=0, css_classes=["heading"], margin_top=4))
        mail = Gtk.Entry(placeholder_text="you@example.com", max_length=254, input_purpose=Gtk.InputPurpose.EMAIL,
                         text=compat.notify_email()); box.append(mail)
        box.append(Gtk.Label(label="Optional. We write once, when there is something to try, then delete the address.",
                             xalign=0, wrap=True, css_classes=["dim-label", "caption"]))
        see = Gtk.Button(label="Gathering the log…", css_classes=["flat"], sensitive=False); box.append(see)
        see.connect("clicked", lambda *_: self._show_text(f"{x['name']}: the log that would be sent", found["log"]))
        # who said no to sharing at the start may still want this to go by itself, having just seen what goes
        always = Gtk.CheckButton(label="From now on, send such logs without asking")
        box.append(always)
        box.append(Gtk.Label(label="Only the log of something that crashed or would not open. Health → Send the log when something fails turns it off again.",
                             xalign=0, wrap=True, css_classes=["dim-label", "caption"]))
        d.set_extra_child(box)
        d.add_response("cancel", "Cancel"); d.add_response("send", "Send")
        d.set_response_appearance("send", Adw.ResponseAppearance.SUGGESTED); d.set_close_response("cancel"); d.set_response_enabled("send", False)
        def ready(*_):
            email = mail.get_text().strip()
            d.set_response_enabled("send", bool(found["log"]) and (not email or compat.looks_like_email(email)))
        mail.connect("changed", ready)
        def gather():
            try: text = compat.problem_log(prefix, x["format"], x["name"], exe=x.get("exe"))
            except Exception as e: text = f"(the log could not be gathered: {e})"
            ui(lambda: (found.update(log=text), see.set_label("See the log first…"), see.set_sensitive(True), ready()))
        def picked(_d, r):
            if r != "send": return
            if always.get_active():
                compat.set_logs_enabled(True); compat.mark_offered(x, compat.LOGS_SENT)     # this one goes with the answer below
                if hasattr(self, "logs_switch"): self.logs_switch.set_active(True)
            email = mail.get_text().strip(); said = saw.get_text().strip()
            note = x["what"].removeprefix(x["name"]).strip() + (f": {said}" if said else "")
            def work():
                try:
                    compat.vote(prefix, x["format"], x["name"], "broken", "other", note, email=email, log=found["log"])
                    msg = "Thanks: we will look into it." + (" You will get one email when a fix is out." if email else "")
                except Exception as e: msg = f"Not sent: {e}"
                ui(lambda: (self.toast(msg, 8), self.refresh_plugins(cached=True), self._draw_store_votes()))
            threading.Thread(target=work, daemon=True).start()
        d.connect("response", picked); d.present(self)
        threading.Thread(target=gather, daemon=True).start()
    def ask_to_share(self):
        """The one-time screen (compat.should_ask): it waits for an answer, any of them. Closing
        the whole app instead is no answer, and it comes back at the next start."""
        if not compat.should_ask() or getattr(self, "_share_dialog", None) is not None: return
        had = compat.enabled()
        d = Adw.AlertDialog(heading="Help make plugins work on Linux?",
                            body=("You already share which plugins work, thank you. VST Environment can also send us the log when one fails, so we can fix it. "
                                  "Your user name, folders and email addresses are taken out first. "
                                  if had else
                                  "Sharing which plugins and apps work here builds the list everyone can look in before they install one, and tells us what to fix first. "
                                  "It sends their names, makers and versions, never your name or folders.\n\n"
                                  "\"Share all\" also sends us the log when something fails, so we can fix it. Your user name, folders and email addresses are taken out of it first.\n\n")
                                 + "You can change this at any time in Health.")
        see = Gtk.Button(label="See what is sent", css_classes=["flat"], halign=Gtk.Align.CENTER); see.connect("clicked", lambda *_: self.show_sharing())
        d.set_extra_child(see)
        d.add_response("no", "No thanks")                       # all look the same, on purpose
        if not had: d.add_response("list", "Only which plugins work")
        d.add_response("all", "Send logs too" if had else "Share all")
        d.set_close_response("closed"); d.set_can_close(False)
        # an Enter meant for something else as the window comes up must not answer: an answer is for good
        d.set_focus(see)
        def picked(_d, r):
            self._share_dialog = None
            if r not in ("all", "list", "no"): return
            said.append(r); d.set_can_close(True)
            compat.answer(r)
            if r == "no": return
            if checkin.enabled():                                # their handlers send the first report and look for failures
                self.compat_switch.set_active(True)
                if r == "all": self.logs_switch.set_active(True)
            self.toast("Thank you! Health → Privacy turns it off.", 6)
        # Escape is no answer. Closing the window reaches only the dialog (libadwaita keeps it from _on_close)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", lambda _c, key, *_: key == Gdk.KEY_Escape); d.add_controller(keys)
        # ... and so does the dialog's own closing after an answer, which must not take the window with it
        said = []
        def leaving(*_):
            def go():
                self._share_dialog = None; d.force_close()
                if not said: GLib.timeout_add(300, lambda: (self.close(), False)[1])
                return False
            GLib.idle_add(go)
        d.connect("close-attempt", leaving)
        d.connect("response", picked); self._share_dialog = d; d.present(self)
    def show_sharing(self):
        """What a yes sends: the list as it is now, and what a log holds."""
        prefix = self.prefix
        def fetch():
            try: now = compat.preview(prefix) if self.is_ready() else "  (nothing is installed yet)"
            except Exception as e: now = f"  (could not read what works here: {e})"
            ui(lambda: self._show_text("What is sent", compat.WHAT_IS_SENT + now))
        threading.Thread(target=fetch, daemon=True).start()
    def show_compat_preview(self):
        if self.prefix is None: self.toast("Run setup first"); return
        prefix = self.prefix
        def fetch():
            try: text = compat.preview(prefix)
            except Exception as e: text = f"Could not read what works here: {e}"
            title = "What is shared" if compat.enabled() else "What would be shared"
            GLib.idle_add(lambda: (self._show_text(title, text), False)[1])
        threading.Thread(target=fetch, daemon=True).start()
    def _show_text(self, title, text, confirm=None, label="Share"):
        """A read-only text window; with `confirm`, Cancel and a `label` button, and nothing happens unless that one is pressed."""
        win = Adw.Window(transient_for=self, modal=True, title=title, default_width=640, default_height=520)
        tv = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.NONE, left_margin=12, top_margin=12)
        tv.get_buffer().set_text(text)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(Adw.HeaderBar(show_end_title_buttons=confirm is None)); box.append(Gtk.ScrolledWindow(child=tv, vexpand=True))
        if confirm is not None:
            row = Gtk.Box(spacing=12, halign=Gtk.Align.END, margin_start=12, margin_end=12, margin_top=12, margin_bottom=12)
            cancel = Gtk.Button(label="Cancel"); cancel.connect("clicked", lambda *_: win.close()); row.append(cancel)
            share = Gtk.Button(label=label, css_classes=["suggested-action"])
            share.connect("clicked", lambda *_: (win.close(), confirm())); row.append(share)
            box.append(row)
        win.set_content(box); win.present()
    def sync_asio(self):
        """Show the driver's real state on the switch, without the switch acting on it."""
        from . import wineasio
        on = bool(self.prefix is not None and self.prefix.exists and wineasio.enabled(self.prefix))
        self._asio_syncing = True
        try: self.asio_switch.set_active(on)
        finally: self._asio_syncing = False
    def on_asio_switch(self):
        from . import wineasio
        if getattr(self, "_asio_syncing", False): return
        want = self.asio_switch.get_active()
        if not self.is_ready(): self.toast("Run setup first"); self.sync_asio(); return
        if want == wineasio.enabled(self.prefix): return
        if self.busy: self.toast(f"Busy: {self._busy_title or 'a task is running'}"); self.sync_asio(); return
        def done(res, err):
            self.sync_asio()
            if err or not res:
                self.toast("WineASIO was not turned on. See the Progress page." if want else
                           "WineASIO stays on while Windows programs are running: close them and try again.", 8)
            elif want: self.toast("WineASIO is on. Choose it as the ASIO driver in the program.", 8)
        self.run_bg("Turning on WineASIO" if want else "Turning off WineASIO",
                    (lambda rep: wineasio.register(self.prefix, rep)) if want else (lambda rep: wineasio.unregister(self.prefix, rep)), done)
    def open_asio_settings(self):
        if not self.is_ready(): self.toast("Run setup first"); return
        from . import wineasio_gui
        wineasio_gui.SettingsWindow(self.get_application(), self.prefix).present()
    def enable_ntsync(self):
        from . import ntsync
        def fn(r):
            r.step("Turning on fast thread synchronization (ntsync)")
            ok, msg = ntsync.enable()
            (r.ok if ok else r.fail)(msg); return ok, msg
        self.run_bg("Speeding up plugins", fn, lambda res, err: None if err or not res else self.toast(res[1], 8))
    def enable_device_access(self, k):
        from . import devaccess
        def fn(r):
            r.step(f"Letting Windows programs use {k.who}")
            ok, msg = devaccess.enable(k)
            (r.ok if ok else r.fail)(msg); return ok, msg
        self.run_bg(k.who[0].upper() + k.who[1:], fn, lambda res, err: None if err or not res else self.toast(res[1], 8))
    def offer_device_access(self):
        """Once per launch, in the background: a USB device Windows programs need is plugged
        in but this user cannot open its device files (devaccess.py): an NI controller, the
        eLicenser key. One question per kind; a "no" is remembered per kind. Then the Flatpak DAW
        and ntsync offers, so two questions never open at once."""
        if getattr(self, "_device_access_checked", False): return self.offer_flatpak_daw()
        self._device_access_checked = True
        from . import devaccess
        def work():
            st = devaccess.status()
            kinds = devaccess.to_offer(st)
            if not kinds: ui(self.offer_flatpak_daw); return
            k = kinds[0]
            who = ", ".join(devaccess.names(st[k.id])) or k.who[0].upper() + k.who[1:]
            def ask():
                d = Adw.AlertDialog(heading="Let Windows programs use this device?",
                                    body=f"{who} is plugged in, but this computer does not let programs open it, so "
                                         f"{k.software} cannot find it.\n\nAllowing it asks for your password once and "
                                         f"stays after a restart. It covers {k.who} only.")
                d.add_response("never", "Don't ask again"); d.add_response("later", "Not now"); d.add_response("enable", "Allow")
                d.set_response_appearance("enable", Adw.ResponseAppearance.SUGGESTED); d.set_default_response("enable"); d.set_close_response("later")
                d.connect("response", lambda _d, resp: self.enable_device_access(k) if resp == "enable" else (devaccess.decline(k) if resp == "never" else None))
                d.present(self)
            ui(ask)
        threading.Thread(target=work, daemon=True).start()
    def flatpak_daw(self, d, allow: bool):
        """Allow a Flatpak DAW to use the plugins (explained first, by the caller), or take it back."""
        def fn(r):
            r.step(f"{'Allowing' if allow else 'Taking back what was allowed for'} {d.name}")
            ok, msg = (flatpakdaws.allow if allow else flatpakdaws.undo)(d)
            (r.ok if ok else r.fail)(msg); return ok, msg
        self.run_bg(d.name, fn, lambda res, err: None if err or not res else self.toast(res[1], 10))
    def ask_flatpak_daw(self, d, offered=False):
        q = Adw.AlertDialog(heading=f"Let {d.name} use your Windows plugins?", body=flatpakdaws.EXPLAIN.format(name=d.name))
        if offered: q.add_response("never", "Don't ask again")
        q.add_response("later", "Not now"); q.add_response("allow", "Allow")
        q.set_response_appearance("allow", Adw.ResponseAppearance.SUGGESTED); q.set_close_response("later")
        q.connect("response", lambda _q, resp: self.flatpak_daw(d, True) if resp == "allow" else (flatpakdaws.decline(d) if resp == "never" else None))
        q.present(self)
    def offer_flatpak_daw(self):
        """Once per launch: a DAW installed as a Flatpak cannot use the plugins until it is allowed
        (flatpakdaws.py). Then the ntsync offer, so two questions never open at once."""
        if getattr(self, "_flatpak_daws_checked", False): return self.offer_ntsync()
        self._flatpak_daws_checked = True
        def work():
            daws = flatpakdaws.to_offer()
            ui(lambda: self.ask_flatpak_daw(daws[0], offered=True) if daws else self.offer_ntsync())
        threading.Thread(target=work, daemon=True).start()
    def offer_ntsync(self):
        """Once per launch, in the background: offer the driver when the kernel has
        it and nobody loaded it. A "no" is remembered."""
        if getattr(self, "_ntsync_checked", False): return
        self._ntsync_checked = True
        from . import ntsync
        def work():
            if not ntsync.should_offer(): return
            def ask():
                d = Adw.AlertDialog(heading="Make plugins run faster?",
                                    body="Your kernel has a driver (ntsync) that lets Wine handle plugin threads without a detour, "
                                         "but it is not turned on. Plugins with many threads, like Kontakt, use less CPU and "
                                         "stutter less with it.\n\nTurning it on asks for your password once; it stays on "
                                         "after a restart. Close your DAW afterwards so Wine starts with it.")
                d.add_response("never", "Don't ask again"); d.add_response("later", "Not now"); d.add_response("enable", "Turn it on")
                d.set_response_appearance("enable", Adw.ResponseAppearance.SUGGESTED); d.set_default_response("enable"); d.set_close_response("later")
                d.connect("response", lambda _d, resp: self.enable_ntsync() if resp == "enable" else (ntsync.decline() if resp == "never" else None))
                d.present(self)
            ui(ask)
        threading.Thread(target=work, daemon=True).start()
    def new_winid(self):
        """Health → own Windows install date (winid.py), confirmed first: XLN then sees a new computer."""
        d = Adw.AlertDialog(heading="Give this setup its own install date?",
                            body="XLN Audio will see this as a new computer. Afterwards, open the XLN Online Installer, "
                                 "sign in and authorize again. If XLN says you have no computers left, remove the old one "
                                 "on xlnaudio.com first.")
        d.add_response("cancel", "Cancel"); d.add_response("go", "Give it its own")
        d.set_response_appearance("go", Adw.ResponseAppearance.SUGGESTED); d.set_close_response("cancel")
        def fn(r):
            r.step("Giving this setup its own Windows install date")
            rc = winid.set_own(self.prefix)
            if rc != 0: r.fail(f"regedit exit {rc}")
            else: r.ok()
        d.connect("response", lambda _d, resp: resp == "go" and self.run_bg("Windows install date", fn))
        d.present(self)
    def save_report(self):
        from . import report
        def fn(r):
            r.step("Collecting diagnostics"); dest = report.write_bundle(p=self.prefix); r.ok(str(dest)); return dest
        self.run_bg("Saving a diagnostic report", fn)
    def refresh_health(self):
        self.sync_asio(); self.check_wine_session()
        token = self._health_token = getattr(self, "_health_token", 0) + 1
        def add_row(c):
            if token != self._health_token: return
            if not self._health_started:
                self._health_started = True; self._fill(self.health_group, [])
            row = Adw.ActionRow(title=GLib.markup_escape_text(c.name), subtitle=GLib.markup_escape_text(c.detail + (f"  ·  fix: {c.fix}" if not c.ok and c.fix else "")))
            if c.name == psscripts.CHECK and not c.ok:
                row.set_subtitle(GLib.markup_escape_text(c.detail))
                see = Gtk.Button(label="See and send\u2026", valign=Gtk.Align.CENTER); see.connect("clicked", lambda *_: self.show_scripts()); row.add_suffix(see)
            dk = next((k for k in devaccess.KINDS if k.check == c.name), None)
            if dk and not c.ok and "rule is in place" not in c.detail:
                row.set_subtitle(GLib.markup_escape_text(c.detail))
                b = Gtk.Button(label="Allow\u2026", valign=Gtk.Align.CENTER); b.connect("clicked", lambda *_, k=dk: self.enable_device_access(k)); row.add_suffix(b)
            if c.name.startswith(flatpakdaws.CHECK):
                row.set_subtitle(GLib.markup_escape_text(c.detail)); did = c.fix.rsplit(" ", 1)[-1]
                def act(_b, did=did, allow=True):       # read it again: the row may be old
                    def work():
                        d = next((x for x in flatpakdaws.found() if x.id == did), None)
                        if d: ui(lambda: self.ask_flatpak_daw(d) if allow else self.flatpak_daw(d, False))
                    threading.Thread(target=work, daemon=True).start()
                if "may use" in c.detail:
                    b = Gtk.Button(label="Undo", valign=Gtk.Align.CENTER); b.connect("clicked", act, did, False); row.add_suffix(b)
                elif "of its own" not in c.detail:
                    b = Gtk.Button(label="Allow\u2026", valign=Gtk.Align.CENTER); b.connect("clicked", act); row.add_suffix(b)
            if c.name == winid.CHECK and not c.ok:
                row.set_subtitle(GLib.markup_escape_text(c.detail))
                b = Gtk.Button(label="Give it its own\u2026", valign=Gtk.Align.CENTER); b.connect("clicked", lambda *_: self.new_winid()); row.add_suffix(b)
            row.add_suffix(Gtk.Image(icon_name="emblem-ok-symbolic" if c.ok else "dialog-warning-symbolic"))
            self.health_group.add(row); self._rows.setdefault(self.health_group, []).append(row)
        self._health_started = False
        spinner = Adw.ActionRow(title="Checking…", subtitle="Starting Wine and probing the prefix; results appear as they finish.")
        spinner.add_suffix(Gtk.Spinner(spinning=True)); self._fill(self.health_group, [spinner])
        def work():
            try: doctor.run(self.prefix, on_check=lambda c: ui(lambda c=c: add_row(c)))
            except Exception as e:
                ui(lambda e=e: add_row(doctor.Check("Health check stopped early", False, f"{type(e).__name__}: {e}"[:300])))
            ui(lambda: (token == self._health_token and not self._health_started) and self._fill(self.health_group, []))
        threading.Thread(target=work, daemon=True).start()
    def refresh_notices(self):
        if not self.is_ready(): return
        def work():
            notes = {}
            for v in vendors.with_manager():
                try: notes[v.id] = v.manager_notice(self.prefix)
                except Exception: pass
            def show():
                for vid, n in notes.items():
                    row = self.get_rows.get(vid)
                    if row and n: row.set_subtitle(GLib.markup_escape_text(n))
            ui(show)
        threading.Thread(target=work, daemon=True).start()
    def refresh_install(self):
        """A vendor's row is Open when its manager is installed, Get when not."""
        ready = self.is_ready(); prefix = self.prefix
        def show(state):
            for v in vendors.with_manager():
                installed, ver = state.get(v.id, (False, ""))
                self.open_rows[v.id].set_visible(installed)
                self.get_rows[v.id].set_visible(not installed)
                self.open_rows[v.id].set_subtitle(f"{ver} · sign in, install or update products." if ver else "Sign in, install or update products.")
            self._draw_store_votes()
        if not ready: show({}); return
        def work():          # reading what is installed can take seconds in the prefix: not on the window's thread
            state = {}
            for v in vendors.with_manager():
                try:
                    installed = bool(v.manager_installed(prefix))
                    state[v.id] = (installed, (v.manager_version(prefix) or "") if installed else "")
                except Exception: state[v.id] = (False, "")
            ui(lambda: show(state))
        threading.Thread(target=work, daemon=True, name="install-page").start()
    # Reading a page costs real time in the prefix (the plugin list ~6s, the
    # program list ~3s), so refreshing all five after every task spent ten
    # seconds re-reading pages nobody was looking at. Refresh what is on screen
    # and mark the rest stale; _refresh_stale_page catches them up on the way in.
    _PAGE_REFRESH = {"install": "refresh_install", "plugins": "refresh_plugins",
                     "programs": "refresh_programs", "health": "refresh_health"}

    def refresh_all(self):
        if self.is_ready() and not self.busy: self.offer_device_access()
        self.refresh_notices()                     # cheap, and drives the header
        current = self.stack.get_visible_child_name()
        self._stale = set(self._PAGE_REFRESH) - {current}
        fn = self._PAGE_REFRESH.get(current)
        if fn: getattr(self, fn)()

    def _refresh_stale_page(self, *_):
        """Catch a page up the first time it is shown after something changed."""
        name = self.stack.get_visible_child_name()
        if name in getattr(self, "_stale", set()):
            self._stale.discard(name)
            fn = self._PAGE_REFRESH.get(name)
            if fn: getattr(self, fn)()

class App(Adw.Application):
    def __init__(self):
        # HANDLES_OPEN: the desktop file offers this app as a handler for .exe
        # and .msi, so a double-clicked installer arrives here as a file to open
        # rather than being ignored.
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)
        for name, cb in (("setup", lambda *_: self.win.run_setup()), ("about", self.about), ("changelog", lambda *_: self.win.show_changelog()), ("works", lambda *_: self.win.open_works_page()), ("tellothers", lambda *_: self.win.tell_others()), ("teardown", lambda *_: self.win.remove_environment()),
                         ("copyto", lambda *_: self.win.copy_to()), ("copyfrom", lambda *_: self.win.copy_from()),
                         ("menu", lambda *_: self.win.run_bg("Updating the app menu", lambda r: menu.sync(self.win.prefix, r)))):
            act = Gio.SimpleAction(name=name); act.connect("activate", cb); self.add_action(act)
        for i, page in enumerate(("plugins", "programs", "install", "health"), start=1):
            act = Gio.SimpleAction(name=f"tab{i}"); act.connect("activate", lambda *_, p=page: self.win.stack.set_visible_child_name(p))
            self.add_action(act); self.set_accels_for_action(f"app.tab{i}", [f"<Control>{i}"])
    def do_activate(self):
        """One window. The app is single-instance, so a launcher click while it
        runs lands here as a second activation: raise the window that exists
        rather than open another next to it."""
        if not getattr(self, "win", None) or self.win not in self.get_windows():
            self.win = Window(self)
        self.win.present()
        # "Not all" on the notification after the DAW closed (afterdaw.py): its list, to untick
        from . import afterdaw
        found = afterdaw.take_list()
        if found: GLib.timeout_add(1200, lambda: (self.win.confirm_list(found), False)[1])

    def do_open(self, files, n_files, hint):
        """A Windows installer was opened with this app (double-clicked, or
        'Open With'). Present the window, then run it through the same funnel
        the Install tab uses, so it gets the vendor's fixes rather than a bare
        Wine run."""
        self.do_activate()
        paths_ = [f.get_path() for f in files if f.get_path()]
        if not paths_:
            self.win.toast("That file is not on this machine — copy it here first")
            return
        if len(paths_) > 1:
            self.win.toast(f"Opening the first of {len(paths_)} files")
        self.win.install_opened(Path(paths_[0]))
    def about(self, *_):
        Adw.AboutWindow(transient_for=self.win, application_name=TITLE, version=__version__,
                        comments="A managed environment for Windows audio plugins on Linux: vendor managers, their products, and VST bridging — without touching Wine yourself.").present()

def main():
    paths.ensure_dirs()
    from . import runtimedir
    try: runtimedir.heal()          # left 0755 by older vstenv Flatpaks; distro Wine refuses it
    except Exception: pass
    sys.exit(App().run(sys.argv))

if __name__ == "__main__": main()
