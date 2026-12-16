"""Wine Gecko: the web page engine behind Internet Explorer's WebBrowser control.

Waves' plugins (V12 and newer) show their preset browser as a local web page in
that control, inside the plugin's own window. Without Gecko the window is empty.

Two things have to be there. The engine, from WineHQ, in the version this Wine's
mshtml asks for. And mshtml's own registration: the prefix is created with mshtml
disabled (wine.py, dll_overrides), so nothing ever registered what opens a
text/html page, and even with the engine in place the window stayed empty.

Programs the app starts keep mshtml disabled: nothing they ship needs it, and
wineboot would ask about Gecko. Plugin hosts get no such override, so this only
reaches plugins. They are 64-bit here, so the 32-bit engine is not installed.
"""
from __future__ import annotations

from . import paths
from .download import fetch
from .progress import null_reporter
from .wine import Prefix

# GECKO_VERSION and the x86_64 GECKO_SHA in Wine's dlls/appwiz.cpl/addons.c;
# scripts/build-wine-fixes.sh stops when a newer Wine wants another one.
VERSION = "2.47.4"
SHA256 = "e590b7d988a32d6aa4cf1d8aa3aa3d33766fdd4cf4c89c2dcc2095ecb28d066f"
URL = f"https://dl.winehq.org/wine/wine-gecko/{VERSION}/wine-gecko-{VERSION}-x86_64.msi"
HTML_KEY = r"HKLM\Software\Classes\MIME\Database\Content Type\text/html"

def installed(p: Prefix) -> bool:
    return (p.drive_c / f"windows/system32/gecko/{VERSION}/wine_gecko/xul.dll").is_file()

def registered(p: Prefix) -> bool:
    return bool(p.reg_query(HTML_KEY).get("CLSID"))

def _overrides(p: Prefix) -> dict:
    """The prefix's usual ones, with mshtml enabled."""
    return {"WINEDLLOVERRIDES": ";".join(x for x in p.dll_overrides().split(";") if not x.startswith("mshtml="))}

def install(p: Prefix, reporter=None) -> bool:
    """Returns True if something was installed or repaired now."""
    r = null_reporter(reporter)
    r.step("Installing Wine Gecko (web pages inside plugins)")
    have = installed(p)
    if have and registered(p): r.skip("already"); return False
    if not have:
        msi = fetch(URL, paths.DOWNLOADS / URL.rsplit("/", 1)[1], sha256=SHA256, reporter=r, label=f"Wine Gecko {VERSION}")
        cp = p.run(["msiexec", "/i", str(msi), "/qn"], timeout=600)
        if cp.returncode != 0 or not installed(p): r.fail(f"msiexec exit {cp.returncode}"); return False
    # only with the engine there: mshtml would ask to download it otherwise
    if not registered(p):
        cp = p.run(["regsvr32", "/s", "mshtml.dll"], timeout=120, env=_overrides(p))
        if cp.returncode != 0 or not registered(p): r.fail(f"regsvr32 exit {cp.returncode}"); return False
    r.ok(VERSION); return True
