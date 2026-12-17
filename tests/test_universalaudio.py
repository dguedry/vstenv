"""UA Connect loses its connections at its iLok step unless Wine keeps Winsock started:
however it is started, it needs the variable."""
import tempfile, types, unittest
from pathlib import Path
from unittest import mock

from vstenv import urlschemes, vendors, winefixes
from vstenv.programs import Program

EXE = "C:\\Program Files\\UA Connect\\UA Connect.exe"
UAC = Program(name="UA Connect 1.11.2", publisher="Universal Audio, Inc.", exe=EXE)


class UniversalAudioTest(unittest.TestCase):
    def setUp(self): self.v = vendors.get("universalaudio")

    def test_ua_connect_is_started_with_it(self):
        self.assertIs(vendors.for_program(UAC), self.v)
        self.assertEqual(self.v.launch_env(None, UAC), {"WINE_KEEP_WINSOCK": "1"})
        self.assertIsNone(self.v.manager_name)

    def test_only_its_own_plugins(self):
        ((pat, val),) = self.v.plugin_host_env(None)
        self.assertEqual(val, "WINE_KEEP_WINSOCK=1")
        self.assertIn(pat, "/x/Common Files/VST3/uaudio_verve_essentials.vst3")
        self.assertNotIn(pat, "/x/Common Files/VST3/Ozone 9.vst3")

    def test_the_patched_dll_is_built_and_described(self):
        root = Path(__file__).parent.parent
        self.assertIn(" ws2_32.dll", (root / "scripts/build-wine-fixes.sh").read_text())
        self.assertIn("ws2_32.dll", winefixes.FIXES)
        self.assertTrue(list((root / "patches/wine").glob("ws2_32-keep-last-startup-*.patch")))

    def test_its_link_starts_it_with_it_and_other_links_stay_plain(self):
        with tempfile.TemporaryDirectory() as tmp:
            for d in ("UA Connect/UA Connect.exe", "Other/Other.exe"):
                f = Path(tmp) / "drive_c/Program Files" / d; f.parent.mkdir(parents=True); f.touch()
            reg = "WINE REGISTRY Version 2\n"
            for s, e in (("uaconnect", "UA Connect\\\\UA Connect.exe"), ("other", "Other\\\\Other.exe")):
                reg += (f'\n[Software\\\\Classes\\\\{s}] 1\n"URL Protocol"=""\n'
                        f'\n[Software\\\\Classes\\\\{s}\\\\shell\\\\open\\\\command] 1\n@="\\"C:\\\\Program Files\\\\{e}\\" \\"%1\\""\n')
            (Path(tmp) / "user.reg").write_text(reg); (Path(tmp) / "system.reg").write_text("")
            p = types.SimpleNamespace(path=Path(tmp), build=types.SimpleNamespace(wine="/w/wine"),
                                      to_host=lambda w: Path(tmp) / "drive_c" / w[3:].replace("\\", "/"))
            other = Program(name="Other", publisher="Nobody", exe="C:\\Program Files\\Other\\Other.exe")
            with mock.patch("vstenv.programs.installed", return_value=[UAC, other]):
                got = {s.scheme: s.argv(p) for s in urlschemes.program_schemes(p)}
            self.assertEqual(got["uaconnect"][:3], ["env", "WINE_KEEP_WINSOCK=1", "/w/wine"])
            self.assertEqual(got["other"][0], "/w/wine")


if __name__ == "__main__":
    unittest.main()
