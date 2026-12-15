"""Waves: Waves Central and the plugins it installs.

Central is an Electron application with an ordinary (NSIS) setup. The one thing
that stopped it under Wine was PowerShell: it asks for $PSVersionTable as it
starts, and refused to open ("Waves Central cannot access PowerShell") when
Wine's placeholder said nothing. The app's own PowerShell stand-in answers
(tools/psshim), for the whole prefix, so Central needs nothing at launch and
gets a desktop menu entry like any program (menu_entry).

Seen working: the setup, and Central opening to its licence agreement (17.1.8).
Not tried yet: signing in, activating, and installing plugins. The sign-in
link it registers (waves-central://) is picked up by the generic handler for
schemes a program registers itself (urlschemes.program_schemes).

Waves plugins are not separate VST files: Central puts one .bundle per plugin
under "Waves/Plug-Ins V<n>", and a single WaveShell in the standard VST3 and
VST2 folders presents them all. So the inventory reads the bundles.
"""
from __future__ import annotations

import re
from pathlib import Path

from .. import Vendor, Product, Note, Check
from ...wine import Prefix

MANAGER = "Waves Central"
MANAGER_EXE = "Waves Central.exe"
PLUGIN_ROOTS = (Path("Program Files (x86)/Waves"), Path("Program Files/Waves"))
_PLUGIN_DIR = re.compile(r"^Plug-Ins(?: V(\d+))?$", re.I)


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

    # -- what is installed ---------------------------------------------------------------
    def products(self, p):
        """One product per plugin bundle, its newest major version: Central keeps
        the older "Plug-Ins V<n>" folders beside the new one. No licence state:
        Waves does not expose it in a form read here."""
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
        return [Product(name=n, vendor=self.id, kind="Plugin", version=f"V{v}" if v else "", install_dir=p.to_win(d))
                for _k, (v, n, d) in sorted(best.items())]

    def logs(self, p):
        return {"waves-central.log": p.user_dir / "AppData/Roaming/Waves Audio/Waves Central/Logs/Waves-Central.log"}

    def product_notes(self, p):
        return [Note(MANAGER, "patched",
                     "It would not start without an answer from Windows' PowerShell; this app's PowerShell gives it one. "
                     "It installs and opens. Signing in, activating licences and installing plugins have not been "
                     "tested yet: please tell us how it goes with the Works? button.")]

    # -- health ---------------------------------------------------------------------------
    def checks(self, p):
        m = self._manager(p)
        return [Check(f"{MANAGER} installed", m is not None, (m.version if m else "") or "",
                      fix=f"get it from {self.download_page}, then: vstenv manager waves install <file>")]


VENDOR = Waves()
