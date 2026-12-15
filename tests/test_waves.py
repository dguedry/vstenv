"""Waves: Central is recognised, installed and started like the other store apps,
and its plugins are listed from the bundles behind the WaveShell."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vstenv import programs, vendors
from vstenv.wine import Prefix, WineBuild

CENTRAL = programs.Program(name="Waves Central", version="17.1.8", publisher="Waves Audio Ltd",
                           exe=r"C:\Program Files\Waves Central\Waves Central.exe",
                           install_dir=r"C:\Program Files\Waves Central")


class WavesTest(unittest.TestCase):
    def setUp(self): self.v = vendors.get("waves")

    def _prefix(self, tmp):
        p = Prefix(Path(tmp) / "prefix", WineBuild(Path(tmp) / "wine")); p.drive_c.mkdir(parents=True)
        return p

    def test_only_waves_claims_its_installer(self):
        for n in ("Install_Waves_Central.exe", "Install_Waves_Central (1).exe", "Waves Central Setup.exe"):
            self.assertEqual([x.id for x in vendors.all() if x.accepts_manager_installer(Path(n))], ["waves"], n)

    def test_does_not_claim_other_installers(self):
        for n in ("Shockwaves Setup.exe", "Native-Access-2.exe", "Waves.zip", "Softube Central Setup.exe"):
            self.assertFalse(self.v.accepts_manager_installer(Path(n)), n)

    def test_publisher_is_the_company_only(self):
        self.assertTrue(self.v.publisher.search("Waves Audio Ltd"))
        for n in ("Soundwaves", "Waves Factory", "Wavesfactory"):
            self.assertIsNone(self.v.publisher.search(n), n)

    def test_central_is_the_manager_and_keeps_a_menu_entry(self):
        self.assertTrue(self.v.is_manager_program(CENTRAL))
        self.assertIs(vendors.for_program(CENTRAL), self.v)
        self.assertFalse(vendors.run_through_app(CENTRAL))

    def test_launch_starts_central_or_says_where_to_get_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._prefix(tmp)
            with mock.patch("vstenv.programs.installed", return_value=[CENTRAL]), \
                 mock.patch("vstenv.programs.run", return_value="proc") as run:
                self.assertEqual(self.v.launch_manager(p), "proc")
                self.assertIs(run.call_args.args[1], CENTRAL)
                self.assertEqual(self.v.manager_version(p), "17.1.8")
            with mock.patch("vstenv.programs.installed", return_value=[]):
                with self.assertRaisesRegex(RuntimeError, "waves.com"): self.v.launch_manager(p)

    def test_products_are_the_newest_bundles(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._prefix(tmp)
            self.assertEqual(self.v.products(p), [])
            root = p.drive_c / "Program Files (x86)/Waves"
            for d in ("Plug-Ins V9/CLA-76.bundle", "Plug-Ins V16/CLA-76.bundle", "Plug-Ins V16/L2.bundle", "Data/x.bundle"):
                (root / d).mkdir(parents=True)
            self.assertEqual([(x.name, x.version) for x in self.v.products(p)], [("CLA-76", "V16"), ("L2", "V16")])


if __name__ == "__main__":
    unittest.main()
