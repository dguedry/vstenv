"""D16 Group: its plugins need real file dates to stay activated.

A D16 plugin saves its key in AppData\\Roaming\\D16 Group\\<product> and looks at the dates
of that folder and the key. Wine on Linux reports a folder's last change as its creation
date, so saving the key made the folder look newer than the key and the plugin asked to be
activated again at every start (#53). WINE_FILE_BIRTH_TIME makes Wine report the real
creation date (patches/wine: ntdll-zzz-unix-file-birth-time).
"""
from __future__ import annotations

import re

from .. import Vendor

BIRTH_TIME = "WINE_FILE_BIRTH_TIME=1"
PLUGIN = "/D16 Group/"


class D16(Vendor):
    id = "d16"
    name = "D16 Group"
    publisher = re.compile(r"^d16\b", re.I)

    def launch_env(self, p, prog): return dict([BIRTH_TIME.split("=")])
    def plugin_host_env(self, p): return [(PLUGIN, BIRTH_TIME)]


VENDOR = D16()
