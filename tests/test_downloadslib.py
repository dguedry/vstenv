"""Sample libraries kept in (or lost from) the Downloads folder."""
import sqlite3, tempfile, unittest
from pathlib import Path
from unittest import mock

from vstenv import downloadslib


class FakePrefix:
    def __init__(self, root: Path, downloads: Path):
        self.drive_c = root / "drive_c"
        self.user_dir = self.drive_c / "users" / "me"
        self.user_dir.mkdir(parents=True)
        (self.user_dir / "Downloads").symlink_to(downloads)
    def to_host(self, win):
        return self.drive_c / win.replace("\\", "/")[3:]


class DownloadsLibTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); t = Path(self.tmp.name)
        self.home = t / "home"; self.dl = self.home / "Downloads"; self.dl.mkdir(parents=True)
        self.patches = [mock.patch.object(Path, "home", return_value=self.home),
                        mock.patch("vstenv.vendors.all", return_value=[])]
        for x in self.patches: x.start()
        self.root = t
        self.p = FakePrefix(t / "prefix", self.dl)
    def tearDown(self):
        for x in self.patches: x.stop()
        self.tmp.cleanup()

    def _sine_db(self, rows):
        db = downloadslib.sine_db(self.p); db.parent.mkdir(parents=True)
        c = sqlite3.connect(db)
        c.execute("create table t_instrument (instrument_key integer, title text)")
        c.execute("create table t_micPosition (micposition_instrument integer, filePath text)")
        for i, (title, path) in enumerate(rows, 1):
            c.execute("insert into t_instrument values (?, ?)", (i, title))
            c.execute("insert into t_micPosition values (?, ?)", (i, path))
        c.commit(); c.close()

    def test_installers_alone_in_downloads_are_fine(self):
        (self.dl / "setup.zip").write_bytes(b"x")
        self.assertTrue(downloadslib.check(self.p).ok)

    def test_a_library_in_downloads_is_reported_by_its_top_folder(self):
        (self.dl / "BerlinFreeOrchestra_Violins" / "mix" / "Violins - MIX.otmeta").mkdir(parents=True)
        (self.dl / "Kontakt Lib" / "Samples").mkdir(parents=True)
        (self.dl / "Kontakt Lib" / "Kontakt Lib.nicnt").write_bytes(b"x")
        st = downloadslib.status(self.p)
        self.assertEqual(sorted((v, x.name) for v, x in st["present"]),
                         [("Native Instruments", "Kontakt Lib"), ("Orchestral Tools", "BerlinFreeOrchestra_Violins")])
        ck = downloadslib.check(self.p)
        self.assertFalse(ck.ok); self.assertIn("BerlinFreeOrchestra_Violins (Orchestral Tools)", ck.detail)

    def test_sine_instruments_registered_in_downloads_and_deleted_are_missing(self):
        (self.dl / "Kept_1" / "mix" / "Kept.otmeta").mkdir(parents=True)
        self._sine_db([
            ("Violins a8", r"C:\users\me\Downloads\Gone_1\mix\Violins - MIX.otmeta\Violins - MIX.otmf"),
            ("Celli a5", r"C:\users\me\Downloads\Gone_2\mix\Celli - MIX.otmeta\Celli - MIX.otmf"),
            ("Kept", r"C:\users\me\Downloads\Kept_1\mix\Kept.otmeta\Kept.otmf"),
            ("Elsewhere", r"C:\Libraries\Other\mix\x.otmeta\x.otmf"),
        ])
        self.assertEqual(downloadslib.status(self.p)["missing"], [("Orchestral Tools", "SINE Player instruments", 2)])
        ck = downloadslib.check(self.p)
        self.assertFalse(ck.ok); self.assertIn("2 SINE Player instruments", ck.detail); self.assertIn("Kept_1", ck.detail)

    def test_downloads_that_is_the_home_folder_is_not_scanned(self):
        p = FakePrefix(self.root / "prefix2", self.home)
        (self.home / "lib.nicnt").write_bytes(b"x")
        with mock.patch.object(Path, "home", return_value=self.home):
            # ~/Downloads exists here, so only the prefix's link (to home) must be dropped
            self.assertNotIn(self.home.resolve(), downloadslib.downloads_dirs(p))

if __name__ == "__main__":
    unittest.main()
