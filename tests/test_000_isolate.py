"""First test module to load (by name): gives the whole run a home of its own.

The app's folders are fixed when vstenv.paths is first imported (~/.local/share/vstenv,
~/.config/vstenv, ~/.cache/vstenv), and other modules keep paths under the home folder
(~/.local/share/applications, ~/.vst3). A test that forgets to patch one of them wrote
into the real one: on 2026-12-12 a desktopfix test left a marker in the real settings
folder. With HOME and the XDG folders pointed at a temporary folder before anything of
vstenv is imported, a forgotten patch lands there instead.

Only for a whole run (`python3 -m unittest discover -s tests`): a single file run with
-p does not load this module, and its tests must still patch what they write.
A run split into parts names test_000_isolate first in every part.

Temporary files go into the same folder, and all of it is removed when the run ends:
many tests make a folder and leave it, and by 2026-12-27 that was thousands in /tmp.
"""
import atexit, os, shutil, sys, tempfile, unittest
from pathlib import Path

ISOLATED = None


def _remove(root, pid):
    if os.getpid() != pid: return       # a forked child ending must not take the folder from the run
    def writable(func, path, _exc):     # a test may leave a folder read-only
        try: os.chmod(os.path.dirname(path), 0o700); os.chmod(path, 0o700); func(path)
        except OSError: pass
    for _ in range(3):                  # a helper program still closing can write once more
        shutil.rmtree(root, onerror=writable)
        if not os.path.lexists(root): return


if not any(m == "vstenv" or m.startswith("vstenv.") for m in sys.modules):
    _real_home = Path.home()
    _root = Path(tempfile.mkdtemp(prefix="vstenv-tests-"))
    atexit.register(_remove, str(_root), os.getpid())     # registered first, so it runs last
    ISOLATED, _tmp = _root / "home", _root / "tmp"
    ISOLATED.mkdir(); _tmp.mkdir()
    os.environ["TMPDIR"] = tempfile.tempdir = str(_tmp)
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

    def test_the_run_leaves_nothing_behind(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            code = ("import test_000_isolate as t, tempfile, os\n"
                    "p = tempfile.mkdtemp(); os.mkdir(p + '/locked'); open(p + '/locked/f', 'w').close(); os.chmod(p + '/locked', 0o500)\n"
                    "if os.fork() == 0: raise SystemExit\n"
                    "os.wait(); assert os.path.isdir(p) and t.ISOLATED.is_dir()\n")
            r = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent, env={**os.environ, "TMPDIR": d},
                               capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stderr), (0, ""))
            self.assertEqual(os.listdir(d), [])


if __name__ == "__main__": unittest.main()
