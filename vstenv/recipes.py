"""Recipes: the few settings a program or plugin can be given, who chose them,
and how a choice that worked gets shared.

Most of the per-program fixes in this app are the same handful of knobs turned
one way or another, all keyed by the program's exe name in Wine's registry:
which Direct3D it gets (DXVK, Wine's own, or none so the framework falls back
to plain Windows drawing), whether the window manager is kept away from its
windows, and, for a program whose window is an embedded browser, whether that
browser draws in software. The app *detects* what a program needs (imports
dcomp.dll -> Wine's Direct3D; FireMonkey unit names -> no Direct3D 11; a
WebView2 host -> browser flags). A recipe is the same knob set written down,
so that a person can try the other settings when detection got it wrong, keep
the one that worked, and send it in.

Three layers, the first that speaks wins:

1. the user's own choices for this prefix (drive_c/vstenv-recipes.json);
2. the recipe table: the copy shipped with the app, overlaid by a newer copy
   fetched from the community library (library.py) at setup and once a day,
   so a recipe reaches people the day it is shared, without a release;
3. detection ("auto"), which is what every program gets until someone says
   otherwise.

A recipe can only set values from the fixed menus below -- no commands, no
paths -- so the worst a bad one can do is make one program draw wrong until
it is reset. A recipe that worked is shared to the library from the app
(library.share), where it is published at once; the next person says whether
it helped them too, and the table keeps the recipe that stands. Plugins have no exe of their own (they run inside yabridge's
host), so their one knob, rendering, travels as a DLL override the host
launcher applies when the plugin it loads matches by name.
"""
from __future__ import annotations

import json
import os
import urllib.parse
from pathlib import Path

from . import paths, __version__
from .progress import null_reporter
from .wine import Prefix

from . import remedies

RENDERING = ("auto", "dxvk", "wine", "gdi")
TRISTATE = ("auto", "on", "off")
# "installs" are remedies for running an installer file (remedies.py), keyed
# by the file's name; a key may hold * for the version part of a name.
KNOBS = {"programs": {"rendering": RENDERING, "wm_away": TRISTATE, "browser_software_gl": TRISTATE,
                      "desktop_menu_colors": TRISTATE, "hide_wine": TRISTATE, "winver": remedies.WINVERS, "dpi_aware": TRISTATE, "audio_helpers": TRISTATE},
         "plugins": {"rendering": RENDERING, "hide_wine": TRISTATE, "force_dnd": TRISTATE, "dpi_aware": TRISTATE},
         "installs": dict(remedies.KNOBS)}
KINDS = tuple(KNOBS)

# What each option means, in the words the UI and the CLI use.
RENDERING_TEXT = {
    "auto": "What the app detected: DXVK, unless the program draws through DirectComposition (then Wine's Direct3D) or is a FireMonkey program (then no Direct3D 11).",
    "dxvk": "Direct3D on Vulkan, the default. Right for nearly everything.",
    "wine": "Wine's own Direct3D. Try it when the window is blank or draws once and never updates.",
    "gdi": "No Direct3D 11. The program falls back to plain Windows drawing if it can (FireMonkey can; JUCE 8 cannot). Try it when controls vanish as the pointer moves.",
}
KNOB_TEXT = {
    "rendering": "Which Direct3D the program gets",
    "wm_away": "Keep the window manager away (menus that flash and close as soon as they open)",
    "browser_software_gl": "Software rendering for its embedded browser window (a window that stays blank or black)",
    "desktop_menu_colors": "Copy the desktop theme's (Plasma or GNOME) window colours into Wine's menu colours (the native menu bar stays white on a dark theme); off unless set on",
    "hide_wine": "Hide Wine from the plugin or program (JUCE 8.0.13 and later: an empty panel, missing artwork; never for iLok-protected ones)",
    "audio_helpers": "Give the program's audio helper threads priority (crackles or dropouts at small ASIO buffer sizes in a DAW running in vstenv, such as Cubase); off unless set on",
    "winver": "The Windows version the program is told it runs on (it says this Windows is not supported, or a feature is missing)",
    "dpi_aware": "High-resolution screen support (a window that never opens or opens empty; for a program, off is for text and controls that are tiny)",
    "force_dnd": "Fix dropping files onto the plugin (files dropped onto it never arrive because the DAW's own window catches them; known in REAPER)",
}
# Short names for a setting and its values, for the list of what has been tried.
KNOB_LABEL = {"rendering": "Direct3D", "wm_away": "Keep the window manager away", "browser_software_gl": "Software rendering for its browser window",
              "desktop_menu_colors": "Desktop theme colours in menus", "hide_wine": "Hide Wine", "winver": "Windows version",
              "audio_helpers": "Priority for its audio helper threads",
              "force_dnd": "Fix dropping files onto the plugin", "dpi_aware": "High-resolution screen support",
              "silent": "Install without its windows", "disable_dll": "Wine component switched off", "as_program": "Kept as a program, not run as a setup"}
VALUE_LABEL = {"auto": "Auto", "on": "On", "off": "Off", "dxvk": "DXVK", "wine": "Wine's Direct3D", "gdi": "No Direct3D 11",
               "win7": "Windows 7", "win8": "Windows 8", "win10": "Windows 10", "win11": "Windows 11"}
UNNECESSARY = "Most programs need none of this. Only try a setting when you have the problem it describes."

CHOICES = "vstenv-recipes.json"                     # in drive_c: this prefix's own choices
OFFERED_ALL = None                                  # every recipe the library shows, per program, with its stars; None: beside FETCHED
TRIED = "vstenv-recipes-tried.json"                 # in drive_c: what was changed for each program or plugin, and whether it helped
TRIED_KEPT = 30                                     # per program or plugin
SHIPPED = Path(__file__).with_name("recipes.json")  # the table that comes with the app
FETCHED = paths.DATA / "recipes.json"               # a newer table from the library
FETCH_EVERY = 86400.0                               # how old the fetched copy may get before it is fetched again
ISSUES_URL = "https://github.com/dguedry/vstenv/issues/new"
# What a table entry may carry beside its settings: the symptom, who shared
# it, the library's id (to vote on it) and how many it helped or did not.
# absorbed_in: the version whose own fix makes the recipe unneeded (the library's mark).
EXTRAS = ("why", "confirmed", "id", "by", "helped", "failed", "absorbed_in")

WINVER_MARK = "vstenv-recipe-version"                # beside the per-exe Version this module wrote
DPI_AWARE = "WINE_DPI_AWARENESS=2"                  # per monitor (patches/wine: user32-dpi-awareness-env)

# Registry values each rendering choice means for a program's exe.
_D3D = ("d3d10core", "d3d11", "dxgi")
_PROGRAM_RENDERING = {
    "dxvk": {d: "native,builtin" for d in _D3D},
    "wine": {d: "builtin" for d in _D3D},
    "gdi": {"d3d10core": "builtin", "d3d11": "disabled", "dxgi": "disabled"},
}
# ...and the WINEDLLOVERRIDES a plugin's host gets, by name match.
_PLUGIN_RENDERING = {"dxvk": "d3d10core,d3d11,dxgi=n,b", "wine": "d3d10core,d3d11,dxgi=b", "gdi": "d3d11,dxgi=d"}


# --- the tables ---------------------------------------------------------------------------
def _clean(raw) -> dict:
    """Only known kinds, knobs and values survive; an 'auto' is the same as
    nothing. Free-text fields a table may carry (why, confirmed) are kept."""
    out = {k: {} for k in KINDS}
    if not isinstance(raw, dict): return out
    for kind in KINDS:
        entries = raw.get(kind)
        if not isinstance(entries, dict): continue
        for name, settings in entries.items():
            if not isinstance(name, str) or not isinstance(settings, dict): continue
            keep = {}
            for knob, allowed in KNOBS[kind].items():
                v = settings.get(knob)
                if isinstance(v, str) and v in allowed and v != "auto": keep[knob] = v
            if keep:
                for extra in EXTRAS:
                    if extra in settings: keep[extra] = settings[extra]
                out[kind][name] = keep
    return out


def _read(path: Path) -> dict:
    try: return _clean(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError): return _clean({})


def table() -> dict:
    """The recipes the app applies by itself: only the ones that ship with it
    (recipes.json), which are the project's own. What other people shared in
    the library is offered(), and is used only when a person chooses it."""
    return _read(SHIPPED)


def offered() -> dict:
    """What the library has for each program, plugin and installer: the recipe
    most people said worked. Never applied by itself: Troubleshoot shows it
    with its stars, and the person decides (use_offered)."""
    return _read(FETCHED)


def _offered_all_path() -> Path:
    return OFFERED_ALL if OFFERED_ALL is not None else FETCHED.with_name("recipes-offered.json")


def _fetch_all(library, timeout=10):
    """Keep every recipe the library shows, grouped by program, the most starred
    first (stars less the people it did not work for), each cleaned against the
    menus like the table; one more people found wanting than helped by is left out."""
    data = json.loads(library.recipes_text(timeout=timeout))
    out = {k: {} for k in KINDS}
    for r in data.get("recipes", []) if isinstance(data, dict) else []:
        if not isinstance(r, dict) or r.get("kind") not in KINDS or not isinstance(r.get("name"), str) or not isinstance(r.get("settings"), dict): continue
        entry = dict(r["settings"]); entry.update(id=r.get("id"), helped=r.get("helped"), failed=r.get("failed"), by=r.get("uploaderName"), why=r.get("why") or None,
                                                  absorbed_in=r.get("absorbedIn") or None)
        kept = _clean({r["kind"]: {r["name"]: {k: v for k, v in entry.items() if v is not None}}})[r["kind"]].get(r["name"])
        if not kept or not kept.get("id") or int(kept.get("failed", 0)) > int(kept.get("helped", 0)): continue
        out[r["kind"]].setdefault(r["name"], []).append(kept)
    for kind in KINDS:
        for entries in out[kind].values(): entries.sort(key=lambda e: int(e.get("failed", 0)) - int(e.get("helped", 0)))
    _offered_all_path().parent.mkdir(parents=True, exist_ok=True)
    _offered_all_path().write_text(json.dumps(out, indent=1))


def built_in(entry: dict, version: str | None = None) -> bool:
    """Whether this version of the app already has the recipe's fix: the library
    marks a recipe absorbed_in the version that built it in. Recipes are
    short-term fixes; on that version or later one is no longer offered."""
    mark = entry.get("absorbed_in") if isinstance(entry, dict) else None
    if not isinstance(mark, str) or not mark.strip(): return False
    def nums(v):
        out = []
        for part in str(v).strip().lstrip("vV").split("."):
            if not part.isdigit(): return None
            out.append(int(part))
        return out or None
    have, need = nums(version or __version__), nums(mark)
    if have is None or need is None: return False
    n = max(len(have), len(need))
    return have + [0] * (n - len(have)) >= need + [0] * (n - len(need))


def offered_all(kind: str, name: str) -> list[dict]:
    """Every recipe the library has for this program, plugin or installer file,
    the most starred first: each its settings plus id, helped, failed, by and
    why. An installer's name matches case-insensitively, and a key may hold *
    for a version."""
    def pick(entries: dict, wrap):
        hit = entries.get(name)
        if hit is None and kind == "installs":
            import fnmatch
            low = name.lower()
            hit = next((e for key, e in entries.items() if key.lower() == low or fnmatch.fnmatchcase(low, key.lower())), None)
        return wrap(hit) if hit else []
    try: every = json.loads(_offered_all_path().read_text(encoding="utf-8")).get(kind, {})
    except (OSError, ValueError, AttributeError): every = {}
    found = pick(every, lambda l: l if isinstance(l, list) else []) if isinstance(every, dict) else []
    if not found: found = pick(offered().get(kind, {}), lambda e: [e])       # only the table was fetched: its one recipe
    out = []
    for e in found:
        if not isinstance(e, dict) or not e.get("id") or built_in(e): continue
        settings = {k: v for k, v in e.items() if k in KNOBS[kind] and v in KNOBS[kind][k] and v != "auto"}
        if kind == "installs":
            from . import remedies
            settings = remedies.fitting(name, settings)        # a shared recipe that cannot help this file is not offered
        if settings: out.append({**settings, **{k: e[k] for k in ("id", "helped", "failed", "by", "why") if k in e}})
    return out


def offered_for(kind: str, name: str, recipe_id: str | None = None) -> dict | None:
    """One of offered_all(): the one with that id, else the most starred."""
    entries = offered_all(kind, name)
    if recipe_id: return next((e for e in entries if e.get("id") == recipe_id), None)
    return entries[0] if entries else None


def offered_settings(kind: str, name: str, recipe_id: str | None = None) -> dict:
    entry = offered_for(kind, name, recipe_id) or {}
    return {k: v for k, v in entry.items() if k in KNOBS[kind]}


def using_offered(p: Prefix, kind: str, name: str, recipe_id: str | None = None) -> bool:
    """Whether the person's own choices already hold everything that recipe sets."""
    want = offered_settings(kind, name, recipe_id); mine = choices(p)[kind].get(name, {})
    return bool(want) and all(mine.get(k) == v for k, v in want.items())


def use_offered(p: Prefix, kind: str, name: str, recipe_id: str | None = None) -> dict:
    """The person chose a recipe from the library: its settings become their
    own choices (and go on the list of what was tried, so 'No, undo it' takes
    them back). Returns what is recorded afterwards."""
    want = offered_settings(kind, name, recipe_id)
    if not want: raise ValueError(f"the library has no such recipe for {name}")
    return set_choice(p, kind, name, **want)


def update(reporter=None, timeout=10) -> bool:
    """A newer table from the library, kept beside the app's data. Quiet on
    any failure: the shipped copy, and the last fetched one, are always there."""
    from . import library
    r = null_reporter(reporter)
    try:
        cleaned = _clean(json.loads(library.table_text(timeout=timeout)))
        FETCHED.parent.mkdir(parents=True, exist_ok=True)
        FETCHED.write_text(json.dumps(cleaned, indent=1))
        n = sum(len(cleaned[k]) for k in KINDS)
        try: _fetch_all(library, timeout)          # every recipe per program, so a person can compare their stars
        except Exception: pass                     # the table above still offers the most starred one
        r.step("Recipe table"); r.ok(f"{n} from the library")
        return True
    except Exception as e:
        r.step("Recipe table"); r.skip(f"the copy here ({str(e)[:60]})")
        return False


def update_if_stale(max_age: float = FETCH_EVERY, reporter=None) -> bool:
    """update(), unless the fetched copy is younger than `max_age` seconds:
    what the app calls at launch, so a shared recipe is offered within a day."""
    import time
    try:
        if time.time() - FETCHED.stat().st_mtime < max_age:
            if reporter is not None: reporter.step("Recipe table"); reporter.skip("fetched a few minutes ago")
            return False
    except OSError: pass
    return update(reporter)


# --- the user's choices ---------------------------------------------------------------------
def choices(p: Prefix) -> dict:
    return _read(p.drive_c / CHOICES)


def _write_choices(p: Prefix, data: dict):
    paths.write_atomic(p.drive_c / CHOICES, json.dumps({k: data[k] for k in KINDS}, indent=1))


def set_choice(p: Prefix, kind: str, name: str, record: bool = True, **settings) -> dict:
    """Record settings for one program or plugin ('auto' for a knob forgets it).
    Returns what is recorded for it afterwards. What changed goes on the list
    of what has been tried (tried()), unless record is False."""
    if kind not in KINDS: raise ValueError(f"no such kind: {kind}")
    for knob, v in settings.items():
        if knob not in KNOBS[kind]: raise ValueError(f"{kind} have no setting '{knob}'")
        if v not in KNOBS[kind][knob]: raise ValueError(f"{knob} can be {', '.join(KNOBS[kind][knob])}, not '{v}'")
    data = choices(p)
    before = _values(p, kind, name)
    cur = dict(data[kind].get(name, {}))
    for knob, v in settings.items():
        if v == "auto": cur.pop(knob, None)
        else: cur[knob] = v
    if cur: data[kind][name] = cur
    else: data[kind].pop(name, None)
    _write_choices(p, data)
    if record: _record_try(p, kind, name, before, _values(p, kind, name))
    return cur


def reset(p: Prefix, kind: str, name: str) -> bool:
    data = choices(p)
    if name not in data[kind]: return False
    before = _values(p, kind, name)
    del data[kind][name]; _write_choices(p, data)
    _record_try(p, kind, name, before, _values(p, kind, name))
    return True


# --- what has been tried --------------------------------------------------------------------
# Finding the setting that helps is trial and error: change one, start the program, look. The
# list keeps what was changed and when, and what the person said about it, so nobody has to
# remember which combination they are on, and a shared recipe can say what did not help.
def _values(p: Prefix, kind: str, name: str) -> dict:
    return {knob: v for knob, (v, _who) in effective(p, kind, name).items()}


def _read_tried(p: Prefix) -> dict:
    try: data = json.loads((p.drive_c / TRIED).read_text(encoding="utf-8"))
    except (OSError, ValueError): data = {}
    return {kind: (data.get(kind) if isinstance(data.get(kind), dict) else {}) for kind in KINDS} if isinstance(data, dict) else {k: {} for k in KINDS}


def _write_tried(p: Prefix, data: dict):
    try: (p.drive_c / TRIED).write_text(json.dumps(data, indent=1))
    except OSError: pass                      # the list is a convenience: never fail a change over it


def _record_try(p: Prefix, kind: str, name: str, before: dict, after: dict):
    if kind == "installs": return             # an installer's attempts are kept with the install (programs.history)
    changes = {k: [before.get(k, "auto"), after.get(k, "auto")] for k in KNOBS[kind] if before.get(k, "auto") != after.get(k, "auto")}
    if not changes: return
    from datetime import date
    data = _read_tried(p)
    entries = [e for e in data[kind].get(name, []) if isinstance(e, dict)]
    entries.append({"when": date.today().isoformat(), "changes": changes, "verdict": ""})
    data[kind][name] = entries[-TRIED_KEPT:]; _write_tried(p, data)


def tried(p: Prefix, kind: str, name: str) -> list[dict]:
    """What was changed for this program or plugin, oldest first: {when, changes:
    {knob: [from, to]}, verdict: '' | 'helped' | 'no'}."""
    out = []
    for e in _read_tried(p).get(kind, {}).get(name, []):
        if not isinstance(e, dict) or not isinstance(e.get("changes"), dict): continue
        changes = {k: v for k, v in e["changes"].items() if k in KNOBS.get(kind, {}) and isinstance(v, list) and len(v) == 2}
        if changes: out.append({"when": str(e.get("when", "")), "changes": changes, "verdict": e.get("verdict") if e.get("verdict") in ("helped", "no") else ""})
    return out


def settings_text(settings: dict) -> str:
    """'Direct3D: Wine's Direct3D; Hide Wine: On' for a recipe's settings, in the dialog's words."""
    return "; ".join(f"{KNOB_LABEL.get(k, k)}: {VALUE_LABEL.get(v, v)}" for k, v in settings.items())


def tally_text(helped: int, failed: int) -> str:
    """'★ 12 people say it worked · 1 says it did not': a star is one person it worked for, as on the library's page."""
    def n(x):            # the numbers come from the network: anything that is not one counts as none
        try: return max(0, int(x or 0))
        except (TypeError, ValueError): return 0
    helped, failed = n(helped), n(failed)
    text = f"★ {helped} {'person says' if helped == 1 else 'people say'} it worked"
    return text + (f" · {failed} say{'s' if failed == 1 else ''} it did not" if failed else "")


def change_text(entry: dict) -> str:
    """'Hide Wine: Auto → On' for one entry of tried()."""
    return "; ".join(f"{KNOB_LABEL.get(k, k)}: {VALUE_LABEL.get(a, a)} → {VALUE_LABEL.get(b, b)}" for k, (a, b) in entry["changes"].items())


def tried_lines(p: Prefix, kind: str, name: str) -> list[str]:
    said = {"helped": "helped", "no": "did not help", "": "no verdict yet"}
    return [f"{e['when']}: {change_text(e)} ({said[e['verdict']]})" for e in tried(p, kind, name)]


def set_verdict(p: Prefix, kind: str, name: str, index: int, verdict: str) -> bool:
    """Say whether entry `index` of tried() helped ('helped' or 'no')."""
    if verdict not in ("helped", "no"): raise ValueError("a verdict is 'helped' or 'no'")
    data = _read_tried(p); entries = data.get(kind, {}).get(name, [])
    if not -len(entries) <= index < len(entries) or not isinstance(entries[index], dict): return False
    entries[index]["verdict"] = verdict; _write_tried(p, data); return True


def undo_try(p: Prefix, kind: str, name: str, index: int = -1) -> dict:
    """Entry `index` did not help: mark it so and put its settings back the way
    they were. Returns what is recorded for the program or plugin afterwards."""
    entries = tried(p, kind, name)
    if not entries: return dict(choices(p)[kind].get(name, {}))
    back = {k: a for k, (a, _b) in entries[index]["changes"].items()}
    set_verdict(p, kind, name, index, "no")
    theirs = table()[kind].get(name, {})
    # "auto" forgets a choice; where a recipe sets the knob, going back to detection has to be said as a choice
    return set_choice(p, kind, name, record=False, **{k: v for k, v in back.items() if not (v == "auto" and k in theirs)})


def pinned(p: Prefix, kind: str, name: str, knob: str) -> bool:
    """A knob the user set, or a recipe sets: detection must leave it alone."""
    return knob in choices(p)[kind].get(name, {}) or knob in table()[kind].get(name, {})


def install_settings(p: Prefix, file_name: str) -> tuple[dict, str]:
    """The remedy recorded for an installer file: (settings, who), who being
    'you', 'recipe' or '' when there is none. Names match case-insensitively;
    a table key may hold * (Serum2_Setup_*.exe)."""
    import fnmatch
    low = file_name.lower()
    for who, entries in (("you", choices(p)["installs"]), ("recipe", table()["installs"])):
        for key, settings in entries.items():
            if key.lower() == low or fnmatch.fnmatchcase(low, key.lower()):
                return {k: v for k, v in settings.items() if k in KNOBS["installs"]}, who
    return {}, ""


def effective(p: Prefix, kind: str, name: str) -> dict[str, tuple[str, str]]:
    """{knob: (value, who)}: who is 'you' (a choice), 'recipe' (the table) or
    'auto' (detection), for every knob of this kind."""
    mine = choices(p)[kind].get(name, {}); theirs = table()[kind].get(name, {})
    out = {}
    for knob in KNOBS[kind]:
        if knob in mine: out[knob] = (mine[knob], "you")
        elif knob in theirs: out[knob] = (theirs[knob], "recipe")
        else: out[knob] = ("auto", "auto")
    return out


# --- applying ---------------------------------------------------------------------------------
def overrides_key(exe_name: str) -> str:
    return rf"HKCU\Software\Wine\AppDefaults\{exe_name}\DllOverrides"


# A program that imports these itself cannot start with d3d11 and dxgi disabled: the loader
# stops it at once with exit 53 (SINE Player and Splice INSTRUMENT, both JUCE 8, after a person
# picked "No Direct3D 11" in Troubleshoot, 2026-12-21). d2d1 and dcomp load dxgi in turn.
_NEEDS_D3D11 = {"d3d11.dll", "dxgi.dll", "d2d1.dll", "dcomp.dll", "d3d10.dll", "d3d10_1.dll", "d3d10core.dll"}

def needs_d3d11(exe_path) -> bool:
    """Whether the program imports Direct3D 11 (or what loads it) in its import table."""
    if exe_path is None: return False
    from . import pe
    try: return bool(_NEEDS_D3D11 & set(pe.imports(Path(exe_path))))
    except Exception: return False


def plugin_needs_d3d11(p: Prefix, name: str) -> bool:
    """Whether a plugin of this name imports Direct3D 11 (or what loads it) in its import
    table: with d3d11 and dxgi disabled the DAW cannot load it at all (Reason Rack Plugin,
    which imports d2d1, 2026-12-27). Matched as the host launcher does, by name in the path."""
    from . import yabridge
    want = name.strip("/").lower()
    if not want: return False
    try:
        for d in yabridge.plugin_dirs(p):
            for f in d.rglob("*"):
                if f.suffix.lower() in (".vst3", ".clap", ".dll") and want in str(f.relative_to(d)).lower() \
                   and f.is_file() and needs_d3d11(f): return True
    except OSError: pass
    return False


def drop_impossible_gdi(p: Prefix, exe_name: str, exe_path, reporter=None) -> bool:
    """Undo "No Direct3D 11" for a program that cannot start without it: forget the
    person's choice (it can only stop the program), take the disabled DLLs out and put
    back what detection finds. True when something changed."""
    if exe_path is None or not needs_d3d11(exe_path): return False
    from . import dcomp, fmx
    changed = False
    mine = choices(p)["programs"].get(exe_name, {})
    if mine.get("rendering") == "gdi": set_choice(p, "programs", exe_name, record=False, rendering="auto"); changed = True
    cur = {}
    try: cur = p.reg_query(overrides_key(exe_name))
    except Exception: pass
    if any(cur.get(d) == "disabled" for d in _D3D):
        for d in _D3D:
            if d in cur: p.reg_delete_value(overrides_key(exe_name), d)
        changed = True
        try:
            if fmx.is_fmx(Path(exe_path)): fmx.apply(p, exe_name)
            elif dcomp.imports_dcomp(Path(exe_path)): dcomp.apply_program_overrides(p, [exe_name])
        except Exception: pass
    if changed:
        r = null_reporter(reporter); r.step(f"{exe_name}: No Direct3D 11 taken back"); r.ok("it needs Direct3D 11 to start")
    return changed


def apply_program(p: Prefix, exe_name: str, settings: dict, reporter=None, exe_path: Path | None = None) -> list[str]:
    """Write a program's settings to the registry. 'auto' for rendering removes
    the per-exe Direct3D values and lets detection put back what it finds, when
    the exe is at hand. Returns what was changed."""
    from . import unmanaged, webview2, dcomp, fmx
    r = null_reporter(reporter); done = []
    rend = settings.get("rendering", "auto")
    if rend == "gdi" and needs_d3d11(exe_path):
        if drop_impossible_gdi(p, exe_name, exe_path, r): done.append("rendering=auto (it needs Direct3D 11)")
        rend = None                                   # nothing more to do for rendering
    cur = {}
    try: cur = p.reg_query(overrides_key(exe_name))
    except Exception: pass
    if rend is None: pass
    elif rend != "auto":
        want = _PROGRAM_RENDERING[rend]
        if any(cur.get(d) != v for d, v in want.items()):
            for d, v in want.items(): p.reg_add(overrides_key(exe_name), d, v)
            done.append(f"rendering={rend}")
    elif any(d in cur for d in _D3D):
        for d in _D3D:
            if d in cur: p.reg_delete_value(overrides_key(exe_name), d)
        done.append("rendering=auto")
        if exe_path is not None and exe_path.exists():
            if fmx.is_fmx(exe_path): fmx.apply(p, exe_name)
            elif dcomp.imports_dcomp(exe_path): dcomp.apply_program_overrides(p, [exe_name])
    wm = settings.get("wm_away", "auto")
    if wm == "on" and not unmanaged.applied(p, exe_name): unmanaged.apply(p, [exe_name]); done.append("wm_away=on")
    elif wm == "off" and unmanaged.applied(p, exe_name): unmanaged.clear(p, exe_name); done.append("wm_away=off")
    gl = settings.get("browser_software_gl", "auto")
    if gl != "auto":
        flags = (webview2.presentation_flags(p, exe_name).replace(" " + webview2.SOFTWARE_GL_FLAGS, "")
                 + (" " + webview2.SOFTWARE_GL_FLAGS if gl == "on" else ""))
        have = {}
        try: have = p.reg_query(webview2.POLICY_KEY)
        except Exception: pass
        if have.get(exe_name) != flags:
            p.reg_add(webview2.POLICY_KEY, exe_name, flags); done.append(f"browser_software_gl={gl}")
    ver = settings.get("winver", "auto"); vkey = remedies.winver_key(exe_name)
    try: have = p.reg_query(vkey)
    except Exception: have = {}
    if ver != "auto":
        if have.get("Version") != ver or have.get(WINVER_MARK) != ver:
            p.reg_add(vkey, "Version", ver); p.reg_add(vkey, WINVER_MARK, ver); done.append(f"winver={ver}")
    elif WINVER_MARK in have:               # only a version this setting wrote is taken back: a vendor module may have set one
        p.reg_delete_value(vkey, "Version"); p.reg_delete_value(vkey, WINVER_MARK); done.append("winver=auto")
    if settings.get("desktop_menu_colors") == "on":
        from . import menu_colors
        if menu_colors.apply(p): done.append("desktop_menu_colors=on")
    elif (p.drive_c / "vstenv-menu-colors.json").exists():
        from . import menu_colors
        if menu_colors.reset(p): done.append("desktop_menu_colors=off")
    if done:
        r.step(f"Recipe for {exe_name}"); r.ok(", ".join(done))
    return done


def program_env(p: Prefix, exe_name: str) -> dict:
    """Variables a program is started with because of its settings (programs.run)."""
    env = {}
    eff = effective(p, "programs", exe_name)
    if eff["hide_wine"][0] == "on": env["WINE_HIDE_WINE_VERSION"] = "1"
    # A program says in its manifest whether it handles high-resolution screens; on and off overrule that
    # (2: per monitor, 0: unaware, so Wine scales its windows). Its child processes inherit the variable.
    dpi = eff["dpi_aware"][0]
    if dpi != "auto": env["WINE_DPI_AWARENESS"] = "2" if dpi == "on" else "0"
    # A DAW that runs in Wine splits each buffer across worker threads it marks time-critical, and its
    # audio callback waits for them. The patched wineserver runs such threads SCHED_FIFO, but only in a
    # process started with this variable (patches/wine/README.md, server-realtime-priority): plugins
    # bridged into a Linux DAW already have realtime workers through yabridge, and nothing else gains.
    # Nothing is guessed from the program's name; a DAW it helps gets a recipe in the table.
    if eff["audio_helpers"][0] == "on": env["WINE_RT_THREADS"] = "1"
    return env


def apply_all(p: Prefix, reporter=None) -> list[str]:
    """Every program with a choice or a table recipe, at setup. Plugins go
    through plugin_overrides() into the host launcher's file instead."""
    r = null_reporter(reporter); done = []
    mine, theirs = choices(p)["programs"], table()["programs"]
    exes = {}
    if any(s.get("rendering") == "gdi" for s in list(mine.values()) + list(theirs.values())):
        try:
            from . import programs
            exes = {pr.exe.rsplit("\\", 1)[-1]: p.to_host(pr.exe) for pr in programs.installed(p) if pr.exe}
        except Exception: pass
    for exe_name in sorted(set(mine) | set(theirs)):
        settings = dict(theirs.get(exe_name, {})); settings.update(mine.get(exe_name, {}))
        settings = {k: v for k, v in settings.items() if k in KNOBS["programs"]}
        try:
            for what in apply_program(p, exe_name, settings, r, exes.get(exe_name)): done.append(f"{exe_name}: {what}")
        except Exception as e:
            r.step(f"Recipe for {exe_name}"); r.fail(str(e)[:80])
    return done


def plugin_overrides(p: Prefix) -> list[tuple[str, str]]:
    """(name pattern, WINEDLLOVERRIDES) for every plugin with a rendering
    choice or recipe, for the host launcher's file."""
    mine, theirs = choices(p)["plugins"], table()["plugins"]
    out = []
    for name in sorted(set(mine) | set(theirs)):
        rend = mine.get(name, {}).get("rendering") or theirs.get(name, {}).get("rendering")
        if rend == "gdi" and plugin_needs_d3d11(p, name): continue      # it would not load: leave it to detection
        if rend and rend != "auto": out.append((name, _PLUGIN_RENDERING[rend]))
    return out


def plugin_hide_wine(p: Prefix) -> tuple[list[str], list[str]]:
    """Plugin names with hide_wine on, and with it off, from choices over the table."""
    mine, theirs = choices(p)["plugins"], table()["plugins"]
    on, off = [], []
    for name in sorted(set(mine) | set(theirs)):
        v = mine.get(name, {}).get("hide_wine") or theirs.get(name, {}).get("hide_wine")
        if v == "on": on.append(name)
        elif v == "off": off.append(name)
    return on, off


def plugin_dpi_aware(p: Prefix) -> tuple[list[str], list[str]]:
    """Plugin names whose host is made DPI-aware, and names it is turned off for, choices over the table."""
    mine, theirs = choices(p)["plugins"], table()["plugins"]
    on, off = [], []
    for name in sorted(set(mine) | set(theirs)):
        v = mine.get(name, {}).get("dpi_aware") or theirs.get(name, {}).get("dpi_aware")
        if v == "on": on.append(name)
        elif v == "off": off.append(name)
    return on, off


def plugin_force_dnd(p: Prefix) -> list[str]:
    """Plugin names with force_dnd on (yabridge's editor_force_dnd), choices over the table."""
    mine, theirs = choices(p)["plugins"], table()["plugins"]
    return [name for name in sorted(set(mine) | set(theirs))
            if (mine.get(name, {}).get("force_dnd") or theirs.get(name, {}).get("force_dnd")) == "on"]


def plugin_yabridge_options(p: Prefix) -> dict[str, dict[str, bool]]:
    """{plugin name: {yabridge.toml option: value}} for yabridge.write_config."""
    from . import scaling
    out = {name: {"editor_force_dnd": True} for name in plugin_force_dnd(p)}
    for name in scaling.scales_twice(p): out.setdefault(name, {})["editor_disable_host_scaling"] = True
    return out


def in_effect(p: Prefix) -> list[str]:
    """One line per program or plugin with a setting, for Health."""
    out = []
    for kind in KINDS:
        mine, theirs = choices(p)[kind], table()[kind]
        for name in sorted(set(mine) | set(theirs)):
            parts = []
            for knob, (v, who) in effective(p, kind, name).items():
                if who != "auto": parts.append(f"{knob}={v} ({'yours' if who == 'you' else 'recipe'})")
            if parts: out.append(f"{name}: {', '.join(parts)}")
    return out


# --- sharing ------------------------------------------------------------------------------
def environment(p: Prefix | None = None) -> dict[str, str]:
    """The facts a recipe needs beside it to be worth anything to someone else."""
    from . import __version__, dxvk, wine
    out = {"vstenv": __version__}
    try:
        b = p.build if p is not None else wine.installed_build()
        out["wine"] = b.root.name if b is not None else "?"
    except Exception: out["wine"] = "?"
    try: out["dxvk"] = (dxvk.installed_version(p) if p is not None else None) or "not installed"
    except Exception: out["dxvk"] = "?"
    try: out["gpu"] = dxvk.vulkan_ok()[1]
    except Exception: out["gpu"] = "?"
    out["session"] = f"{os.environ.get('XDG_SESSION_TYPE', '?')} / {os.environ.get('XDG_CURRENT_DESKTOP', '?')}"
    from . import checkin
    out["distribution"] = checkin.distro_name()
    return out


def share_text(p: Prefix | None, kind: str, name: str, settings: dict, symptom: str = "",
               program_version: str | None = None, worked: bool = True, extra: str = "",
               diagnosis: list | None = None, facts: list | None = None, history: list | None = None) -> tuple[str, str]:
    """(title, body) for an issue: the recipe as a JSON block the table takes
    as is, the symptom in the person's words, and the environment. `extra` is
    output to attach (an installer's log tail, already scrubbed); `diagnosis`
    what the app made of a failure; `facts` what identifies the file
    (remedies.file_facts) and `history` the attempts at it so far
    (programs.history), without which a reviewer cannot tell what a fix fixed."""
    kept = {k: v for k, v in settings.items() if k in KNOBS[kind] and v != "auto"}
    entry = dict(kept)
    if symptom: entry["why"] = symptom
    env = environment(p)
    entry["confirmed"] = [f"{env['gpu']}; {env['session']}; vstenv {env['vstenv']}"]
    # No setting chosen is a report, not a recipe: still worth filing, and the
    # merge step refuses it rather than putting an empty entry in the table.
    what = "Install fix" if kind == "installs" else "Recipe"
    title = (f"{what}: {name}" if kept else f"Report: {name}") + (f" ({program_version})" if program_version else "") + \
            ("" if worked else " — did not help")
    lines = [f"**{'Worked' if worked else 'Did not help'}:** " + (", ".join(f"{k}={v}" for k, v in kept.items()) or "nothing changed"),
             "", f"**Symptom:** {symptom or '(please describe what you saw)'}"]
    if diagnosis: lines += ["", "**The app's reading:** " + " ".join(diagnosis)]
    if kind == "installs" and worked and kept.get("as_program") == "on":
        # This remedy cannot fail: it copies the file and never runs it.
        lines += ["", "**Note:** \"install it as a program\" copies the file into Program Files without running it. "
                      "Please say whether it opens from the Programs page and does its job."]
    if facts: lines += ["", "**The file**"] + [f"- {x}" for x in facts]
    if history: lines += ["", "**Attempts so far**"] + [f"- {x}" for x in history]
    lines += ["", "```json", json.dumps({kind: {name: entry}}, indent=1), "```", "",
              "**Environment**"] + [f"- {k}: {v}" for k, v in env.items()]
    # The whole thing travels in a URL, and GitHub refuses a long one.
    if extra: lines += ["", "<details><summary>Output</summary>", "", "```", extra[-(3000 if (facts or history) else 5000):], "```", "</details>"]
    return title, "\n".join(lines)


def share_url(p: Prefix | None, kind: str, name: str, settings: dict, symptom: str = "",
              program_version: str | None = None, worked: bool = True, extra: str = "", diagnosis: list | None = None,
              facts: list | None = None, history: list | None = None) -> str:
    """A link that opens a prefilled issue on the repository: nothing is sent
    until the person presses Submit there. A failed install goes in as
    `install-failure`, anything that worked as `recipe`."""
    title, body = share_text(p, kind, name, settings, symptom, program_version, worked, extra, diagnosis, facts, history)
    label = "install-failure" if (kind == "installs" and not worked) else "recipe"
    q = urllib.parse.urlencode({"title": title, "body": body, "labels": label})
    return f"{ISSUES_URL}?{q}"
