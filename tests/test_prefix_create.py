"""Prefix.create: a creation that was cut off is finished, not taken for a made prefix."""
import tempfile, unittest
from pathlib import Path
from unittest import mock

from vstenv import wine


class CreateTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); root = Path(self.t.name)
        self.p = wine.Prefix(root / "prefix", wine.WineBuild(root / "wine"))
        self.runs = []

    def tearDown(self): self.t.cleanup()

    def fake_run(self, args, **kw):
        self.runs.append(args[0])
        if args[0] == "wineboot":
            for f in wine.Prefix.MADE_BY_WINEBOOT:
                path = self.p.drive_c / "windows" / f; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(b"x")

    def create(self):
        with mock.patch.object(self.p, "run", side_effect=self.fake_run), mock.patch.object(self.p, "wait_idle"):
            self.p.create()

    def test_new_prefix(self):
        self.create()
        self.assertEqual(self.runs, ["wineboot", "winecfg"]); self.assertTrue(self.p.complete)

    def test_cut_off_creation_is_finished(self):
        (self.p.drive_c / "windows/system32").mkdir(parents=True)          # what a killed wineboot leaves
        (self.p.drive_c / "windows/system32/vcruntime140.dll").write_bytes(b"x")   # and what later steps put in
        (self.p.path / ".update-timestamp").write_text("1766400000\n")      # it would make wineboot -u skip
        self.assertTrue(self.p.exists); self.assertFalse(self.p.complete)
        self.create()
        self.assertEqual(self.runs, ["wineboot", "winecfg"]); self.assertTrue(self.p.complete)
        self.assertFalse((self.p.path / ".update-timestamp").exists())

    def test_made_prefix_is_left_alone(self):
        self.fake_run(["wineboot"]); self.runs.clear()
        self.create()
        self.assertEqual(self.runs, [])


if __name__ == "__main__":
    unittest.main()
