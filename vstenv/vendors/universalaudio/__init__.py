"""Universal Audio: what UA Connect and its native plugins need to stay online.

UA Connect installs like any program, so this module has no manager of its own.

Its iLok steps (linking the account, and checking plugins before a download) load a
component that ends networking (WSACleanup) once more often than it starts it. That takes
the reference of the program around it: under Wine every connection of UA Connect is closed
and none can be opened again, so each iLok request ends in "Unknown Error" until it is
restarted, when the next iLok step does the same (seen 2026-12-16, UA Connect 1.11.2).
WINE_KEEP_WINSOCK makes Wine keep the last reference (patches/wine: ws2_32-keep-last-startup).
The plugins sign in to the same account, so their hosts get it too; not seen failing there.
"""
from __future__ import annotations

import re

from .. import Vendor

KEEP_WINSOCK = "WINE_KEEP_WINSOCK=1"
PLUGIN = "/uaudio_"


class UniversalAudio(Vendor):
    id = "universalaudio"
    name = "Universal Audio"
    publisher = re.compile(r"^universal audio", re.I)

    def launch_env(self, p, prog): return dict([KEEP_WINSOCK.split("=")])
    def plugin_host_env(self, p): return [(PLUGIN, KEEP_WINSOCK)]


VENDOR = UniversalAudio()
