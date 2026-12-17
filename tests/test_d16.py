"""D16 plugins stay activated only when Wine reports real creation dates (#53)."""
import json, unittest
from pathlib import Path

from vstenv import vendors, winefixes

ROOT = Path(__file__).parent.parent


class D16Test(unittest.TestCase):
    def test_only_its_own_plugins(self):
        ((pat, val),) = vendors.get("d16").plugin_host_env(None)
        self.assertEqual(val, "WINE_FILE_BIRTH_TIME=1")
        for path in ("Common Files/VST3/D16 Group/Echolite.vst3", "VstPlugins/D16 Group/Echolite.dll"):
            self.assertIn(pat, "/p/drive_c/Program Files/" + path)
        self.assertNotIn(pat, "/p/drive_c/Program Files/Common Files/VST3/Ozone 9.vst3")

    def test_the_patched_library_is_built_described_and_checked(self):
        self.assertIn(" ntdll.so)", (ROOT / "scripts/build-wine-fixes.sh").read_text())
        self.assertIn("x86_64-unix/ntdll.so", winefixes.FIXES)
        self.assertEqual(winefixes.START_CHECK["x86_64-unix/ntdll.so"], "bin/wine")
        (patch,) = (ROOT / "patches/wine").glob("ntdll-*birth-time-*.patch")
        self.assertIn("WINE_FILE_BIRTH_TIME", patch.read_text())


if __name__ == "__main__":
    unittest.main()
