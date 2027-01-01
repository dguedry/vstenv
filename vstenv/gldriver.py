"""The graphics driver a Flatpak app needs beside the computer's own.

With NVIDIA's driver, Flatpak programs draw through an extension that has to be
exactly the version of the running driver (org.freedesktop.Platform.GL.nvidia-595-112-13
for 595.112.13). The distribution updates the driver, Flatpak its extension, and in
between the sandbox has none. On #61 this app then closed at its start with an X error
(BadDrawable) until `flatpak update` was run.

So while it is missing the window is drawn without the graphics card, and Health says
what to do. Windows programs and plugins run outside the sandbox and are not affected.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

VERSION_FILE = Path("/proc/driver/nvidia/version")
GL_DIRS = "usr/lib/*/GL/nvidia-*"
SANDBOX = Path("/.flatpak-info")


def missing(version_file: Path = VERSION_FILE, root: Path = Path("/"), sandbox: Path = SANDBOX) -> str:
    """The running NVIDIA driver's version when this sandbox has no matching driver, else ""."""
    if not sandbox.exists(): return ""
    try: m = re.search(r"Kernel Module(?: for \S+)?\s+(\d[\d.]+)", version_file.read_text())
    except OSError: return ""
    if not m: return ""
    want = "nvidia-" + m.group(1).replace(".", "-")
    return "" if any(d.name == want for d in root.glob(GL_DIRS)) else m.group(1)


def prepare(env=os.environ) -> None:
    """Before GTK starts: draw in software when the driver is missing. A renderer the
    person chose stays."""
    if missing(): env.setdefault("GSK_RENDERER", "cairo")
