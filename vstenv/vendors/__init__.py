"""Vendor modules: everything specific to one plugin vendor lives in one.

The core knows Wine, the prefix, yabridge and generic Windows programs. A
vendor module tells it about the vendor's own manager application (Native
Access, IK Product Manager, ...), the products that manager installs, the fixes
those need under Wine, and the health checks that matter for them. Modules are
found among the built-ins listed here and through the `vstenv.vendors`
entry-point group, so a vendor can be added by a separate package without
touching the core.

A module exposes `VENDOR`, an instance of a Vendor subclass. Every method has
a do-nothing default: a module implements only what its vendor needs.
"""
from __future__ import annotations

import importlib, re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    import subprocess
    from ..wine import Prefix
    from ..programs import Program
    from ..progress import Reporter

@dataclass
class Product:
    """Something a vendor's manager installed: an application, a sound library, a bundle."""
    name: str
    vendor: str = ""
    kind: str = ""                 # "App" | "Content" | "Bundle" | "Utility" | ""
    version: str = ""
    install_dir: str = ""          # Windows paths
    content_dir: str = ""
    registered: bool = True        # the vendor's own software will find it
    licensed: bool | None = None   # None: this vendor does not expose licence state

@dataclass
class Note:
    """How one of a vendor's products fares under Wine: the GUI's coloured pill and
    the sentence behind it. `match` is a case-insensitive substring of the product
    or program name; "" matches every product of the vendor (a fallback)."""
    match: str
    level: str                     # one of LEVELS
    text: str                      # one sentence: what the app does for it, or what does not work

LEVELS = ("works", "patched", "limited", "cannot")
LEVEL_LABELS = {"works": "works", "patched": "patched", "limited": "limited", "cannot": "cannot run"}

@dataclass
class Check:
    """One health-check result (see doctor.py)."""
    name: str
    ok: bool
    detail: str = ""
    fix: str = ""                  # CLI command that repairs it

@dataclass
class Quirk:
    """A small edit inside a program's Electron bundle that makes it work under Wine."""
    asar: str                                  # relative to the program's install dir
    entry: str                                 # regex of the file inside the asar
    edit: Callable[[bytes], "bytes | None"]    # returns the new bytes, or None for "nothing to change"
    what: str                                  # one line for the step list

@dataclass
class UrlScheme:
    """A URL scheme the desktop must hand to a program in the prefix (browser sign-in callbacks)."""
    scheme: str                                # "native-access"
    title: str                                 # "Native Access login callback"
    argv: Callable[["Prefix"], list[str]]      # host command; the URL is appended as the last argument

INSTALL_WORDS = re.compile(r"install|setup|deploy|exit code|error|fail|rollback|abort", re.I)

def _log_lines(f: "Path | None", keep: "re.Pattern", n: int, drop: "re.Pattern | None" = None, tail_bytes: int = 4_000_000) -> list[str]:
    """The last `n` lines of a log that match `keep` (and not `drop`), reading only its end."""
    if not f or not f.is_file(): return []
    try:
        with open(f, "rb") as fh:
            size = fh.seek(0, 2); fh.seek(max(0, size - tail_bytes)); text = fh.read().decode("utf-8", "replace")
    except OSError: return []
    hits: list[str] = []; last = None; count = 0
    for l in text.splitlines():
        if not keep.search(l) or (drop and drop.search(l)): continue
        msg = _STAMP.sub("", l)                  # the same message again, minutes apart, is one line with a count
        if msg == last:
            count += 1; hits[-1] = f"{first} (x{count + 1}, last {l[:40]})"[:500]; continue
        last, first, count = msg, l[:400], 0
        hits.append(first)
    return hits[-n:]

_STAMP = re.compile(r"^\[?[\dT:.+\-Z ]{10,35}\]?\s*")

class Vendor:
    id: str = ""                      # short, stable: "ni", "ik"
    name: str = ""                    # "Native Instruments"
    publisher: re.Pattern = re.compile(r"$^")   # matches the Publisher installers write
    manager_name: str | None = None   # the vendor's installer/manager application, if it has one
    # A manager normally has no desktop menu entry (run_through_app): the app's
    # own window is where its launch fixes and install rescue live. A module
    # whose manager needs nothing at launch (its fixes are registry settings)
    # may say so, and the manager gets an entry like any program -- one that
    # still starts it through `vstenv run`, with bridging while it runs.
    menu_entry: bool = False
    download_page: str | None = None  # where the user gets that application
    installer_hint: str = ""          # what its installer file is called
    daemon_ports: tuple[int, ...] = () # localhost ports a vendor helper daemon binds (one per machine)

    # -- the manager application -------------------------------------------------
    def manager_installed(self, p: "Prefix") -> bool: return False
    def manager_version(self, p: "Prefix") -> str | None: return None
    def manager_notice(self, p: "Prefix") -> str | None:
        """Version advice for the user (newer available, known bad), or None."""
        return None
    def manager_exe_names(self) -> tuple[str, ...]: return ()
    def helper_exe_names(self) -> tuple[str, ...]:
        """Background helpers of this vendor that keep its files in use and are
        safe to stop (whatever needs one starts it again): the vendor's own
        updates cannot replace them while they run (inuse.py). Not the manager,
        not a plugin, not a service the hardware depends on."""
        return ()
    def manager_running(self, p: "Prefix") -> bool:
        return any(p.is_running(x) for x in self.manager_exe_names())
    def accepts_manager_installer(self, f: Path) -> bool: return False
    def install_manager(self, p: "Prefix", installer: Path, r: "Reporter | None" = None): raise NotImplementedError
    def repair_manager(self, p: "Prefix", r: "Reporter | None" = None): pass
    def launch_manager(self, p: "Prefix", r: "Reporter | None" = None, args=()) -> "subprocess.Popen": raise NotImplementedError
    def is_manager_program(self, prog: "Program") -> bool:
        return bool(self.manager_name) and prog.name.lower() == self.manager_name.lower()

    def owns_exe(self, exe: str) -> bool:
        """Whether a program is this vendor's by where it is installed (a Windows path): for
        setups that write no uninstall record, so that nothing names their publisher."""
        return False

    # -- the prefix ------------------------------------------------------------------
    def prepare(self, p: "Prefix", r: "Reporter | None" = None):
        """Prefix-level things this vendor's software needs; idempotent. Runs at setup after the core."""

    # -- what is installed -----------------------------------------------------------------
    def products(self, p: "Prefix") -> list[Product]: return []
    def programs(self, p: "Prefix") -> list: return []        # extra Program sources (programs.py)
    def plugin_dirs(self) -> list[str]: return []              # prefix-relative dirs to bridge, beyond the standard ones
    # Prefix-relative folders whose .vst3/.clap files belong to an application and
    # load only inside it (a DAW's own effects): plugin discovery leaves them out.
    def private_plugin_dirs(self) -> list[str]: return []
    def content_dirs(self, p: "Prefix") -> list[str]: return []   # Windows paths of libraries, maybe outside the prefix
    def pending_manager_update(self, p: "Prefix") -> "Path | None":
        """An update the manager downloaded for itself but has not installed.

        A fallback for when the manager's own updater does not get it installed
        under Wine. Returns the installer, or None."""
        return None

    def apply_pending_manager_update(self, p: "Prefix", r: "Reporter | None" = None) -> bool:
        """Install that update through this app, so it lands with its fixes."""
        return False

    def browser_window_exes(self) -> tuple[str, ...]:
        """Exe names whose whole window is a WebView2/Chromium control.

        Such a program imports dcomp.dll because Chromium does, but the browser
        draws its content and wants DXVK's Direct3D; the composition-swapchain
        patches are wrong for it (they made SINE Player lay its panels out
        wrongly and left its Store tab blank). Nothing in the file tells these
        apart -- a JUCE instrument that merely bundles WebView2 support carries
        the same strings and the same imports -- so the vendor says which are
        which."""
        return ()

    def quirks(self) -> dict[str, list[Quirk]]: return {}     # program name (substring) -> quirks
    def launch_args(self) -> dict[str, list[str]]: return {}  # program name (substring) -> extra argv
    def cannot_run(self, p: "Prefix", prog: "Program") -> str | None:
        """Why this program cannot run under Wine at all, or None. Said plainly
        instead of crashing (design rule: what cannot work is stated, not hidden)."""
        return None
    def url_schemes(self, p: "Prefix") -> list[UrlScheme]: return []
    def logs(self, p: "Prefix") -> dict[str, Path]: return {} # name -> log file, for diagnostic reports
    def install_diagnostics(self, p: "Prefix") -> str:
        """What a "does not work" answer about this vendor's manager or one of its products
        carries about installing: the lines of the vendor's own logs that tell what was
        installed, how it ended, and what went wrong. Plain text, unscrubbed (the caller
        scrubs). Vendors with a richer story override it."""
        out = []
        for name, f in self.logs(p).items():
            lines = _log_lines(f, INSTALL_WORDS, 60)
            if lines: out.append(f"-- {name} (install lines, newest last)"); out.extend(lines)
        return "\n".join(out)

    # -- installing the vendor's products ----------------------------------------------------
    def accepts_product_installer(self, f: Path) -> bool: return False
    def install_product(self, p: "Prefix", installer: Path, r: "Reporter | None" = None, **kw) -> dict: raise NotImplementedError
    def watch_installs(self, p: "Prefix", watch=None):
        """While the manager runs: (watch, stalled, pids) for an install it drives that stopped making progress."""
        return watch, False, []
    def rescue_installs(self, p: "Prefix", r: "Reporter | None" = None) -> list[dict]: return []
    def removal_plan(self, p: "Prefix", name: str) -> dict | None:
        """What removing a product without an uninstaller would delete, for the
        confirmation ({'dirs', 'files', ...}); None when this vendor cannot."""
        return None
    def remove_product(self, p: "Prefix", name: str, r: "Reporter | None" = None) -> dict:
        raise NotImplementedError
    def staged_installs(self, p: "Prefix") -> list: return []
    def finish_installs(self, p: "Prefix", r: "Reporter | None" = None, since: float | None = None) -> list[dict]:
        """Complete installs the manager downloaded but did not run. `since` (a
        time.time()) limits it to downloads made after then: the pass that runs
        when the manager closes must not install something left from an earlier
        session that the user may have abandoned."""
        return []
    def after_install(self, p: "Prefix", r: "Reporter | None" = None):
        """After anything was installed or removed (e.g. register libraries)."""
    def closing_note(self, p: "Prefix") -> tuple[str, str] | None:
        """(heading, text) for the person once the manager has closed and its plugins are
        bridged, when something is still theirs to do (a licence to activate)."""
        return None
    def product_notes(self, p: "Prefix") -> list[Note]:
        """Compatibility notes for this vendor's products and programs, kept next
        to the fixes they describe. Matched by name (see Note)."""
        return []
    def launch_env(self, p: "Prefix", prog) -> dict:
        """Extra environment for starting this vendor's program (merged over the
        prefix env; a variable the user already set in their session wins)."""
        return {}
    def watch_program(self, p: "Prefix", prog, proc):
        """Runs on a background thread while this vendor's program runs (proc is
        its Popen) and may keep working briefly after it exits. For work that has
        to observe the live program -- e.g. rescuing an installer download the
        program deletes again when its own install attempt fails."""

    def plugin_dll_overrides(self, p: "Prefix") -> list[tuple[str, str]]:
        """(plugin path substring, WINEDLLOVERRIDES) pairs for bridged plugins: the
        yabridge host applies them when the plugin it loads matches. Per-program
        registry overrides do not reach plugins, which all run in yabridge-host.exe.
        Not applied to plugins the user put in a yabridge group (the path is not on
        that host's command line)."""
        return []

    def plugin_host_env(self, p: "Prefix") -> list[tuple[str, str]]:
        """(plugin path substring, NAME=VALUE) pairs for bridged plugins, applied by
        the yabridge host the same way as plugin_dll_overrides, with the same limit
        for plugins in a yabridge group."""
        return []

    # -- health and reports -------------------------------------------------------------------
    def checks(self, p: "Prefix") -> list[Check]: return []
    def status(self, p: "Prefix") -> dict: return {}

    def __repr__(self): return f"<Vendor {self.id}>"

# --- registry --------------------------------------------------------------------------
BUILTIN = ("vstenv.vendors.ni", "vstenv.vendors.ik", "vstenv.vendors.steinberg", "vstenv.vendors.am", "vstenv.vendors.roland", "vstenv.vendors.izotope", "vstenv.vendors.arturia", "vstenv.vendors.minimal", "vstenv.vendors.waves", "vstenv.vendors.rayzoon", "vstenv.vendors.universalaudio", "vstenv.vendors.d16")
ENTRY_POINT_GROUP = "vstenv.vendors"
_cache: list[Vendor] | None = None

def _as_vendor(obj) -> Vendor | None:
    if isinstance(obj, Vendor): return obj
    if isinstance(obj, type) and issubclass(obj, Vendor): return obj()
    v = getattr(obj, "VENDOR", None)
    return v if isinstance(v, Vendor) else None

def all() -> list[Vendor]:
    """Every vendor module: built-ins first, then entry points (a duplicate id loses)."""
    global _cache
    if _cache is not None: return _cache
    found: dict[str, Vendor] = {}
    for mod in BUILTIN:
        v = _as_vendor(importlib.import_module(mod))
        if v is not None: found[v.id] = v
    try:
        from importlib.metadata import entry_points
        eps = list(entry_points(group=ENTRY_POINT_GROUP))
    except Exception: eps = []
    for ep in eps:
        try: v = _as_vendor(ep.load())
        except Exception: continue
        if v is not None and v.id not in found: found[v.id] = v
    _cache = list(found.values())
    return _cache

def get(vid: str) -> Vendor:
    for v in all():
        if v.id == vid or v.name.lower() == vid.lower(): return v
    raise LookupError(f"no vendor module '{vid}' (have: {', '.join(v.id for v in all())})")

def for_manager_installer(f: Path) -> Vendor | None:
    return next((v for v in all() if v.accepts_manager_installer(Path(f))), None)

def for_product_installer(f: Path) -> Vendor | None:
    return next((v for v in all() if v.accepts_product_installer(Path(f))), None)

# Store-like vendor apps without a full manager module: they need no launch
# wrapper, so they are ordinary programs here (quirks, launch_env and
# watch_program still apply when they run). The GUI's Vendor stores group lists
# them next to the managers -- Open when installed, a Get link when not -- so a
# new user can see every supported storefront in one place.
# (program name to match, vendor label, where to get it)
STORES = [
    ("Audio Modeling Software Center", "Audio Modeling", "https://audiomodeling.com/"),
    ("SINE Player", "Orchestral Tools", "https://www.orchestraltools.com/sine"),
    ("Mercurial Tones Hub", "Mercurial Tones", "https://shop.mercurialtones.com/pages/mercurial-tones-hub"),
    ("Spitfire Audio", "Spitfire Audio", "https://www.spitfireaudio.com/library-manager"),
    ("iLok License Manager", "PACE (iLok)", "https://www.ilok.com/"),
]

def classify_installer(f: Path) -> tuple[str, Vendor | None]:
    """What a downloaded installer is: ('manager', vendor) for a vendor manager's
    own installer, ('product', vendor) for a vendor product's, ('program', None)
    for a plain Windows installer. One funnel: the user picks a file and the
    matching flow, with its fixes, is chosen here -- never by the user."""
    v = for_manager_installer(f)
    if v is not None: return "manager", v
    v = for_product_installer(f)
    if v is not None: return "product", v
    return "program", None

def for_program(prog: "Program") -> Vendor | None:
    """The vendor a program belongs to, by its Publisher or by being that vendor's manager."""
    for v in all():
        if v.is_manager_program(prog): return v
    for v in all():
        if prog.publisher and v.publisher.search(prog.publisher): return v
        if prog.name.lower().startswith(v.name.lower() + " "): return v
        if prog.exe and v.owns_exe(prog.exe): return v
    return None

def can_remove(v: Vendor) -> bool:
    """The vendor module knows how to remove its products without an uninstaller."""
    return type(v).removal_plan is not Vendor.removal_plan

def with_manager() -> list[Vendor]:
    return [v for v in all() if v.manager_name]


# Managers and installers that must be launched through vstenv (their launch fixes,
# bundle patches or install rescue), not from a raw desktop shortcut. Covers the
# built-in vendors' managers (is_manager_program) plus the no-module storefront/
# installer apps vstenv still has to work around by name. Instruments, licensing
# tools (iLok, PACE) and background services (Bonjour) are not included.
_NO_MODULE_MANAGERS = (
    "install assistant",             # Steinberg's .NET installer vstenv drives and rescues
)

def run_through_app(prog: "Program") -> bool:
    """True if this program is a vendor manager/installer that vstenv wraps, so it
    should be started from the app rather than given a desktop menu shortcut."""
    if any(v.is_manager_program(prog) and not v.menu_entry for v in all()): return True
    n = prog.name.lower()
    return any(k in n for k in _NO_MODULE_MANAGERS)


def note_for(name: str, notes: "list[Note]") -> "Note | None":
    """The most specific note for a product or program name: a named match
    first, then a vendor-wide fallback (match "")."""
    low = name.lower()
    named = [n for n in notes if n.match and n.match.lower() in low]
    if named: return max(named, key=lambda n: len(n.match))
    return next((n for n in notes if not n.match), None)
