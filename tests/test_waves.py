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
    def setUp(self):
        self.v = vendors.get("waves")
        m = mock.patch("vstenv.gecko.install"); self.gecko = m.start(); self.addCleanup(m.stop)     # never download here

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

    def _scan_left_out(self, p, text, licence_newer=False):
        import os
        self.v.prepare(p)
        d = next(p.user_dir.rglob("rejected_plugins")); (d / "rejected_plugins.txt").write_text(text)
        lic = p.drive_c / "ProgramData/Waves Audio/Licenses"; lic.mkdir(parents=True, exist_ok=True)
        f = lic / "x.wle"; f.write_text("x"); t = (d / "rejected_plugins.txt").stat().st_mtime + (60 if licence_newer else -60)
        os.utime(f, (t, t))

    def test_a_plugin_without_a_licence_is_named_until_licences_change(self):
        line = "L2.bundle was rejected due to [No licenese found]\r\nC1.bundle was rejected due to [Bad version]\r\n"
        with tempfile.TemporaryDirectory() as tmp, mock.patch("vstenv.programs.installed", return_value=[CENTRAL]):
            p = self._prefix(tmp); (p.drive_c / "users/me").mkdir(parents=True)
            (p.drive_c / "Program Files (x86)/Waves/Plug-Ins V11/L2.bundle").mkdir(parents=True)
            self.assertEqual([c.ok for c in self.v.checks(p)], [True, False])       # Central; its preset browser's engine
            self._scan_left_out(p, line)
            self.assertEqual(self.v.unlicensed(p), ["L2"])
            self.assertIs(self.v.products(p)[0].licensed, False)
            c = self.v.checks(p)[-1]; self.assertFalse(c.ok); self.assertIn("L2", c.detail)
            self._scan_left_out(p, line, licence_newer=True)
            self.assertEqual(self.v.unlicensed(p), [])
            self.assertIsNone(self.v.products(p)[0].licensed)

    def test_the_web_engine_comes_with_central_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._prefix(tmp); (p.drive_c / "users/me").mkdir(parents=True)
            with mock.patch("vstenv.programs.installed", return_value=[]): self.v.prepare(p)
            self.gecko.assert_not_called()
            with mock.patch("vstenv.programs.installed", return_value=[CENTRAL]): self.v.after_install(p)
            self.gecko.assert_called_once()

    def test_a_signed_in_computer_without_activations_is_named_at_once(self):
        """L2, 2026-12-15: installed but never activated, and only a DAW scan could tell."""
        with tempfile.TemporaryDirectory() as tmp:
            p = self._prefix(tmp); (p.drive_c / "Program Files (x86)/Waves/Plug-Ins V11/L2.bundle").mkdir(parents=True)
            self.assertIsNone(self.v.closing_note(p))                       # nobody signed in: nothing known
            lic = p.drive_c / "ProgramData/Waves Audio/Licenses"; lic.mkdir(parents=True)
            (lic / "LastAcceptableMACAddress.txt").write_text("A8A159000001")
            f = lic / "user_A8A159000001.wle"; f.write_text("<LicenseFile>\r\n<Licenses>\r\n</Licenses>\r\n</LicenseFile>")
            (lic / "user_020000000001.wle").write_text("<Licenses><License>x</License></Licenses>")    # another computer's
            self.assertEqual(self.v.unlicensed(p), ["L2"])
            head, text = self.v.closing_note(p); self.assertIn("L2", head); self.assertIn("Licenses page", text)
            f.write_text("<Licenses>\r\n<License>x</License>\r\n</Licenses>")
            self.assertEqual(self.v.unlicensed(p), []); self.assertIsNone(self.v.closing_note(p))

    def test_everything_of_waves_sees_the_same_network_cards(self):
        """Central, its sign-in link and the plugins: one left out would pick another computer id."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch("vstenv.programs.installed", return_value=[CENTRAL]):
            p = self._prefix(tmp); (Path(tmp) / "wine/bin").mkdir(parents=True); (Path(tmp) / "wine/bin/wine").touch()
            self.assertEqual(self.v.launch_env(p, CENTRAL), {"WINE_PHYSICAL_ADAPTERS": "1"})
            (s,) = self.v.url_schemes(p)
            self.assertEqual((s.scheme, s.argv(p)[:2]), ("waves-central", ["env", "WINE_PHYSICAL_ADAPTERS=1"]))
            ((pat, val),) = self.v.plugin_host_env(p)
            self.assertIn(pat, "/x/Common Files/VST3/WaveShell1-VST3 11.0_x64.vst3"); self.assertEqual(val, "WINE_PHYSICAL_ADAPTERS=1")


if __name__ == "__main__":
    unittest.main()
