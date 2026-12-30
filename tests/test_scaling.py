import os, subprocess, tempfile, unittest
from pathlib import Path
from unittest import mock
from vstenv import scaling, yabridge

class FakePrefix:
    def __init__(self, d, dpi=None, rc=0):
        self.path = Path(d); self.drive_c = self.path / "drive_c"; self.drive_c.mkdir(); self.calls = []; self.rc = rc
        (self.path / "user.reg").write_text("[Control Panel\\\\Colors] 1\n\"Menu\"=\"1 2 3\"\n\n[Control Panel\\\\Desktop] 1\n#time=1\n" + (f'"LogPixels"=dword:{dpi:08x}\n' if dpi else "")
                                             + '\n[Software\\\\Wine\\\\Fonts] 1\n"LogPixels"=dword:00000060\n')
    def run(self, args, **kw):
        self.calls.append(args); return mock.Mock(returncode=self.rc)

class ScalingTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.xrdb = mock.Mock(returncode=0, stdout="Xft.dpi:\t192\nXft.antialias:\t1\n")
        m = mock.patch.object(scaling.host, "desktop_tool", side_effect=lambda *a, **k: self.xrdb); m.start(); self.addCleanup(m.stop)

    def test_steps(self):
        for dpi, want in ((96, 96), (72, 96), (105, 96), (120, 120), (144, 144), (163, 168), (192, 192), (288, 288), (900, 384)):
            self.assertEqual(scaling.snap(dpi), want, dpi)

    def test_follows_the_desktop_once(self):
        p = FakePrefix(self.d, 96)
        self.assertTrue(scaling.apply(p)); self.assertIn("192", p.calls[0])
        self.assertFalse(scaling.apply(p)); self.assertEqual(len(p.calls), 1)      # user.reg still says 96: Wine writes it late
        self.xrdb.stdout = "Xft.dpi:\t96\n"
        self.assertTrue(scaling.apply(p)); self.assertIn("96", p.calls[1])         # an ordinary monitor since

    def test_ordinary_screen_costs_no_wine_run(self):
        self.xrdb.stdout = "Xft.dpi:\t96\n"; p = FakePrefix(self.d, 96)
        self.assertFalse(scaling.apply(p)); self.assertEqual(p.calls, []); self.assertEqual(scaling.state(p), ("auto", 96))

    def test_desktop_that_does_not_say(self):
        p = FakePrefix(self.d, 96); scaling.apply(p)
        for x in (None, mock.Mock(returncode=1, stdout=""), mock.Mock(returncode=0, stdout="Xft.antialias: 1\n")):
            self.xrdb = x; self.assertFalse(scaling.apply(p))
        self.assertEqual(scaling.state(p), ("auto", 192))

    def test_a_size_set_with_winecfg_stays(self):
        p = FakePrefix(self.d, 144)
        self.assertFalse(scaling.apply(p)); self.assertEqual(scaling.state(p), ("150", 144)); self.assertEqual(p.calls, [])

    def test_a_size_that_is_the_desktops_is_automatic(self):
        p = FakePrefix(self.d, 192)
        self.assertFalse(scaling.apply(p)); self.assertEqual(scaling.state(p), ("auto", 192)); self.assertEqual(p.calls, [])

    def test_the_other_logpixels_does_not_count(self):
        (self.d / "user.reg").write_text("") ; p = FakePrefix(self.d); (self.d / "user.reg").write_text('[Software\\\\Wine\\\\Fonts] 1\n"LogPixels"=dword:00000078\n')
        self.assertEqual(scaling._registry_dpi(p), 96)

    def test_choice_and_back(self):
        p = FakePrefix(self.d, 96); scaling.apply(p)
        self.assertTrue(scaling.apply(p, choice="125")); self.assertFalse(scaling.apply(p))
        self.assertEqual(scaling.state(p), ("125", 120))
        self.assertTrue(scaling.apply(p, choice="auto")); self.assertEqual(scaling.state(p), ("auto", 192))

    def test_a_failed_write_is_tried_again(self):
        p = FakePrefix(self.d, 96, rc=1)
        self.assertFalse(scaling.apply(p)); p.rc = 0; self.assertTrue(scaling.apply(p))

    def test_squash_gets_one_scale_only(self):
        p = FakePrefix(self.d); v = self.d / "VST3"; (v / "Squash.vst3").mkdir(parents=True)
        with mock.patch.object(yabridge, "plugin_dirs", return_value=[v]), mock.patch("vstenv.recipes.plugin_force_dnd", return_value=["Squash.vst3", "B.vst3"]):
            self.assertEqual(scaling.scales_twice(p), ["Squash.vst3"])
            from vstenv import recipes
            self.assertEqual(recipes.plugin_yabridge_options(p), {"Squash.vst3": {"editor_force_dnd": True, "editor_disable_host_scaling": True}, "B.vst3": {"editor_force_dnd": True}})

class ScriptTest(unittest.TestCase):
    """scaling.sh, with a stand-in xrdb and wine."""
    def setUp(self):
        self.d = Path(tempfile.mkdtemp()); (self.d / "bin").mkdir(); (self.d / "pfx/drive_c").mkdir(parents=True)
        self.state = self.d / "pfx/drive_c" / scaling.STATE; self.log = self.d / "log"
        self.tool("xrdb", 'printf "Xft.dpi:\\t%s\\n" "$DPI"'); self.tool("wine", f'echo "$@" >> "{self.log}"; exit "${{RC:-0}}"')
        self.sh = self.d / "scaling.sh"; self.sh.write_text(scaling.script_text())
    def tool(self, name, body):
        f = self.d / "bin" / name; f.write_text("#!/bin/sh\n" + body + "\n"); f.chmod(0o755)
    def go(self, dpi, rc=0):
        env = {"PATH": f"{self.d}/bin:{os.environ['PATH']}", "WINEPREFIX": str(self.d / "pfx"), "WINELOADER": str(self.d / "bin/wine"), "DPI": str(dpi), "RC": str(rc)}
        cp = subprocess.run(["sh", str(self.sh)], env=env, capture_output=True, text=True); self.assertEqual((cp.returncode, cp.stderr), (0, "")); return cp.stdout
    def wrote(self): return self.log.read_text().splitlines() if self.log.exists() else []

    def test_same_steps_as_python(self):
        for dpi in (72, 96, 109, 110, 120, 140, 144, 163, 192, 240, 288, 900):
            self.state.write_text("auto 1\n"); self.go(dpi)
            self.assertEqual(self.state.read_text().split(), ["auto", str(scaling.snap(dpi))], dpi)
    def test_only_when_different(self):
        self.state.write_text("auto 192\n"); self.assertEqual(self.go(192), ""); self.assertEqual(self.wrote(), [])
        self.assertIn("100%", self.go(96)); self.assertEqual(len(self.wrote()), 1)
    def test_leaves_a_choice_alone(self):
        self.state.write_text("150 144\n"); self.go(192); self.assertEqual(self.wrote(), []); self.assertEqual(self.state.read_text(), "150 144\n")
    def test_no_state_or_no_answer(self):
        self.go(192); self.assertFalse(self.state.exists())
        self.state.write_text("auto 192\n"); self.go(""); self.assertEqual(self.wrote(), [])
    def test_failed_write_is_not_recorded(self):
        self.state.write_text("auto 96\n"); self.go(192, rc=1); self.assertEqual(self.state.read_text(), "auto 96\n")

class LauncherTest(unittest.TestCase):
    def test_block_is_added_once_and_is_valid_sh(self):
        f = Path(tempfile.mkdtemp()) / "yabridge-host.exe"
        f.write_text("#!/bin/sh\n" + yabridge._UPSTREAM_LOADER + yabridge._UPSTREAM_EXEC); f.chmod(0o755)
        self.assertEqual(yabridge.patch_host_launcher(f), "patched"); self.assertEqual(yabridge.patch_host_launcher(f), "already")
        t = f.read_text(); self.assertEqual(t.count(yabridge.LAUNCHER_SCALE_MARK), 1)
        self.assertLess(t.index(yabridge.LAUNCHER_DISPLAY_MARK), t.index(yabridge.LAUNCHER_SCALE_MARK))
        self.assertEqual(subprocess.run(["sh", "-n", str(f)]).returncode, 0)

if __name__ == "__main__": unittest.main()
