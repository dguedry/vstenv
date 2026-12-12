"""Windows shortcuts stay in the prefix instead of on the Linux desktop."""
import tempfile, unittest
from unittest import mock
from pathlib import Path

from vstenv import desktoplinks


class FakePrefix:
    def __init__(self, root: Path):
        self.user_dir = root / "drive_c" / "users" / "me"
        self.user_dir.mkdir(parents=True)


class DesktopLinksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); t = Path(self.tmp.name)
        self.desktop = t / "home" / "Desktop"; self.desktop.mkdir(parents=True)
        self.p = FakePrefix(t / "prefix")
        (self.p.user_dir / "Desktop").symlink_to(self.desktop)
    def tearDown(self): self.tmp.cleanup()

    def test_linked_desktop_becomes_a_folder_and_only_shortcuts_move(self):
        (self.desktop / "Native Access.lnk").write_bytes(b"L")
        (self.desktop / "notes.txt").write_text("mine")
        (self.desktop / "steam.desktop").write_text("[Desktop Entry]")
        (self.desktop / "Lutris Game.lnk").write_bytes(b"L")       # another Wine setup's shortcut: not ours
        with mock.patch.object(desktoplinks, "_ours", lambda p, lnk: lnk.name == "Native Access.lnk"):
            self.assertEqual(desktoplinks.apply(self.p), 1)
        self.assertTrue((self.desktop / "Lutris Game.lnk").exists()); (self.desktop / "Lutris Game.lnk").unlink()
        d = self.p.user_dir / "Desktop"
        self.assertFalse(d.is_symlink()); self.assertTrue(d.is_dir())
        self.assertTrue((d / "Native Access.lnk").exists())
        self.assertTrue((d / desktoplinks.KEEP).exists())        # never empty: Wine would put its link back
        self.assertEqual(sorted(x.name for x in self.desktop.iterdir()), ["notes.txt", "steam.desktop"])

    def test_running_again_changes_nothing(self):
        desktoplinks.apply(self.p)
        (self.desktop / "Later.lnk").write_bytes(b"L")         # not Wine's any more: left alone
        self.assertEqual(desktoplinks.apply(self.p), 0)
        self.assertTrue((self.desktop / "Later.lnk").exists())

    def test_status_lists_the_shortcuts_on_a_linked_desktop(self):
        (self.desktop / "A.lnk").write_bytes(b"L"); (self.desktop / "b.txt").write_text("x")
        st = desktoplinks.status(self.p)
        self.assertTrue(st["linked"]); self.assertEqual(st["shortcuts"], [self.desktop / "A.lnk"])

if __name__ == "__main__":
    unittest.main()


class OursTest(unittest.TestCase):
    def test_a_shortcut_that_cannot_be_read_or_points_elsewhere_is_not_ours(self):
        p = mock.Mock(); p.to_host.return_value = Path("/nonexistent/x.exe")
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "a.lnk"; f.write_bytes(b"L")
            self.assertFalse(desktoplinks._ours(p, f))
            with mock.patch("vstenv.programs.parse_lnk", return_value={"target": "C:\\x.exe"}):
                self.assertFalse(desktoplinks._ours(p, f))
                p.to_host.return_value = f
                self.assertTrue(desktoplinks._ours(p, f))
