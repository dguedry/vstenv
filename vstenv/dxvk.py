"""DXVK: Direct3D on Vulkan, for plugin GUIs that Wine's own renderer draws wrong.

Recent JUCE-based plugins (IK Multimedia's are the ones we hit) draw through
Direct3D and do not repaint correctly under WineD3D: switching a tab leaves the
previous screen behind until the window is resized or hovered over, which also
makes clicks look like they were ignored. DXVK translates Direct3D to Vulkan and
draws them correctly.

It is only worth installing when the machine has a *real* Vulkan driver. Any
GPU with a Mesa or NVIDIA driver qualifies, integrated graphics included; a
plugin editor is a trivial workload. What does not qualify is software
rendering (lavapipe/llvmpipe, what you get in a VM or with no driver
installed): it would draw the GUI on the CPU and steal cycles from the audio
thread, which is worse than the redraw quirk it fixes. On such a machine we
leave WineD3D alone and Health says what to install.
"""
import json, os, re, shutil, subprocess, tarfile
from pathlib import Path

from . import paths
from .download import fetch
from .progress import null_reporter
from .wine import Prefix

# Pinned so a build is reproducible; the tarball's hash is checked on download.
DXVK = {
    "version": "3.1",
    "url": "https://github.com/doitsujin/dxvk/releases/download/v3.1/dxvk-3.1.tar.gz",
    "sha256": "30f9cc326874be344285582275446968cfa4c069db31ce56df312d6644179154",
}
# The DLLs DXVK replaces. d3d8 is left out: nothing here needs it.
DLLS = ("d3d9", "d3d10core", "d3d11", "dxgi")
# Both bitnesses: the tarball's x64 DLLs go to system32, its x32 ones to
# syswow64. The override below is per DLL name, not per bitness, so a prefix
# with only the 64-bit set told Wine "native" for 32-bit programs too, and
# every 32-bit program importing d3d9 died at startup with
# STATUS_DLL_NOT_FOUND (Jamstix 4 Manager, a 32-bit Delphi app: exit 53).
ARCHES = (("x64", "windows/system32"), ("x32", "windows/syswow64"))
# "native,builtin": DXVK first, Wine's own Direct3D if the DXVK DLL cannot be
# loaded, rather than no program at all.
OVERRIDE = "native,builtin"
MARKER = "vstenv-dxvk.json"          # in the prefix, records what we installed
BACKUP_SUFFIX = ".wine-builtin"       # Wine's own DLL, kept next to the DXVK one

# --- is Vulkan usable here? ---------------------------------------------------------------------
SOFTWARE_RENDERERS = ("llvmpipe", "lavapipe", "swiftshader", "softpipe")

VULKAN_1_3 = 1 << 22 | 3 << 12           # the least DXVK 2 and 3 work with

_vulkan_memo: list[dict] | None = None

def vulkan_devices() -> list[dict]:
    """_vulkan_devices, asked once per run of the app: vulkaninfo took a quarter
    second and the GPUs do not change while the app is open."""
    global _vulkan_memo
    if _vulkan_memo is None: _vulkan_memo = _vulkan_devices()
    return [dict(x) for x in _vulkan_memo]

def _vulkan_devices() -> list[dict]:
    """Vulkan devices this machine reports: [{'name', 'type', 'software'}], and 'lacks'
    for one DXVK cannot use (what it is missing). Empty
    when Vulkan is unavailable. Uses vulkaninfo when present, otherwise reads the
    ICD manifests, which at least tells us a driver is installed."""
    out: list[dict] = []
    if shutil.which("vulkaninfo"):
        try:
            cp = subprocess.run(["vulkaninfo", "--summary"], capture_output=True, text=True, timeout=30)
            # One block per device ("GPU0:", "GPU1:", ...); deviceType comes before
            # deviceName, so collect per block rather than pairing lines as they come.
            cur: dict = {}
            def flush():
                if cur.get("name"):
                    kind = cur.get("type", "")
                    out.append({"name": cur["name"], "type": kind,
                                "software": kind.endswith("CPU")
                                            or any(s in cur["name"].lower() for s in SOFTWARE_RENDERERS)
                                            or any(s in cur.get("driver", "").lower() for s in SOFTWARE_RENDERERS)})
                cur.clear()
            for line in cp.stdout.splitlines():
                if re.match(r"\s*GPU\d+:", line): flush()
                elif (m := re.search(r"deviceName\s*=\s*(.+)", line)): cur["name"] = m.group(1).strip()
                elif (m := re.search(r"deviceType\s*=\s*(\S+)", line)): cur["type"] = m.group(1).strip()
                elif (m := re.search(r"driverName\s*=\s*(.+)", line)): cur["driver"] = m.group(1).strip()
            flush()
            if out:
                # The summary does not say what a GPU can do; the loader does.
                lacks = {d["name"]: d["lacks"] for d in _devices_via_loader() if d.get("lacks")}
                for d in out:
                    if d["name"] in lacks: d["lacks"] = lacks[d["name"]]
                return out
        except (OSError, subprocess.SubprocessError): pass
    # No vulkaninfo (it lives in vulkan-tools and is often absent). Ask the Vulkan
    # loader itself through ctypes: enumerate physical devices and read their type.
    # Note what does NOT work here: counting ICD manifests in /usr/share/vulkan.
    # Mesa ships a manifest for every GPU family it supports (asahi, panfrost,
    # radeon, ...) on every machine, so their presence says nothing about the
    # hardware present -- a VM with no GPU lists a dozen of them.
    out.extend(_devices_via_loader())
    # The same physical device can be enumerated more than once when several ICD
    # manifests point at it, which is normal inside a Flatpak sandbox.
    seen, unique = set(), []
    for d in out:
        key = (d["name"], d["software"])
        if key in seen: continue
        seen.add(key); unique.append(d)
    return unique

def _devices_via_loader() -> list[dict]:
    """Enumerate Vulkan devices through libvulkan directly."""
    import ctypes
    try: lib = ctypes.CDLL("libvulkan.so.1")
    except OSError: return []

    class AppInfo(ctypes.Structure):
        _fields_ = [("sType", ctypes.c_int), ("pNext", ctypes.c_void_p), ("pApplicationName", ctypes.c_char_p),
                    ("applicationVersion", ctypes.c_uint32), ("pEngineName", ctypes.c_char_p),
                    ("engineVersion", ctypes.c_uint32), ("apiVersion", ctypes.c_uint32)]
    class InstInfo(ctypes.Structure):
        _fields_ = [("sType", ctypes.c_int), ("pNext", ctypes.c_void_p), ("flags", ctypes.c_uint32),
                    ("pApplicationInfo", ctypes.POINTER(AppInfo)), ("enabledLayerCount", ctypes.c_uint32),
                    ("ppEnabledLayerNames", ctypes.c_void_p), ("enabledExtensionCount", ctypes.c_uint32),
                    ("ppEnabledExtensionNames", ctypes.c_void_p)]
    # VkPhysicalDeviceProperties: the fields we need are at the front, then a 256-byte name
    class Props(ctypes.Structure):
        _fields_ = [("apiVersion", ctypes.c_uint32), ("driverVersion", ctypes.c_uint32),
                    ("vendorID", ctypes.c_uint32), ("deviceID", ctypes.c_uint32),
                    ("deviceType", ctypes.c_uint32), ("deviceName", ctypes.c_char * 256),
                    ("pipelineCacheUUID", ctypes.c_uint8 * 16), ("limits", ctypes.c_uint8 * 504),
                    ("sparseProperties", ctypes.c_uint8 * 20)]

    class Vulkan12(ctypes.Structure):                                    # VkPhysicalDeviceVulkan12Features
        _fields_ = [("sType", ctypes.c_int), ("pNext", ctypes.c_void_p), ("on", ctypes.c_uint32 * 47)]
    class Features2(ctypes.Structure):                                   # VkPhysicalDeviceFeatures2
        _fields_ = [("sType", ctypes.c_int), ("pNext", ctypes.c_void_p), ("on", ctypes.c_uint32 * 55)]

    def lacks(dev, api: int) -> str:
        """What DXVK needs and this GPU cannot do; "" when it is fine, or not known."""
        if api < VULKAN_1_3: return f"Vulkan 1.3 (it has {api >> 22 & 0x7f}.{api >> 12 & 0x3ff})"
        if not modern: return ""
        v12 = Vulkan12(51, None); f2 = Features2(1000059000, ctypes.cast(ctypes.pointer(v12), ctypes.c_void_p))
        lib.vkGetPhysicalDeviceFeatures2(dev, ctypes.byref(f2))
        return "" if v12.on[9] else "a Vulkan feature (descriptor indexing)"     # Intel before Skylake

    inst, modern = ctypes.c_void_p(), True
    app = AppInfo(0, None, b"vstenv", 1, b"vstenv", 1, VULKAN_1_3)
    info = InstInfo(1, None, 0, ctypes.pointer(app), 0, None, 0, None)  # INSTANCE_CREATE_INFO
    if lib.vkCreateInstance(ctypes.byref(info), None, ctypes.byref(inst)) != 0:
        modern, app.apiVersion = False, 1 << 22                         # a loader from Vulkan 1.0 takes no more
        if lib.vkCreateInstance(ctypes.byref(info), None, ctypes.byref(inst)) != 0: return []
    try:
        n = ctypes.c_uint32(0)
        if lib.vkEnumeratePhysicalDevices(inst, ctypes.byref(n), None) != 0 or n.value == 0: return []
        devs = (ctypes.c_void_p * n.value)()
        if lib.vkEnumeratePhysicalDevices(inst, ctypes.byref(n), devs) != 0: return []
        found = []
        for d in devs[:n.value]:
            pr = Props()
            lib.vkGetPhysicalDeviceProperties(ctypes.c_void_p(d), ctypes.byref(pr))
            name = pr.deviceName.decode(errors="replace").strip("\x00")
            # VK_PHYSICAL_DEVICE_TYPE_CPU == 4
            found.append({"name": name, "type": f"type {pr.deviceType}",
                          "software": pr.deviceType == 4 or any(sw in name.lower() for sw in SOFTWARE_RENDERERS),
                          "lacks": lacks(ctypes.c_void_p(d), pr.apiVersion)})
        return found
    except Exception:
        return []
    finally:
        try: lib.vkDestroyInstance(inst, None)
        except Exception: pass

def vulkan_ok() -> tuple[bool, str]:
    """(usable, detail). Usable means at least one hardware Vulkan device that DXVK takes."""
    devs = vulkan_devices()
    if not devs:
        return False, "no Vulkan driver found (install mesa-vulkan-drivers for AMD/Intel, or your GPU vendor's driver)"
    hw = [d for d in devs if not d["software"]]
    if not hw:
        names = ", ".join(d["name"] for d in devs)
        return False, f"only software rendering available ({names}): DXVK would draw plugin GUIs on the CPU"
    fit = [d for d in hw if not d.get("lacks")]
    if not fit: return False, "; ".join(f"{d['name']} lacks {d['lacks']}, which DXVK needs" for d in hw)
    return True, ", ".join(d["name"] for d in fit)

def too_old() -> bool:
    """There is a graphics card, and DXVK can use none. (Not: no driver was found, which
    can be a passing fault and is no reason to take DXVK out again.)"""
    hw = [d for d in vulkan_devices() if not d["software"]]
    return bool(hw) and all(d.get("lacks") for d in hw)

# --- install ------------------------------------------------------------------------------------
def marker(p: Prefix) -> dict | None:
    f = p.drive_c / MARKER
    try: return json.loads(f.read_text()) if f.exists() else None
    except (OSError, ValueError): return None

def installed_version(p: Prefix) -> str | None:
    m = marker(p)
    return m.get("version") if m else None

def _extract(reporter) -> dict[str, Path]:
    """The tarball's DLL folders by architecture: {'x64': dir, 'x32': dir}."""
    r = null_reporter(reporter)
    tgz = fetch(DXVK["url"], paths.DOWNLOADS / Path(DXVK["url"]).name, sha256=DXVK.get("sha256"), reporter=r, label="DXVK")
    d = paths.DOWNLOADS / f"dxvk-{DXVK['version']}-x"
    shutil.rmtree(d, ignore_errors=True); d.mkdir(parents=True)
    with tarfile.open(tgz) as t: t.extractall(d, filter="tar")
    out = {}
    for arch, _ in ARCHES:
        out[arch] = next((c for c in d.rglob(arch) if (c / "d3d11.dll").exists()), None)
    if out.get("x64") is None: raise FileNotFoundError("no x64/d3d11.dll in the DXVK tarball")
    return out

def complete(p: Prefix) -> bool:
    """The pinned version is installed for every architecture the prefix has.
    A prefix set up before the 32-bit set was installed says so in its marker
    (no 'arches'), and gets it on the next pass."""
    m = marker(p) or {}
    if m.get("version") != DXVK["version"]: return False
    wanted = [arch for arch, sub in ARCHES if (p.drive_c / sub).is_dir()]
    return set(m.get("arches", [])) >= set(wanted)

def _swap_in(src: Path, dst: Path, keep_backup: bool):
    """Replace dst by src: a backup of Wine's own copy is kept once, and the
    file is never written in place (a running plugin has it mapped)."""
    backup = dst.with_name(dst.name + BACKUP_SUFFIX)
    if keep_backup and dst.exists() and not backup.exists(): shutil.copy2(dst, backup)
    tmp = dst.with_name(f".{dst.name}.new")
    shutil.copy(src, tmp); tmp.replace(dst)

def install(p: Prefix, reporter=None, force=False) -> dict:
    """Put DXVK's DLLs in the prefix, 64- and 32-bit, and tell Wine to use them,
    when the machine has a hardware Vulkan driver. Idempotent; returns what was done."""
    r = null_reporter(reporter)
    ok, detail = vulkan_ok()
    if not ok:
        r.step("Installing DXVK (Direct3D on Vulkan)"); r.skip(detail)
        # With DXVK in place and no card it takes, a plugin gets no Direct3D at all, and
        # Kontakt 8 crashes as its window opens (Intel HD 6000, 2026-12-31).
        if marker(p) and too_old(): uninstall(p, r)
        return {"installed": False, "reason": detail}
    if complete(p) and not force:
        return {"installed": True, "version": DXVK["version"], "reason": "already installed"}

    r.step(f"Installing DXVK {DXVK['version']} for plugin GUIs")
    src = _extract(r)
    copied, arches = [], []
    for arch, sub in ARCHES:
        d = p.drive_c / sub
        if src.get(arch) is None or (arch != "x64" and not d.is_dir()): continue   # no syswow64: no 32-bit side
        d.mkdir(parents=True, exist_ok=True)
        for dll in DLLS:
            f = src[arch] / f"{dll}.dll"
            if not f.exists(): continue
            _swap_in(f, d / f"{dll}.dll", keep_backup=True)
            if dll not in copied: copied.append(dll)
        arches.append(arch)
    # Prefix-wide: any plugin, now or later, gets the working renderer. A program
    # that misbehaves under DXVK can be excepted with an AppDefaults override.
    p.reg_import_values({r"HKCU\Software\Wine\DllOverrides": {d: ("REG_SZ", OVERRIDE) for d in copied}},
                        "vstenv-dxvk.reg")
    (p.drive_c / MARKER).write_text(json.dumps({"version": DXVK["version"], "dlls": copied, "arches": arches, "vulkan": detail}))
    r.ok(f"{len(copied)} DLLs ({', '.join(arches)}), Vulkan: {detail}")
    return {"installed": True, "version": DXVK["version"], "dlls": copied, "arches": arches, "vulkan": detail}

def uninstall(p: Prefix, reporter=None) -> bool:
    """Put Wine's own Direct3D DLLs back and drop the overrides."""
    r = null_reporter(reporter)
    m = marker(p)
    if not m: return False
    r.step("Removing DXVK (back to Wine's renderer)")
    for _, sub in ARCHES:
        d = p.drive_c / sub
        for dll in m.get("dlls", DLLS):
            backup = d / f"{dll}.dll{BACKUP_SUFFIX}"
            if backup.exists(): _swap_in(backup, d / f"{dll}.dll", keep_backup=False)
    p.reg_import_values({r"HKCU\Software\Wine\DllOverrides": {d: ("REG_SZ", "builtin") for d in m.get("dlls", DLLS)}},
                        "vstenv-dxvk-off.reg")
    (p.drive_c / MARKER).unlink(missing_ok=True)
    r.ok("Wine's builtin Direct3D restored")
    return True

def status(p: Prefix) -> dict:
    ok, detail = vulkan_ok()
    m = marker(p)
    return {"vulkan_ok": ok, "vulkan": detail,
            "installed": m is not None, "version": (m or {}).get("version"),
            "arches": (m or {}).get("arches", []), "complete": complete(p),
            "wanted": DXVK["version"]}
