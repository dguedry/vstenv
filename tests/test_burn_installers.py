"""WiX bundles (Burn): recognised, run with .NET prepared, and rundll32 says it knows Windows 10 (#38)."""
import tempfile, unittest
from pathlib import Path
from vstenv import remedies, runtime

class _P:
    def __init__(self, root): self.drive_c = Path(root)

class BurnTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup); self.d = Path(self.tmp.name)

    def test_a_bundle_is_recognised_by_its_section_not_its_payload(self):
        f = self.d / "LicenseSupport.exe"
        f.write_bytes(b"MZ" + b"\0" * 400 + b".wixburn" + b"\0" * 5000 + b"Inno Setup" + b"InstallShield")
        self.assertEqual(remedies.technology(f), "burn")
        self.assertIn("burn", remedies.TECH_LABEL); self.assertEqual(remedies.SILENT_ARGS["burn"], ["/quiet", "/norestart"])

    def test_the_marker_far_into_a_file_is_not_a_bundle(self):
        f = self.d / "setup.exe"; f.write_bytes(b"MZ" + b"\0" * 8000 + b".wixburn" + b"Inno Setup")
        self.assertEqual(remedies.technology(f), "inno")

    def test_the_manifest_goes_beside_both_rundll32(self):
        p = _P(self.d)
        for n in ("system32", "syswow64"): (self.d / "windows" / n).mkdir(parents=True)
        self.assertEqual(runtime.rundll32_manifest(p), 2)
        text = (self.d / "windows/syswow64/rundll32.exe.manifest").read_text()
        self.assertIn("{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}", text)      # the Windows 10 id
        self.assertEqual(runtime.rundll32_manifest(p), 0)                  # nothing to do the second time

    def test_a_prefix_without_syswow64_is_fine(self):
        (self.d / "windows/system32").mkdir(parents=True)
        self.assertEqual(runtime.rundll32_manifest(_P(self.d)), 1)

if __name__ == "__main__": unittest.main()
