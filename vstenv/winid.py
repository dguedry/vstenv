"""This prefix's own Windows install date (FirstInstallDateTime).

XLN Audio's "legacy computer code" is a hash of registry values alone: the
FirstInstallDateTime, ProductId, DigitalProductId, InstallDate and ProductName
of the Windows install. Wine writes every one of them from wine.inf, the same in
every prefix, so every VST Environment user had the same code (1ad9f92b1099)
and XLN's server refused all but the first computer to register it (HTTP 422
on updateUserComputer). Measured with the XLN Online Installer 5.2.1 in a
scratch prefix: the code followed FirstInstallDateTime and ProductName, and
not the host name, machine-id, MachineGuid, volume serial or disk serials.

FirstInstallDateTime is the value to change: nothing else we know of reads it,
and Windows 10 itself no longer sets it. Each prefix gets one derived from its
MachineGuid, so a copy to another computer (transfer.py keeps the MachineGuid)
keeps it. A prefix where XLN has already stored an activation keeps the shared
value until the person asks (Health): changing it then means authorizing again.
"""
from __future__ import annotations

import hashlib
import re

from .wine import Prefix

KEY = r"Software\Microsoft\Windows\CurrentVersion"
KEYS = (KEY, r"Software\Wow6432Node\Microsoft\Windows\CurrentVersion")
NAME = "FirstInstallDateTime"
WINE_DEFAULT = bytes.fromhex("21817c23")      # wine.inf, in every Wine prefix
CHECK = "this setup has its own Windows install date (XLN Audio sign-in)"

def _read(p: Prefix, name: str) -> str:
    try: return (p.path / name).read_text(errors="replace")
    except OSError: return ""

def _section(text: str, key: str) -> str:
    """The body of [key] in a Wine .reg file ('' if absent)."""
    head = "[" + key.replace("\\", "\\\\") + "]"
    i = text.lower().find(head.lower())
    if i < 0: return ""
    j = text.find("\n[", i + 1)
    return text[i:j if j >= 0 else len(text)]

def current(p: Prefix) -> bytes | None:
    """FirstInstallDateTime of the 64-bit view, None if unset or unreadable."""
    body = _section(_read(p, "system.reg"), KEY)
    m = re.search(r'^"FirstInstallDateTime"=hex:([0-9a-fA-F,]+)', body, re.M)
    if not m: return None
    try: return bytes(int(b, 16) for b in m.group(1).split(",") if b)
    except ValueError: return None

def shared(p: Prefix) -> bool:
    """True while the prefix still has Wine's value, the same as everyone's."""
    return current(p) == WINE_DEFAULT

def machine_guid(p: Prefix) -> str:
    from .programs import reg_sections
    secs = {k.lower(): v for k, v in reg_sections(_read(p, "system.reg")).items()}
    return secs.get(r"software\microsoft\cryptography", {}).get("MachineGuid", "")

def own_value(seed: str) -> bytes:
    """A FirstInstallDateTime as Windows writes it (DOS date in the high word, DOS
    time in the low, little-endian), between 2016 and 2025, picked by `seed`."""
    h = hashlib.sha256(("vstenv-first-install:" + seed).encode()).digest()
    year = 2016 + h[0] % 10; month = 1 + h[1] % 12; day = 1 + h[2] % 28
    hour = h[3] % 24; minute = h[4] % 60; sec2 = h[5] % 30
    date = ((year - 1980) << 9) | (month << 5) | day
    time_ = (hour << 11) | (minute << 5) | sec2
    v = (date << 16) | time_
    if v.to_bytes(4, "little") == WINE_DEFAULT: v ^= 1      # never Wine's own
    return v.to_bytes(4, "little")

def xln_activated(p: Prefix) -> bool:
    """XLN has stored something for this user (it keeps its activation under
    HKCU\\Software\\XLN Audio; an installed but never authorized copy stores nothing)."""
    return bool(re.search(r"^\[Software\\\\XLN Audio", _read(p, "user.reg"), re.M | re.I))

def set_own(p: Prefix, seed: str | None = None) -> int:
    """Write this prefix's own value in both registry views; regedit's exit code."""
    v = own_value(seed or machine_guid(p) or str(p.path))
    data = ",".join(f"{b:02x}" for b in v)
    reg = ["Windows Registry Editor Version 5.00", ""]
    for k in KEYS: reg += [f"[HKEY_LOCAL_MACHINE\\{k}]", f'"{NAME}"=hex:{data}', ""]
    return p.reg_import("\r\n".join(reg), "vstenv-first-install.reg")

def ensure(p: Prefix, reporter=None) -> bool:
    """prepare(): give the prefix its own value unless XLN already uses the shared one.
    True when it was changed."""
    from .progress import null_reporter
    r = null_reporter(reporter)
    if not p.exists or not shared(p): return False
    r.step("Windows install date of this setup")
    if xln_activated(p):
        r.skip("kept: XLN Audio is already authorized with it (Health can change it)"); return False
    rc = set_own(p)
    if rc != 0: r.fail(f"regedit exit {rc}"); return False
    r.ok("its own"); return True

def status(p: Prefix) -> tuple[bool, str, str]:
    """(ok, detail, fix) for the Health check."""
    if not shared(p): return True, "", ""
    if xln_activated(p):
        return (False, "Every VST Environment setup had the same Windows install date, so XLN Audio sees them all as one "
                "computer and can refuse to authorize this one. Give this setup its own; then authorize XLN again.",
                "vstenv winid new")
    return True, "set the next time VST Environment prepares the setup", ""
