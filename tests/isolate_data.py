"""Keep a test's made-up launches and answers out of the real data folder.

Every program launch goes through launchwait.watch_and_resync, which records
whether a window appeared (compat.record_launch, for the report of which apps
work). A test module that launches programs calls this from setUpModule:

    from isolate_data import setUpModule, tearDownModule
"""
import tempfile
from pathlib import Path
from unittest import mock

from vstenv import compat

_done = False


def setUpModule():
    """Once per test run, and never undone: a launch's watcher thread can finish
    after its test module is over, and must still write into the temporary folder."""
    global _done
    if _done: return
    tmp = Path(tempfile.mkdtemp())
    for name in ("LAUNCHES", "VOTES", "ASKED", "SENT", "CACHE"):
        mock.patch.object(compat, name, tmp / getattr(compat, name).name).start()
    _done = True


def tearDownModule():
    pass
