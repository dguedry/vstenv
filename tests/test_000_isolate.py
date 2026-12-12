"""First test module to load (by name): gives the whole run a home of its own.

The app's folders are fixed when vstenv.paths is first imported (~/.local/share/vstenv,
~/.config/vstenv, ~/.cache/vstenv), and other modules keep paths under the home folder
(~/.local/share/applications, ~/.vst3). A test that forgets to patch one of them wrote
into the real one: on 2026-12-12 a desktopfix test left a marker in the real settings
folder. With HOME and the XDG folders pointed at a temporary folder before anything of
vstenv is imported, a forgotten patch lands there instead.

Only for a whole run (`python3 -m unittest discover -s tests`): a single file run with
-p does not load this module, and its tests must still patch what they write.
"""
import os, sys, tempfile, unittest
from pathlib import Path

ISOLATED = None
if not any(m == "vstenv" or m.startswith("vstenv.") for m in sys.modules):
    _real_home = Path.home()
    ISOLATED = Path(tempfile.mkdtemp(prefix="vstenv-tests-home-"))
    os.environ.setdefault("XAUTHORITY", str(_real_home / ".Xauthority"))     # tests that ask the real display still can
    os.environ["HOME"] = str(ISOLATED)
    for var, sub in (("XDG_DATA_HOME", ".local/share"), ("XDG_CONFIG_HOME", ".config"), ("XDG_CACHE_HOME", ".cache")):
        os.environ[var] = str(ISOLATED / sub)


class IsolationTest(unittest.TestCase):
    def test_the_apps_folders_are_not_the_real_ones(self):
        if ISOLATED is None: self.skipTest("vstenv was imported before this module: not a whole run")
        from vstenv import paths
        for d in (paths.DATA, paths.CONFIG, paths.CACHE):
            self.assertTrue(str(d).startswith(str(ISOLATED)), d)
        self.assertEqual(Path.home(), ISOLATED)


if __name__ == "__main__": unittest.main()
