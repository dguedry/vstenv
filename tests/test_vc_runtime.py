"""runtime: an older VC++ runtime left by a vendor installer is noticed and replaced (#39)."""
import struct, tempfile, unittest
from pathlib import Path
from unittest import mock
from vstenv import runtime

def _dll(path: Path, major=None, minor=0, builtin=False):
    d = bytearray(b"MZ" + b"\0" * 0x3e)
    if builtin: d += b"Wine builtin DLL\0"
    d += b"\0" * 64
    if major is not None:
        d += "VS_VERSION_INFO".encode("utf-16-le") + b"\0\0\0\0" + b"\xbd\x04\xef\xfe" + b"\0" * 4
        d += struct.pack("<II", (major << 16) | minor, (35211 << 16)) + b"\0" * 32
    path.write_bytes(bytes(d))

class _P:
    def __init__(self, root): self.drive_c = Path(root)

class VcOutdatedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.p = _P(self.tmp.name); self.s32 = self.p.drive_c / "windows/system32"; self.s32.mkdir(parents=True)

    def test_a_current_runtime_is_fine(self):
        _dll(self.s32 / "msvcp140.dll", 14, 44); _dll(self.s32 / "vcruntime140.dll", 14, 50)
        self.assertEqual(runtime.vc_outdated(self.p), [])

    def test_an_old_runtime_is_named_with_its_version(self):
        _dll(self.s32 / "msvcp140.dll", 14, 0); _dll(self.s32 / "vcruntime140.dll", 14, 44)
        self.assertEqual(runtime.vc_outdated(self.p), ["msvcp140.dll 14.0.35211"])

    def test_wines_own_dll_is_not_an_old_runtime(self):
        _dll(self.s32 / "msvcp140.dll", 14, 0, builtin=True)
        self.assertEqual(runtime.vc_outdated(self.p), [])

    def test_a_file_without_a_version_is_left_alone(self):
        _dll(self.s32 / "msvcp140.dll")
        self.assertEqual(runtime.vc_outdated(self.p), [])

    def test_heal_does_nothing_before_setup_or_when_current(self):
        _dll(self.s32 / "msvcp140.dll", 14, 0)
        with mock.patch.object(runtime, "vc_runtime") as vc:
            self.assertFalse(runtime.heal_vc_runtime(self.p)); vc.assert_not_called()      # setup has not run: no marker
            (self.s32 / "vcruntime140.dll.bak").touch(); _dll(self.s32 / "msvcp140.dll", 14, 44)
            self.assertFalse(runtime.heal_vc_runtime(self.p)); vc.assert_not_called()

    def test_heal_reinstalls_over_an_old_runtime(self):
        (self.s32 / "vcruntime140.dll.bak").touch(); _dll(self.s32 / "vcruntime140.dll", 14, 0)
        with mock.patch.object(runtime, "vc_runtime") as vc:
            self.assertTrue(runtime.heal_vc_runtime(self.p)); vc.assert_called_once()

    def test_reinstall_replaces_old_files_and_keeps_wines_backups(self):
        _dll(self.s32 / "ucrtbase.dll", 10, 0); (self.s32 / "ucrtbase.dll").write_bytes(b"x" * 1_000_000)
        (self.s32 / "ucrtbase.dll.wine-builtin.bak").touch()
        for n in ("vcruntime140", "msvcp140"):
            _dll(self.s32 / f"{n}.dll", 14, 0); (self.s32 / f"{n}.dll.bak").write_bytes(b"wine")
        src = Path(self.tmp.name) / "src"; src.mkdir()
        for n in ("vcruntime140", "msvcp140"): _dll(src / f"{n}.dll_amd64", 14, 44)
        with mock.patch.object(runtime, "fetch", return_value=src / "redist.exe"), \
             mock.patch.object(runtime.tools, "extract_cabinets", return_value=sorted(src.iterdir())):
            runtime.vc_runtime(self.p)
        self.assertEqual(runtime.vc_outdated(self.p), [])
        self.assertEqual((self.s32 / "msvcp140.dll.bak").read_bytes(), b"wine")
        self.assertEqual([f.name for f in self.s32.glob("*.vstenv-new")], [])

if __name__ == "__main__": unittest.main()
