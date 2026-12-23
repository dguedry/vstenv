"""Windows runtime pieces every vendor's software needs in the prefix: real
fonts with substitutes for the Segoe family, and Microsoft's own C runtime in
place of Wine's builtin. Electron applications (Native Access, IK Product
Manager) and NI's installers all fail without them; nothing here is specific
to one vendor.
"""
import os, shutil, subprocess, tempfile
from pathlib import Path
from . import paths
from .download import fetch
from . import tools, pe
from .progress import null_reporter
from .wine import Prefix
from . import fontalias

# winetricks ucrtbase2019 source: last VC2019 redist that still ships ucrtbase.dll
UCRT_URL = "https://download.visualstudio.microsoft.com/download/pr/85d47aa9-69ae-4162-8300-e6b7e4bf3cf3/52B196BBE9016488C735E7B41805B651261FFA5D7AA86EB6A1D0095BE83687B2/VC_redist.x64.exe"
UCRT_SHA256 = "52b196bbe9016488c735e7b41805b651261ffa5d7aa86eb6a1d0095be83687b2"
VC2022_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"

def need(tool):
    if not shutil.which(tool): raise RuntimeError(f"missing host tool: {tool}")

# --- fonts + FontSubstitutes -------------------------------------------------------
# Only the four base faces per family: extra same-family faces (Condensed,
# ExtraLight...) poison Wine's font matching and re-trigger the GDI storm.
BASE_STYLES = {"regular", "book", "bold", "italic", "oblique", "bold italic", "bold oblique"}
FAMILIES = {  # family -> required?
    "DejaVu Sans": True, "DejaVu Sans Mono": True, "DejaVu Serif": True,
    "Liberation Sans": True, "Liberation Serif": True, "Liberation Mono": True,
    "Noto Sans Symbols": False, "Noto Sans Symbols2": False, "Noto Color Emoji": False,
}
PURGE = ("DejaVuSansCondensed", "DejaVuSans-ExtraLight", "DejaVuSansMono-Oblique", "DejaVuSansMono-BoldOblique",
         "DejaVuSerifCondensed", "Ubuntu-M", "Ubuntu-MI", "Ubuntu-L", "Ubuntu-LI", "Ubuntu-C", "Ubuntu-Th")
FONT_FALLBACK = {
    "DejaVu": ("https://github.com/dejavu-fonts/dejavu-fonts/releases/download/version_2_37/dejavu-fonts-ttf-2.37.zip", None),
    "Liberation": ("https://github.com/liberationfonts/liberation-fonts/files/7261482/liberation-fonts-ttf-2.1.5.tar.gz", None),
}

def host_fonts() -> dict[str, list[Path]]:
    """family -> base-style font files, via fontconfig."""
    found: dict[str, list[Path]] = {}
    try:
        out = subprocess.run(["fc-list", "--format", "%{file}|%{family}|%{style}\n"], capture_output=True, text=True, timeout=30).stdout
    except Exception: return found
    for line in out.splitlines():
        try: file, fams, styles = line.split("|", 2)
        except ValueError: continue
        fam_set = {f.strip() for f in fams.split(",")}
        style = styles.split(",")[0].strip().lower()
        for fam in FAMILIES:
            if fam in fam_set and file.lower().endswith((".ttf", ".otf")) and (style in BASE_STYLES or fam.startswith("Noto")):
                found.setdefault(fam, []).append(Path(file))
    return found

def _fallback_fonts(reporter, missing: set[str]) -> dict[str, list[Path]]:
    r = null_reporter(reporter); got = {}
    for vendor, (url, sha) in FONT_FALLBACK.items():
        fams = [f for f in missing if f.startswith(vendor)]
        if not fams: continue
        arc = fetch(url, paths.DOWNLOADS / Path(url).name, sha256=sha, reporter=r, label=vendor + " fonts")
        d = paths.DOWNLOADS / (vendor + "-fonts"); shutil.rmtree(d, ignore_errors=True); d.mkdir()
        if arc.suffix == ".zip":
            import zipfile; zipfile.ZipFile(arc).extractall(d)
        else:
            import tarfile; tarfile.open(arc).extractall(d, filter="tar")
        for ttf in d.rglob("*.ttf"):
            stem = ttf.stem
            if any(x in stem for x in PURGE) or "Condensed" in stem or "ExtraLight" in stem: continue
            fam = {"DejaVuSans": "DejaVu Sans", "DejaVuSansMono": "DejaVu Sans Mono", "DejaVuSerif": "DejaVu Serif",
                   "LiberationSans": "Liberation Sans", "LiberationSerif": "Liberation Serif", "LiberationMono": "Liberation Mono"}.get(stem.split("-")[0])
            if fam in fams: got.setdefault(fam, []).append(ttf)
    return got

def fonts(p: Prefix, reporter=None) -> dict:
    r = null_reporter(reporter)
    r.step("Installing fonts into the prefix")
    fdir = p.drive_c / "windows/Fonts"; fdir.mkdir(parents=True, exist_ok=True)
    have = host_fonts()
    missing = {f for f, req in FAMILIES.items() if f not in have}
    if missing & {f for f, req in FAMILIES.items() if req}:
        have.update(_fallback_fonts(r, missing))
    copied = 0
    for fam, files in have.items():
        for f in files:
            if any(x in f.stem for x in PURGE): continue
            dst = fdir / f.name
            if not dst.exists() or dst.stat().st_size != f.stat().st_size:
                shutil.copy2(f, dst); copied += 1
    for f in fdir.iterdir():
        if any(f.name.startswith(x) for x in PURGE): f.unlink()
    still = [f for f, req in FAMILIES.items() if req and f not in have]
    if still: r.fail(f"missing required fonts: {', '.join(still)}"); return {"missing": still}
    # Listed in the Fonts key too, or DirectWrite does not see them (see fontalias.FONTS_KEY)
    placed = {f.name for files in have.values() for f in files if (fdir / f.name).exists()}
    entries = {e: n for n in sorted(placed) if (e := fontalias.registry_entry(fdir / n))}
    rc = fontalias.register(p, entries)
    if rc: r.fail(f"registering the fonts failed (regedit exit {rc})"); return {"missing": []}
    r.ok(f"{len(list(fdir.iterdir()))} fonts, {copied} new" + ("" if rc is None else ", registered"))
    return {"families": sorted(have), "missing": sorted(missing)}

VST2_64 = r"C:\Program Files\VstPlugins"
VST2_32 = r"C:\Program Files (x86)\VstPlugins"
VST2_KEY_64 = r"Software\VST"
VST2_KEY_32 = r"Software\Wow6432Node\VST"

def vst2_path_changes(p: Prefix) -> dict[str, str]:
    """{key: path} to write for the VST2 install folders. A folder already set (by the
    user or an installer) is kept, with one exception: a 32-bit folder that is the same
    as the 64-bit one. vstenv used to set both to VST2_64, and XLN's Online Installer
    stops on that ("The 64-bit and 32-bit paths are the same")."""
    from .programs import reg_sections
    try: secs = {k.lower(): v for k, v in reg_sections((p.path / "system.reg").read_text(errors="replace")).items()}
    except OSError: secs = {}
    cur64 = secs.get(VST2_KEY_64.lower(), {}).get("VSTPluginsPath", "")
    cur32 = secs.get(VST2_KEY_32.lower(), {}).get("VSTPluginsPath", "")
    out = {}
    if not cur64: out[VST2_KEY_64] = cur64 = VST2_64
    if not cur32 or cur32.rstrip("\\").lower() == cur64.rstrip("\\").lower():
        out[VST2_KEY_32] = VST2_32 if cur64.rstrip("\\").lower() != VST2_32.lower() else VST2_64
    return out

def registry(p: Prefix, reporter=None):
    r = null_reporter(reporter)
    r.step("Font substitutes and DLL overrides")
    fdir = p.drive_c / "windows/Fonts"
    noto_sym = (fdir / "NotoSansSymbols-Regular.ttf").exists()
    noto_sym2 = (fdir / "NotoSansSymbols2-Regular.ttf").exists()
    noto_emoji = (fdir / "NotoColorEmoji.ttf").exists()
    # With the Segoe UI alias faces installed (fontalias), GDI uses them too: the
    # substitutes only cover what the alias lacks.
    segoe = fontalias.status(p)["installed"]
    subs = {
        "Segoe UI Black": "Segoe UI" if segoe else "DejaVu Sans",
    }
    aliased = ("Segoe UI", "Segoe UI Light", "Segoe UI Semibold", "Segoe UI Semilight")
    if not segoe: subs.update({k: "DejaVu Sans" for k in aliased})
    subs.update({
        "Segoe UI Symbol": "Noto Sans Symbols" if noto_sym else "DejaVu Sans",
        "Segoe UI Emoji": "Noto Color Emoji" if noto_emoji else "DejaVu Sans",
        "Segoe MDL2 Assets": "Noto Sans Symbols2" if noto_sym2 else "DejaVu Sans",
        "Segoe Fluent Icons": "Noto Sans Symbols2" if noto_sym2 else "DejaVu Sans",
        "Tahoma": "DejaVu Sans", "Verdana": "DejaVu Sans", "Microsoft Sans Serif": "DejaVu Sans",
        "Calibri": "Liberation Sans", "Cambria": "Liberation Serif", "Consolas": "DejaVu Sans Mono",
    })
    dlls = ["ucrtbase", "msvcp140", "msvcp140_1", "msvcp140_2", "msvcp140_atomic_wait", "msvcp140_codecvt_ids",
            "vcruntime140", "vcruntime140_1", "concrt140", "vcomp140"]
    reg = ["Windows Registry Editor Version 5.00", "",
           r"[HKEY_LOCAL_MACHINE\Software\Microsoft\Windows NT\CurrentVersion\FontSubstitutes]"]
    reg += [f'"{k}"="{v}"' for k, v in subs.items()]
    if segoe: reg += [f'"{k}"=-' for k in aliased]           # a substitute would hide the alias faces from GDI
    reg += ["", r"[HKEY_CURRENT_USER\Software\Wine\DllOverrides]"] + [f'"{d}"="native,builtin"' for d in dlls] + [""]
    # Wine's X11 driver asks the window manager for focus via WM_TAKE_FOCUS on
    # every activation (UseTakeFocus defaults to Y); with a plugin editor and a
    # DAW sharing the screen, each click on a plugin makes its Wine window raise
    # itself to the front. UseTakeFocus=N lets the window manager decide, which
    # stops the raise-on-click. (A per-plugin editor is embedded by the DAW, but
    # standalone and detached editor windows hit this.)
    reg += ["", r"[HKEY_CURRENT_USER\Software\Wine\X11 Driver]", '"UseTakeFocus"="N"', ""]
    # The default VST2 install folders. Old installers (IK's Sonik Synth, SampleTank
    # standalones) ask where to put the .dll, or read this key as the default; point
    # them at folders yabridge already scans so the plugin is bridged with no extra
    # step (both are in yabridge.STANDARD_DIRS).
    for hive, path in vst2_path_changes(p).items():
        reg += ["", f"[HKEY_LOCAL_MACHINE\\{hive}]", f'"VSTPluginsPath"="{path}"'.replace("\\", "\\\\"), ""]
    rc = p.reg_import("\r\n".join(reg), "vstenv-setup.reg")
    if rc != 0: r.fail(f"regedit exit {rc}")
    else: r.ok()

# --- real C runtime -----------------------------------------------------------------------
def vc_runtime(p: Prefix, reporter=None):
    r = null_reporter(reporter)
    s32 = p.drive_c / "windows/system32"
    r.step("Installing real ucrtbase.dll (VC2019 redist)")
    if (s32 / "ucrtbase.dll.wine-builtin.bak").exists() and (s32 / "ucrtbase.dll").stat().st_size > 900_000:
        r.skip("present")
    else:
        vc19 = fetch(UCRT_URL, paths.DOWNLOADS / "VC_redist2019.x64.exe", sha256=UCRT_SHA256, reporter=r, label="VC2019")
        with tempfile.TemporaryDirectory() as t:
            files = tools.extract_cabinets(vc19, Path(t), r)          # bootstrapper -> attached cabinets -> a10 (a cabinet) -> ucrtbase.dll
            src = next((x for x in files if x.name.lower() == "ucrtbase.dll"), None)
            if src is None: raise RuntimeError("ucrtbase.dll not found in VC2019 redist")
            bak = s32 / "ucrtbase.dll.wine-builtin.bak"
            if not bak.exists() and (s32 / "ucrtbase.dll").exists(): shutil.copy2(s32 / "ucrtbase.dll", bak)
            shutil.copy2(src, s32 / "ucrtbase.dll")
        r.ok()
    r.step("Installing matched VC++ 2022 x64 runtime")
    old = vc_outdated(p)
    if (s32 / "vcruntime140.dll.bak").exists() and (s32 / "msvcp140.dll.bak").exists() and not old:
        r.skip("present")
    else:
        vc22 = fetch(VC2022_URL, paths.DOWNLOADS / "VC_redist2022.x64.exe", reporter=r, label="VC2022")
        with tempfile.TemporaryDirectory() as t:
            files = tools.extract_cabinets(vc22, Path(t), r)
            x64 = [x for x in files if x.name.endswith("_amd64")]
            if not any(x.name == "vcruntime140.dll_amd64" for x in x64): raise RuntimeError("x64 runtime not found in VC2022 redist")
            n = 0
            for x in x64:
                dll = x.name[: -len("_amd64")]
                if (s32 / dll).exists() and not (s32 / (dll + ".bak")).exists() and _is_wine_builtin(s32 / dll):
                    shutil.copy2(s32 / dll, s32 / (dll + ".bak"))
                elif not (s32 / (dll + ".bak")).exists() and dll in ("vcruntime140.dll", "msvcp140.dll"):
                    (s32 / (dll + ".bak")).touch()       # the marker status() reads; no builtin left to keep
                tmp = s32 / (dll + ".vstenv-new")        # a new file, then a rename: a running program keeps the one it mapped
                shutil.copy2(x, tmp); os.replace(tmp, s32 / dll); n += 1
        r.ok(f"{n} DLLs" + (f"; replaced older copies an installer left ({', '.join(old)})" if old else ""))

# Programs built with Visual Studio 2022 17.10 or later crash inside an older
# msvcp140.dll the moment they lock a std::mutex (a null read: the mutex is now
# built at compile time and the old DLL expects it to have been constructed at
# run time). A vendor installer that carries a VC++ 2015-2019 redistributable
# puts such DLLs over ours: Wine's installer service replaces newer files with
# older ones for some of them (seen with the 14.0.24215 redist: vcruntime140,
# concrt140, vcomp140, vccorlib140; issue #39: msvcp140, NTKDaemon crashing at
# msvcp140+0x18c34 at start).
VC_MINIMUM = (14, 40)
VC_DLLS = ("msvcp140", "msvcp140_1", "msvcp140_2", "msvcp140_atomic_wait", "msvcp140_codecvt_ids",
           "vcruntime140", "vcruntime140_1", "concrt140", "vcomp140", "vccorlib140")

def _is_wine_builtin(dll: Path) -> bool:
    try:
        with open(dll, "rb") as h: return b"Wine builtin DLL" in h.read(0x100)
    except OSError: return False

def vc_outdated(p: Prefix) -> list[str]:
    """The 64-bit VC++ runtime DLLs in the prefix that are Microsoft's and older
    than programs built today need, as "name version". Wine's own are left out:
    they are what a prefix has before setup, and status() reports that."""
    s32 = p.drive_c / "windows/system32"; out = []
    for d in VC_DLLS:
        f = s32 / f"{d}.dll"
        if not f.is_file() or _is_wine_builtin(f): continue
        v = pe.version(f)
        try: num = tuple(int(x) for x in (v or "").split(".")[:2])
        except ValueError: continue
        if len(num) == 2 and num < VC_MINIMUM: out.append(f"{d}.dll {v}")
    return out

def heal_vc_runtime(p: Prefix, reporter=None) -> bool:
    """Put the current VC++ runtime back when an installer replaced it with an
    older one. True when it had to. Cheap when nothing is wrong."""
    if not (p.drive_c / "windows/system32/vcruntime140.dll.bak").exists(): return False    # setup has not run
    if not vc_outdated(p): return False
    vc_runtime(p, reporter); return True

# Windows tells a program it runs on Windows 8 unless the program's manifest
# says it knows Windows 10. Microsoft's rundll32.exe has that manifest; Wine's
# has none, and Wine reads one from a file beside a program that has none
# built in. WiX runs an installer's .NET steps inside rundll32, and one that
# asks .NET for the Windows version got 6.2 ("requires Windows 10 or later":
# iLok License Support 6, issue #38).
RUNDLL32_MANIFEST = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
<assemblyIdentity type="win32" name="Wine.Rundll32" version="0.0.0.0"/>
<compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
    <application>
        <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/>
        <supportedOS Id="{1f676c76-80e1-4239-95bb-83d0f6d0da78}"/>
        <supportedOS Id="{4a2f28e3-53b9-4441-ba9c-d69d4a4a6e38}"/>
        <supportedOS Id="{35138b9a-5d96-4fbd-8e2d-a2440225f93a}"/>
    </application>
</compatibility>
</assembly>
"""

def rundll32_manifest(p: Prefix) -> int:
    """Write the manifest beside both rundll32.exe; the number written now."""
    n = 0
    for d in ("system32", "syswow64"):
        folder = p.drive_c / "windows" / d
        f = folder / "rundll32.exe.manifest"
        if not folder.is_dir(): continue
        try:
            if f.read_text() == RUNDLL32_MANIFEST: continue
        except OSError: pass
        f.write_text(RUNDLL32_MANIFEST); n += 1
    return n

def install(p: Prefix, reporter=None):
    rundll32_manifest(p)
    fonts(p, reporter)
    try: fontalias.install(p, reporter)          # needs the network once; dialogs stay blank without it
    except Exception as e:
        r = null_reporter(reporter); r.step("Segoe UI font family for DirectWrite (dialog text)"); r.fail(str(e)[:100])
    try: fontalias.install_tahoma(p, reporter)   # needs the network once; labels stay clipped without it
    except Exception as e:
        r = null_reporter(reporter); r.step("Tahoma font (plugin labels at Windows widths)"); r.fail(str(e)[:100])
    vc_runtime(p, reporter); registry(p, reporter)

def status(p: Prefix) -> dict:
    s32 = p.drive_c / "windows/system32"
    st = {"fonts": (p.drive_c / "windows/Fonts/DejaVuSans.ttf").exists(),
          "ucrtbase": (s32 / "ucrtbase.dll.wine-builtin.bak").exists(),
          "vc_runtime": (s32 / "vcruntime140.dll.bak").exists(),
          "segoe": fontalias.status(p)["installed"]}
    st["prepared"] = st["fonts"] and st["vc_runtime"]
    return st
