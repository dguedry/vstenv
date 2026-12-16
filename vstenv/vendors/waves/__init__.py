"""Waves: Waves Central and the plugins it installs.

Central is an Electron application with an ordinary (NSIS) setup. The one thing
that stopped it under Wine was PowerShell: it asks for $PSVersionTable as it
starts, and refused to open ("Waves Central cannot access PowerShell") when
Wine's placeholder said nothing. The app's own PowerShell stand-in answers
(tools/psshim), for the whole prefix, so Central needs nothing at launch and
gets a desktop menu entry like any program (menu_entry).

Waves ties a licence to a network adapter's address, and keeps the one it picked
for as long as that adapter exists. Wine lists every interface Linux has, so on
a computer with Docker it picked a container's bridge or veth pair, and another
one when that was gone: four different "computers" in one afternoon. Central, its
licence engine and the plugins are therefore shown the real network cards only
(WINE_PHYSICAL_ADAPTERS, patches/wine: iphlpapi-physical-adapters). All of them
must agree, so the sign-in link's handler is declared here with it too.

Waves plugins are not separate VST files: Central puts one .bundle per plugin
under "Program Files (x86)/Waves/Plug-Ins V<n>", and one WaveShell per version,
in the standard VST3 and VST2 folders, presents them all. A WaveShell leaves out
every plugin that has no licence on this computer and says nothing: the DAW just
does not list it. It does write the reason down when a folder for that exists
(Diagnostics/rejected_plugins), so prepare() makes the folder and Health reads it.

The plugins' preset browser (V12 and newer) is a web page in Internet Explorer's
control, inside the plugin window, talking to Waves' local server over a
WebSocket. prepare() therefore installs Wine Gecko (gecko.py) once Central is
there; what Wine's mshtml and winhttp lacked for it is in patches/wine.

Seen working (17.1.8, 2026-12-15): setup, sign-in, downloading and installing L2
V11, its WaveShell bridged and scanning. Not seen yet: a licensed plugin in a DAW.
"""
from __future__ import annotations

import re
from pathlib import Path

from .. import Vendor, Product, Note, Check, UrlScheme
from ...wine import Prefix

MANAGER = "Waves Central"
MANAGER_EXE = "Waves Central.exe"
PLUGIN_ROOTS = (Path("Program Files (x86)/Waves"), Path("Program Files/Waves"))
REJECTED = "AppData/Roaming/Waves Audio/Preferences/Diagnostics/rejected_plugins"
LICENCES = Path("ProgramData/Waves Audio/Licenses")
SCHEME = "waves-central"
_PLUGIN_DIR = re.compile(r"^Plug-Ins(?: V(\d+))?$", re.I)
# "L2.bundle was rejected due to [No licenese found]" (their spelling)
_REJECTED_LINE = re.compile(r"^(.+?)\.bundle was rejected due to \[(.*?)\]", re.M)
_EMPTY_LICENCES = re.compile(r"<Licenses>\s*</Licenses>|<Licenses\s*/>")
_NO_LICENCE = re.compile(r"no licen", re.I)


class Waves(Vendor):
    id = "waves"
    name = "Waves"
    publisher = re.compile(r"^waves(\s+audio)?(,?\s+(ltd|inc)\.?)?$", re.I)     # "Waves Audio Ltd"
    manager_name = MANAGER
    menu_entry = True          # nothing happens at launch; see the module docstring
    download_page = "https://www.waves.com/downloads/central"
    installer_hint = "the Waves Central installer for Windows (Install_Waves_Central.exe)"

    # Central's window is Chromium's, so it keeps DXVK rather than this app's
    # composition swapchains (see dcomp.py).
    def browser_window_exes(self): return (MANAGER_EXE,)

    # -- the manager -------------------------------------------------------------------
    def _manager(self, p: Prefix):
        from ... import programs
        return next((x for x in programs.installed(p) if self.is_manager_program(x)), None)

    def is_manager_program(self, prog):
        return bool(re.match(r"waves central\b", prog.name, re.I))

    def manager_installed(self, p): return self._manager(p) is not None
    def manager_version(self, p):
        m = self._manager(p); return (m.version or None) if m else None
    def manager_exe_names(self): return (MANAGER_EXE,)

    def accepts_manager_installer(self, f):
        # "Install_Waves_Central.exe", and a browser's "Install_Waves_Central (1).exe"
        return bool(re.search(r"waves[ _-]*central.*\.exe$", Path(f).name, re.I))

    def install_manager(self, p, installer, r=None):
        from ... import programs
        programs.install(p, installer, r)

    def launch_manager(self, p, r=None, args=()):
        from ... import programs
        m = self._manager(p)
        if m is None:
            raise RuntimeError(f"{MANAGER} is not installed yet — get it from {self.download_page} "
                               "and install it from the Install tab")
        return programs.run(p, m, r)

    # -- which computer this is (see the module docstring) -------------------------------------
    def launch_env(self, p, prog):
        from ... import yabridge
        return dict([yabridge.PHYSICAL_ADAPTERS.split("=")])

    def plugin_host_env(self, p):
        from ... import yabridge
        return [("/WaveShell", yabridge.PHYSICAL_ADAPTERS)]

    def url_schemes(self, p):
        from ... import yabridge
        m = self._manager(p)
        if m is None or not m.exe: return []
        return [UrlScheme(SCHEME, f"{MANAGER} link handler",
                          lambda p, exe=m.exe: ["env", yabridge.PHYSICAL_ADAPTERS, str(p.build.wine), str(p.to_host(exe))])]

    def prepare(self, p, r=None):
        """The folder a WaveShell needs to say which plugins it left out, and why; and
        the engine the plugins' preset browser is shown with."""
        if not self.manager_installed(p): return
        (p.user_dir / REJECTED).mkdir(parents=True, exist_ok=True)
        from ... import gecko
        gecko.install(p, r)

    def after_install(self, p, r=None): self.prepare(p, r)

    def rejected(self, p) -> dict[str, str]:
        """{plugin: Waves' own reason} from the last time a DAW looked. Nothing once the
        licences have changed since: the list is written by the next scan."""
        out = {}
        try:
            files = [f for f in (p.user_dir / REJECTED).iterdir() if f.is_file()]
            licences = max((f.stat().st_mtime for f in (p.drive_c / LICENCES).glob("*.wle")), default=0)
            for f in files:
                if f.stat().st_mtime < licences: continue
                for m in _REJECTED_LINE.finditer(f.read_text(errors="replace")): out[m.group(1)] = m.group(2).strip()
        except OSError: pass
        return out

    def _bundles(self, p) -> list[str]:
        return sorted({b.stem for root in PLUGIN_ROOTS for d in (p.drive_c / root).glob("Plug-Ins*")
                       if _PLUGIN_DIR.match(d.name) for b in d.glob("*.bundle")}, key=str.lower)

    def no_licences(self, p) -> bool:
        """Waves' own licence files for this computer exist and every one is empty. Central
        writes one as soon as somebody signs in; a plugin can be installed without activating
        it, and then nothing says so (L2, 2026-12-15)."""
        base = p.drive_c / LICENCES
        try:
            device = (base / "LastAcceptableMACAddress.txt").read_text(errors="replace").strip()
            texts = [f.read_text(errors="replace") for f in base.glob(f"*_{device}.wle")] if re.fullmatch(r"[0-9A-Fa-f]{12}", device) else []
        except OSError: return False
        return bool(texts) and all(_EMPTY_LICENCES.search(t) for t in texts)

    def closing_note(self, p):
        names = self.unlicensed(p)
        if not names: return None
        one = len(names) == 1; some = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
        return (f"{some} still {'needs its licence' if one else 'need their licences'}",
                f"{'It is' if one else 'They are'} installed, but not activated on this computer, so your DAW will not list {'it' if one else 'them'}.\n\n"
                f"Open {MANAGER} again, go to its Licenses page and activate {'it' if one else 'them'} on this computer. "
                f"Then close {MANAGER} and rescan plugins in your DAW.")

    def unlicensed(self, p) -> list[str]:
        if self.no_licences(p): return self._bundles(p)
        return sorted(n for n, why in self.rejected(p).items() if _NO_LICENCE.search(why))

    # -- what is installed ---------------------------------------------------------------
    def products(self, p):
        """One product per plugin bundle, its newest major version: Central keeps
        the older "Plug-Ins V<n>" folders beside the new one. Licence state only where
        the WaveShell said there is none."""
        without = {n.lower() for n in self.unlicensed(p)}
        best: dict[str, tuple[int, str, Path]] = {}
        for root in PLUGIN_ROOTS:
            base = p.drive_c / root
            try: dirs = sorted(base.iterdir())
            except OSError: continue
            for d in dirs:
                m = _PLUGIN_DIR.match(d.name)
                if not m or not d.is_dir(): continue
                ver = int(m.group(1) or 0)
                for b in d.glob("*.bundle"):
                    key = b.stem.lower()
                    if key not in best or ver > best[key][0]: best[key] = (ver, b.stem, d)
        return [Product(name=n, vendor=self.id, kind="Plugin", version=f"V{v}" if v else "", install_dir=p.to_win(d),
                        licensed=False if n.lower() in without else None)
                for _k, (v, n, d) in sorted(best.items())]

    def logs(self, p):
        return {"waves-central.log": p.user_dir / "AppData/Roaming/Waves Audio/Waves Central/Logs/Waves-Central.log"}

    def product_notes(self, p):
        return [Note(MANAGER, "patched",
                     "It asks Windows' PowerShell for its version before it starts; this app's PowerShell answers. "
                     "Signing in and installing plugins work. A DAW lists a Waves plugin only when its licence is on "
                     "this computer: check the Licenses page in Waves Central, then rescan plugins in the DAW.")]

    # -- health ---------------------------------------------------------------------------
    def checks(self, p):
        m = self._manager(p)
        c = [Check(f"{MANAGER} installed", m is not None, (m.version if m else "") or "",
                   fix=f"get it from {self.download_page}, then: vstenv manager waves install <file>")]
        if m is not None:
            from ... import gecko
            c.append(Check("Waves preset browser (Wine Gecko)", gecko.installed(p), gecko.VERSION, fix="vstenv setup"))
        if without := self.unlicensed(p):
            c.append(Check("Waves plugins licensed", False,
                           f"installed, but with no licence on this computer, so a DAW does not list them: {', '.join(without)}",
                           fix=f"open {MANAGER}, activate them on this computer on its Licenses page, then rescan in the DAW"))
        return c


VENDOR = Waves()
