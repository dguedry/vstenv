"""fontalias: a TrueType face renamed in place, structurally intact."""
import struct, unittest
from pathlib import Path
from vstenv import fontalias

CANDIDATES = [Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), Path("/usr/share/fonts/dejavu/DejaVuSans.ttf"),
              Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"), Path("/usr/share/fonts/liberation-sans/LiberationSans-Regular.ttf")]

def _tables(ttf: bytes) -> dict:
    n = struct.unpack_from(">H", ttf, 4)[0]
    return {tag: (csum, off, length) for tag, csum, off, length in (struct.unpack_from(">4sIII", ttf, 12 + 16 * i) for i in range(n))}

class FontAliasTest(unittest.TestCase):
    def setUp(self):
        self.src = next((c for c in CANDIDATES if c.exists()), None)
        if self.src is None: self.skipTest("no TrueType font on this host to rename")
    def test_rename_changes_only_the_names(self):
        ttf = self.src.read_bytes()
        out = fontalias.rename(ttf, "Segoe UI Semibold", "Regular", "SegoeUI-Semibold", typographic_family="Segoe UI", typographic_style="Semibold")
        names = fontalias.read_names(out)
        self.assertEqual(names[1], "Segoe UI Semibold"); self.assertEqual(names[2], "Regular"); self.assertEqual(names[4], "Segoe UI Semibold")
        self.assertEqual(names[6], "SegoeUI-Semibold"); self.assertEqual(names[16], "Segoe UI"); self.assertEqual(names[17], "Semibold")
        self.assertIn("Selawik", names[10])
        old, new = _tables(ttf), _tables(out)
        self.assertEqual(set(old), set(new), "every table survives")
        for tag in old:
            if tag in (b"name", b"head"): continue
            (_, o1, l1), (_, o2, l2) = old[tag], new[tag]
            self.assertEqual(ttf[o1:o1 + l1], out[o2:o2 + l2], f"{tag} unchanged")
            self.assertEqual(o2 % 4, 0, "tables stay 4-byte aligned")
            self.assertEqual(new[tag][0], fontalias._checksum(out[o2:o2 + l2]), f"{tag} checksum")
        # the whole-file checksum adjustment in head makes the file sum to the magic value
        self.assertEqual(fontalias._checksum(out), 0xB1B0AFBA)
    def test_read_names_of_the_original(self):
        names = fontalias.read_names(self.src.read_bytes())
        self.assertIn(1, names); self.assertTrue(names[1])

    def test_tahoma_only_counts_microsofts_face(self):
        import tempfile
        from unittest import mock
        d = Path(tempfile.mkdtemp())
        p = mock.Mock(drive_c=d, path=d); p.reg_import.return_value = 0
        fonts = d / "windows/Fonts"; fonts.mkdir(parents=True)
        self.assertFalse(fontalias.tahoma_installed(p))
        wine_like = fontalias.rename(self.src.read_bytes(), "Tahoma", "Regular", "Tahoma", note="Wine Tahoma")
        ms_like = fontalias.rename(self.src.read_bytes(), "Tahoma", "Regular", "Tahoma", note="Microsoft Tahoma Regular")
        for f in fontalias.TAHOMA_FACES: (fonts / f).write_bytes(wine_like)
        self.assertFalse(fontalias.tahoma_installed(p), "Wine's own Tahoma is what we replace")
        for f in fontalias.TAHOMA_FACES: (fonts / f).write_bytes(ms_like)
        self.assertTrue(fontalias.tahoma_installed(p))
        with mock.patch.object(fontalias, "fetch") as fetch:
            self.assertTrue(fontalias.install_tahoma(p)); fetch.assert_not_called()
        self.assertIn('"Tahoma (TrueType)"="tahoma.ttf"', p.reg_import.call_args[0][0], "files in place but unlisted: listed now")

    def _prefix(self, d, system_reg=""):
        from unittest import mock
        (d / "system.reg").write_text(system_reg)
        p = mock.Mock(drive_c=d / "drive_c", path=d); p.reg_import.return_value = 0
        return p

    def test_registry_entry_is_the_full_name(self):
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "x.ttf"; f.write_bytes(fontalias.rename(self.src.read_bytes(), "Foo Sans", "Bold", "FooSans-Bold"))
            self.assertEqual(fontalias.registry_entry(f), "Foo Sans Bold (TrueType)")
            (Path(t) / "y.otf").write_bytes(f.read_bytes())
            self.assertEqual(fontalias.registry_entry(Path(t) / "y.otf"), "Foo Sans Bold (OpenType)")
            (Path(t) / "bad.ttf").write_bytes(b"not a font")
            self.assertIsNone(fontalias.registry_entry(Path(t) / "bad.ttf"))

    def test_register_adds_only_what_is_missing(self):
        import tempfile
        reg = ('WINE REGISTRY Version 2\n\n[Software\\\\Microsoft\\\\Windows NT\\\\CurrentVersion\\\\Fonts] 1700000000\n'
               '"Arial (TrueType)"="arial.ttf"\n'
               '"DejaVu Sans (TrueType)"="Z:\\\\usr\\\\share\\\\fonts\\\\truetype\\\\dejavu\\\\DejaVuSans.ttf"\n'
               '"Some Other Name"="LiberationSans-Regular.ttf"\n')
        with tempfile.TemporaryDirectory() as t:
            p = self._prefix(Path(t), reg)
            self.assertEqual(fontalias.registered(p)["Arial (TrueType)"], "arial.ttf")
            rc = fontalias.register(p, {"DejaVu Sans (TrueType)": "DejaVuSans.ttf",          # the host's copy is listed
                                        "Liberation Sans (TrueType)": "LiberationSans-Regular.ttf",  # file listed
                                        "DejaVu Sans Bold (TrueType)": "DejaVuSans-Bold.ttf"})
            self.assertEqual(rc, 0)
            text = p.reg_import.call_args[0][0]
            self.assertIn(r"[HKEY_LOCAL_MACHINE\Software\Microsoft\Windows NT\CurrentVersion\Fonts]", text)
            self.assertIn('"DejaVu Sans Bold (TrueType)"="DejaVuSans-Bold.ttf"', text)
            self.assertNotIn("Liberation", text); self.assertNotIn('"DejaVu Sans (TrueType)"', text)
            p.reg_import.reset_mock()
            self.assertIsNone(fontalias.register(p, {"Arial (TrueType)": "arial.ttf"})); p.reg_import.assert_not_called()

    def test_fonts_step_registers_the_files_it_places(self):
        import tempfile
        from unittest import mock
        from vstenv import runtime
        with tempfile.TemporaryDirectory() as t:
            t = Path(t); src = t / "src"; src.mkdir()
            have = {}
            for fam in (f for f, req in runtime.FAMILIES.items() if req):
                f = src / (fam.replace(" ", "") + ".ttf"); f.write_bytes(fontalias.rename(self.src.read_bytes(), fam, "Regular", fam.replace(" ", "")))
                have[fam] = [f]
            p = self._prefix(t)
            with mock.patch.object(runtime, "host_fonts", return_value=have):
                runtime.fonts(p)
            text = p.reg_import.call_args[0][0]
            self.assertIn('"DejaVu Sans (TrueType)"="DejaVuSans.ttf"', text)
            self.assertIn('"Liberation Mono (TrueType)"="LiberationMono.ttf"', text)

if __name__ == "__main__": unittest.main()
